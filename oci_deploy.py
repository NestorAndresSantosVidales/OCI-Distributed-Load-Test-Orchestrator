#!/usr/bin/env python3
"""
oci_deploy.py - Provisions or destroys OCI infrastructure for JMeter load testing.

Uses OCI CLI (pre-installed in OCI Cloud Shell).
Creates: VCN, subnet, security list, internet gateway, SSH key, compute instances.

Usage:
    # Deploy
    python3 oci_deploy.py --sizing sizing.json --compartment <ocid> --region us-ashburn-1 --work-dir ./run_xxx --output inventory.json

    # Destroy
    python3 oci_deploy.py --destroy --inventory inventory.json --region us-ashburn-1
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


# ── OCI CLI wrapper ───────────────────────────────────────────────────────────

def oci(args: list, check=True) -> dict:
    """Run an OCI CLI command and return parsed JSON output."""
    cmd = ["oci"] + args + ["--output", "json"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"[ERROR] OCI CLI failed: {' '.join(cmd)}", file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        sys.exit(1)
    if result.stdout.strip():
        return json.loads(result.stdout)
    return {}


def oci_raw(args: list) -> subprocess.CompletedProcess:
    """Run OCI CLI without JSON parsing (for delete operations)."""
    cmd = ["oci"] + args
    return subprocess.run(cmd, capture_output=True, text=True)


def wait_for_state(resource_type, ocid, target_state, region, max_wait=600):
    """Poll until a resource reaches the target lifecycle state."""
    print(f"  Waiting for {resource_type} to reach {target_state}...", end="", flush=True)
    elapsed = 0
    while elapsed < max_wait:
        time.sleep(15)
        elapsed += 15
        try:
            if resource_type == "instance":
                r = oci(["compute", "instance", "get", "--instance-id", ocid, "--region", region])
                state = r["data"]["lifecycle-state"]
            elif resource_type == "vcn":
                r = oci(["network", "vcn", "get", "--vcn-id", ocid, "--region", region])
                state = r["data"]["lifecycle-state"]
            elif resource_type == "subnet":
                r = oci(["network", "subnet", "get", "--subnet-id", ocid, "--region", region])
                state = r["data"]["lifecycle-state"]
            else:
                break
            print(".", end="", flush=True)
            if state == target_state:
                print(f" {target_state}")
                return True
        except Exception:
            pass
    print(f" TIMEOUT after {max_wait}s")
    return False


# ── SSH key generation ────────────────────────────────────────────────────────

def generate_ssh_key(work_dir: str) -> tuple:
    key_path = os.path.join(work_dir, "jmeter_key")
    pub_path = key_path + ".pub"
    if not os.path.exists(key_path):
        subprocess.run(
            ["ssh-keygen", "-t", "rsa", "-b", "4096", "-f", key_path, "-N", ""],
            check=True, capture_output=True
        )
    with open(pub_path) as f:
        pub_key = f.read().strip()
    print(f"[OK] SSH key: {key_path}")
    return key_path, pub_key


# ── Network setup ─────────────────────────────────────────────────────────────

def create_network(compartment_id, region, tag):
    print("[NET] Creating VCN...")
    vcn = oci([
        "network", "vcn", "create",
        "--compartment-id", compartment_id,
        "--cidr-block", "10.0.0.0/16",
        "--display-name", f"jmeter-vcn-{tag}",
        "--region", region,
    ])
    vcn_id = vcn["data"]["id"]
    wait_for_state("vcn", vcn_id, "AVAILABLE", region)

    print("[NET] Creating Internet Gateway...")
    igw = oci([
        "network", "internet-gateway", "create",
        "--compartment-id", compartment_id,
        "--vcn-id", vcn_id,
        "--is-enabled", "true",
        "--display-name", f"jmeter-igw-{tag}",
        "--region", region,
    ])
    igw_id = igw["data"]["id"]

    print("[NET] Updating default route table...")
    rt_list = oci([
        "network", "route-table", "list",
        "--compartment-id", compartment_id,
        "--vcn-id", vcn_id,
        "--region", region,
    ])
    rt_id = rt_list["data"][0]["id"]
    oci([
        "network", "route-table", "update",
        "--rt-id", rt_id,
        "--route-rules", json.dumps([{
            "cidrBlock": "0.0.0.0/0",
            "networkEntityId": igw_id,
        }]),
        "--force",
        "--region", region,
    ])

    print("[NET] Creating security list (SSH + JMeter RMI)...")
    sl = oci([
        "network", "security-list", "create",
        "--compartment-id", compartment_id,
        "--vcn-id", vcn_id,
        "--display-name", f"jmeter-sl-{tag}",
        "--region", region,
        "--ingress-security-rules", json.dumps([
            # SSH
            {"source": "0.0.0.0/0", "protocol": "6",
             "tcpOptions": {"destinationPortRange": {"min": 22, "max": 22}}},
            # JMeter RMI (controller → workers)
            {"source": "10.0.0.0/16", "protocol": "6",
             "tcpOptions": {"destinationPortRange": {"min": 1099, "max": 1099}}},
            {"source": "10.0.0.0/16", "protocol": "6",
             "tcpOptions": {"destinationPortRange": {"min": 4000, "max": 4000}}},
            # ICMP
            {"source": "0.0.0.0/0", "protocol": "1",
             "icmpOptions": {"type": 3, "code": 4}},
        ]),
        "--egress-security-rules", json.dumps([
            {"destination": "0.0.0.0/0", "protocol": "all"},
        ]),
    ])
    sl_id = sl["data"]["id"]

    print("[NET] Creating subnet...")
    subnet = oci([
        "network", "subnet", "create",
        "--compartment-id", compartment_id,
        "--vcn-id", vcn_id,
        "--cidr-block", "10.0.1.0/24",
        "--display-name", f"jmeter-subnet-{tag}",
        "--security-list-ids", json.dumps([sl_id]),
        "--region", region,
    ])
    subnet_id = subnet["data"]["id"]
    wait_for_state("subnet", subnet_id, "AVAILABLE", region)

    return {"vcn_id": vcn_id, "igw_id": igw_id, "rt_id": rt_id,
            "sl_id": sl_id, "subnet_id": subnet_id}


# ── Get latest Oracle Linux image ─────────────────────────────────────────────

def get_image_id(compartment_id, region, shape):
    images = oci([
        "compute", "image", "list",
        "--compartment-id", compartment_id,
        "--operating-system", "Oracle Linux",
        "--operating-system-version", "8",
        "--shape", shape,
        "--sort-by", "TIMECREATED",
        "--sort-order", "DESC",
        "--limit", "1",
        "--region", region,
    ])
    if not images.get("data"):
        # Fallback: list without shape filter
        images = oci([
            "compute", "image", "list",
            "--compartment-id", compartment_id,
            "--operating-system", "Oracle Linux",
            "--operating-system-version", "8",
            "--sort-by", "TIMECREATED",
            "--sort-order", "DESC",
            "--limit", "1",
            "--region", region,
        ])
    return images["data"][0]["id"]


# ── Launch instance ───────────────────────────────────────────────────────────

def launch_instance(name, compartment_id, subnet_id, image_id, shape,
                    ocpus, ram_gb, pub_key, region, ad):
    print(f"[VM] Launching {name} ({shape} {ocpus}OCPU/{ram_gb}GB)...")
    shape_config = json.dumps({"ocpus": ocpus, "memoryInGBs": ram_gb})
    inst = oci([
        "compute", "instance", "launch",
        "--compartment-id", compartment_id,
        "--availability-domain", ad,
        "--shape", shape,
        "--shape-config", shape_config,
        "--subnet-id", subnet_id,
        "--image-id", image_id,
        "--display-name", name,
        "--ssh-authorized-keys-file", "/dev/stdin",
        "--assign-public-ip", "true",
        "--region", region,
        "--metadata", json.dumps({"ssh_authorized_keys": pub_key}),
    ])
    return inst["data"]["id"]


def get_public_ip(instance_id, region):
    vnics = oci([
        "compute", "instance", "list-vnics",
        "--instance-id", instance_id,
        "--region", region,
    ])
    return vnics["data"][0].get("public-ip", "")


# ── Main deploy ───────────────────────────────────────────────────────────────

def deploy(sizing_file, compartment_id, region, work_dir, output_file):
    with open(sizing_file) as f:
        sizing = json.load(f)

    tag = f"lt{int(time.time())}"
    key_path, pub_key = generate_ssh_key(work_dir)

    # Get first availability domain
    ads = oci(["iam", "availability-domain", "list",
               "--compartment-id", compartment_id, "--region", region])
    ad = ads["data"][0]["name"]
    print(f"[OK] Availability Domain: {ad}")

    # Network
    net = create_network(compartment_id, region, tag)

    # Image
    shape = sizing["workers"]["shape"]
    image_id = get_image_id(compartment_id, region, shape)
    print(f"[OK] Image ID: {image_id}")

    # Launch workers
    worker_ids = []
    for i in range(sizing["workers"]["count"]):
        iid = launch_instance(
            name=f"jmeter-worker-{i+1}-{tag}",
            compartment_id=compartment_id,
            subnet_id=net["subnet_id"],
            image_id=image_id,
            shape=shape,
            ocpus=sizing["workers"]["ocpus"],
            ram_gb=sizing["workers"]["ram_gb"],
            pub_key=pub_key,
            region=region,
            ad=ad,
        )
        worker_ids.append(iid)

    # Launch controller
    ctrl_shape = sizing["controller"]["shape"]
    ctrl_image_id = get_image_id(compartment_id, region, ctrl_shape)
    ctrl_id = launch_instance(
        name=f"jmeter-controller-{tag}",
        compartment_id=compartment_id,
        subnet_id=net["subnet_id"],
        image_id=ctrl_image_id,
        shape=ctrl_shape,
        ocpus=sizing["controller"]["ocpus"],
        ram_gb=sizing["controller"]["ram_gb"],
        pub_key=pub_key,
        region=region,
        ad=ad,
    )

    # Wait for all instances
    all_ids = worker_ids + [ctrl_id]
    print(f"[VM] Waiting for {len(all_ids)} instances to become RUNNING...")
    for iid in all_ids:
        wait_for_state("instance", iid, "RUNNING", region)

    # Collect IPs
    workers = []
    for i, iid in enumerate(worker_ids):
        ip = get_public_ip(iid, region)
        users = sizing["workers"]["user_distribution"][i]
        workers.append({"id": iid, "name": f"worker-{i+1}", "public_ip": ip, "users": users})
        print(f"[OK] Worker {i+1}: {ip} ({users} users)")

    ctrl_ip = get_public_ip(ctrl_id, region)
    print(f"[OK] Controller: {ctrl_ip}")

    inventory = {
        "tag": tag,
        "region": region,
        "compartment_id": compartment_id,
        "ssh_key": key_path,
        "network": net,
        "workers": workers,
        "controller": {"id": ctrl_id, "public_ip": ctrl_ip},
        "sizing": sizing,
    }

    with open(output_file, "w") as f:
        json.dump(inventory, f, indent=2)

    print(f"[OK] Inventory saved: {output_file}")
    return inventory


# ── Destroy ───────────────────────────────────────────────────────────────────

def destroy(inventory_file, region):
    with open(inventory_file) as f:
        inv = json.load(f)

    region = region or inv["region"]
    print("[DESTROY] Terminating instances...")

    all_instances = [w["id"] for w in inv["workers"]] + [inv["controller"]["id"]]
    for iid in all_instances:
        print(f"  Terminating {iid}...")
        oci_raw(["compute", "instance", "terminate", "--instance-id", iid,
                 "--preserve-boot-volume", "false", "--force", "--region", region])

    print("[DESTROY] Waiting for instances to terminate...")
    for iid in all_instances:
        wait_for_state("instance", iid, "TERMINATED", region, max_wait=300)

    net = inv["network"]
    print("[DESTROY] Removing network resources...")
    for cmd in [
        ["network", "subnet", "delete", "--subnet-id", net["subnet_id"], "--force", "--region", region],
        ["network", "security-list", "delete", "--security-list-id", net["sl_id"], "--force", "--region", region],
        ["network", "internet-gateway", "delete", "--ig-id", net["igw_id"], "--force", "--region", region],
        ["network", "vcn", "delete", "--vcn-id", net["vcn_id"], "--force", "--region", region],
    ]:
        oci_raw(cmd)
        time.sleep(5)

    print("[OK] All resources destroyed.")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Deploy/destroy OCI JMeter infrastructure")
    parser.add_argument("--sizing",       help="Sizing JSON file (deploy mode)")
    parser.add_argument("--compartment",  help="OCI compartment OCID")
    parser.add_argument("--region",       default="us-ashburn-1")
    parser.add_argument("--work-dir",     help="Working directory for SSH keys etc.")
    parser.add_argument("--output",       help="Output inventory JSON file")
    parser.add_argument("--destroy",      action="store_true", help="Destroy mode")
    parser.add_argument("--inventory",    help="Inventory JSON file (destroy mode)")
    args = parser.parse_args()

    if args.destroy:
        if not args.inventory:
            print("[ERROR] --inventory required for --destroy", file=sys.stderr)
            sys.exit(1)
        destroy(args.inventory, args.region)
    else:
        for req in ["sizing", "compartment", "work_dir", "output"]:
            if not getattr(args, req.replace("-", "_")):
                print(f"[ERROR] --{req} required for deploy mode", file=sys.stderr)
                sys.exit(1)
        deploy(args.sizing, args.compartment, args.region, args.work_dir, args.output)


if __name__ == "__main__":
    main()
