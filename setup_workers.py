#!/usr/bin/env python3
"""
setup_workers.py - Installs JMeter on all OCI worker VMs and uploads the JMX file.

Runs over SSH (paramiko-free: uses subprocess + ssh/scp available in OCI Cloud Shell).
"""

import argparse
import json
import os
import subprocess
import sys
import time

JMETER_VERSION = "5.6.3"
JMETER_URL = f"https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-{JMETER_VERSION}.tgz"
JMETER_DIR = f"/opt/apache-jmeter-{JMETER_VERSION}"
JAVA_PACKAGE = "java-17-openjdk-headless"


# ── SSH/SCP helpers ───────────────────────────────────────────────────────────

SSH_OPTS = [
    "-o", "StrictHostKeyChecking=no",
    "-o", "ConnectTimeout=30",
    "-o", "ServerAliveInterval=15",
    "-o", "BatchMode=yes",
]

def ssh(ip, key, cmd, user="opc", check=True, retries=5):
    """Run a command on a remote host via SSH."""
    for attempt in range(retries):
        result = subprocess.run(
            ["ssh"] + SSH_OPTS + ["-i", key, f"{user}@{ip}", cmd],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            return result.stdout.strip()
        if attempt < retries - 1:
            print(f"    Retry {attempt+1}/{retries} for {ip}...")
            time.sleep(10)
    if check:
        print(f"[ERROR] SSH failed on {ip}: {result.stderr}", file=sys.stderr)
        sys.exit(1)
    return ""


def scp_to(local_path, ip, remote_path, key, user="opc"):
    """Copy a local file to a remote host."""
    result = subprocess.run(
        ["scp"] + SSH_OPTS + ["-i", key, local_path, f"{user}@{ip}:{remote_path}"],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"[ERROR] SCP failed to {ip}: {result.stderr}", file=sys.stderr)
        sys.exit(1)


def wait_for_ssh(ip, key, max_wait=300):
    """Wait until SSH is available on the host."""
    print(f"  Waiting for SSH on {ip}...", end="", flush=True)
    elapsed = 0
    while elapsed < max_wait:
        result = subprocess.run(
            ["ssh"] + SSH_OPTS + ["-i", key, f"opc@{ip}", "echo ok"],
            capture_output=True, text=True, timeout=15
        )
        if result.returncode == 0:
            print(" ready")
            return
        print(".", end="", flush=True)
        time.sleep(10)
        elapsed += 10
    print(f"\n[ERROR] SSH timeout on {ip}")
    sys.exit(1)


# ── Install script ────────────────────────────────────────────────────────────

def install_script(jvm_heap: str, is_worker: bool, worker_ips: list = None) -> str:
    """Generate the remote setup bash script."""
    worker_list = ",".join(worker_ips) if worker_ips else ""
    role = "worker" if is_worker else "controller"

    return f"""#!/bin/bash
set -euo pipefail
echo "[SETUP] Installing Java..."
sudo dnf install -y {JAVA_PACKAGE} wget 2>/dev/null || sudo yum install -y {JAVA_PACKAGE} wget

echo "[SETUP] Downloading JMeter {JMETER_VERSION}..."
if [ ! -d "{JMETER_DIR}" ]; then
    wget -q "{JMETER_URL}" -O /tmp/jmeter.tgz
    sudo tar -xzf /tmp/jmeter.tgz -C /opt/
    rm /tmp/jmeter.tgz
fi

echo "[SETUP] Configuring JMeter JVM heap ({jvm_heap})..."
sudo sed -i 's/^HEAP=.*/HEAP="{jvm_heap}"/' {JMETER_DIR}/bin/jmeter
echo 'HEAP="{jvm_heap}"' | sudo tee -a {JMETER_DIR}/bin/setenv.sh > /dev/null

echo "[SETUP] Configuring JMeter properties..."
sudo tee {JMETER_DIR}/bin/user.properties > /dev/null <<'EOF'
# Distributed testing
server.rmi.ssl.disable=true
client.rmi.localport=4000
server.rmi.localport=4000
# Results
jmeter.save.saveservice.output_format=csv
jmeter.save.saveservice.response_code=true
jmeter.save.saveservice.response_message=true
jmeter.save.saveservice.successful=true
jmeter.save.saveservice.thread_name=true
jmeter.save.saveservice.time=true
jmeter.save.saveservice.latency=true
jmeter.save.saveservice.connect_time=true
jmeter.save.saveservice.bytes=true
jmeter.save.saveservice.sent_bytes=true
jmeter.save.saveservice.url=true
jmeter.save.saveservice.label=true
jmeter.save.saveservice.timestamp_format=ms
EOF

echo "[SETUP] Opening firewall ports..."
sudo firewall-cmd --permanent --add-port=22/tcp   2>/dev/null || true
sudo firewall-cmd --permanent --add-port=1099/tcp 2>/dev/null || true
sudo firewall-cmd --permanent --add-port=4000/tcp 2>/dev/null || true
sudo firewall-cmd --reload 2>/dev/null || true

echo "[SETUP] Role: {role}"
{"# Worker: start JMeter server in background" if is_worker else "# Controller: no server needed"}
{"sudo nohup " + JMETER_DIR + "/bin/jmeter-server -Dserver.rmi.localport=4000 -Dserver_port=1099 > /tmp/jmeter-server.log 2>&1 &" if is_worker else "echo Controller ready"}
{"echo Worker JMeter server started" if is_worker else ""}

echo "[SETUP] Done."
java -version
{JMETER_DIR}/bin/jmeter --version 2>&1 | head -5
"""


# ── Main setup ────────────────────────────────────────────────────────────────

def setup_all(inventory_file, jmx_file, work_dir):
    with open(inventory_file) as f:
        inv = json.load(f)

    key = inv["ssh_key"]
    workers = inv["workers"]
    controller = inv["controller"]
    sizing = inv["sizing"]

    worker_ips = [w["public_ip"] for w in workers]
    worker_private_ips = worker_ips  # In same subnet, public IPs work for RMI too

    all_hosts = [(w["public_ip"], w["name"], sizing["workers"]["jvm_heap"], True)
                 for w in workers]
    all_hosts.append((controller["public_ip"], "controller",
                      sizing["controller"]["jvm_heap"], False))

    # Wait for SSH on all hosts
    print("[SETUP] Waiting for SSH availability on all VMs...")
    for ip, name, _, _ in all_hosts:
        wait_for_ssh(ip, key)

    # Install JMeter on each host
    for ip, name, jvm_heap, is_worker in all_hosts:
        print(f"\n[SETUP] Setting up {name} ({ip})...")

        script_content = install_script(jvm_heap, is_worker, worker_private_ips)
        script_path = os.path.join(work_dir, f"setup_{name}.sh")
        with open(script_path, "w") as f:
            f.write(script_content)

        scp_to(script_path, ip, "/tmp/setup_jmeter.sh", key)
        ssh(ip, key, "chmod +x /tmp/setup_jmeter.sh && /tmp/setup_jmeter.sh")
        print(f"  [OK] {name} configured")

    # Upload JMX to controller
    print(f"\n[SETUP] Uploading JMX to controller ({controller['public_ip']})...")
    scp_to(jmx_file, controller["public_ip"], f"/tmp/{os.path.basename(jmx_file)}", key)
    print(f"  [OK] JMX uploaded")

    # Save worker IPs to inventory for run_distributed.py
    inv["worker_ips_csv"] = ",".join(worker_ips)
    inv["jmx_remote_path"] = f"/tmp/{os.path.basename(jmx_file)}"
    with open(inventory_file, "w") as f:
        json.dump(inv, f, indent=2)

    print(f"\n[OK] All {len(all_hosts)} VMs configured and ready.")


def main():
    parser = argparse.ArgumentParser(description="Install JMeter on OCI worker VMs")
    parser.add_argument("--inventory", required=True)
    parser.add_argument("--jmx",       required=True)
    parser.add_argument("--work-dir",  required=True)
    args = parser.parse_args()
    setup_all(args.inventory, args.jmx, args.work_dir)


if __name__ == "__main__":
    main()
