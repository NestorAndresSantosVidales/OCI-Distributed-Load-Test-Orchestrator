#!/usr/bin/env python3
"""
size_calculator.py - Calculates OCI VM sizing for JMeter distributed load testing.

Rules:
  - 1 JMeter worker VM handles ~500 concurrent users (4 vCPU / 16 GB)
  - 1 controller VM always needed
  - Minimum 1 worker even for small user counts
  - Output is a JSON sizing plan consumed by oci_deploy.py
"""

import argparse
import json
import math
import sys


# ── OCI Shapes catalog ────────────────────────────────────────────────────────
# Using VM.Standard.E4.Flex (AMD EPYC) - best price/performance on OCI
SHAPES = {
    "worker_small":  {"shape": "VM.Standard.E4.Flex", "ocpus": 4,  "ram_gb": 16,  "disk_gb": 100},
    "worker_medium": {"shape": "VM.Standard.E4.Flex", "ocpus": 8,  "ram_gb": 32,  "disk_gb": 100},
    "worker_large":  {"shape": "VM.Standard.E4.Flex", "ocpus": 16, "ram_gb": 64,  "disk_gb": 200},
    "controller":    {"shape": "VM.Standard.E4.Flex", "ocpus": 2,  "ram_gb": 8,   "disk_gb": 100},
}

# OCI E4.Flex pricing (us-ashburn-1, USD/hour, as of 2025)
PRICE_PER_OCPU_HOUR  = 0.025   # $0.025 per OCPU/hour
PRICE_PER_GB_RAM_HOUR = 0.0015  # $0.0015 per GB RAM/hour
PRICE_PER_GB_DISK_MONTH = 0.0255  # Block Volume

# JMeter capacity per worker shape
USERS_PER_WORKER = {
    "worker_small":  500,
    "worker_medium": 1000,
    "worker_large":  2000,
}

# JVM heap settings per shape
JVM_HEAP = {
    "worker_small":  "-Xms4g -Xmx12g",
    "worker_medium": "-Xms8g -Xmx24g",
    "worker_large":  "-Xms16g -Xmx48g",
    "controller":    "-Xms2g -Xmx6g",
}


def select_worker_shape(users_per_worker_target):
    """Pick the most cost-efficient shape for the target users per worker."""
    if users_per_worker_target <= 500:
        return "worker_small"
    elif users_per_worker_target <= 1000:
        return "worker_medium"
    else:
        return "worker_large"


def calculate(concurrent_users: int) -> dict:
    # Determine optimal worker shape and count
    # Prefer fewer larger VMs for network efficiency, but cap at 10 workers
    for shape_key in ["worker_large", "worker_medium", "worker_small"]:
        capacity = USERS_PER_WORKER[shape_key]
        num_workers = math.ceil(concurrent_users / capacity)
        if num_workers <= 10:
            break

    shape_info = SHAPES[shape_key]
    ctrl_info  = SHAPES["controller"]

    # Bandwidth estimate
    # ~20 KB/s per active user, with TLS overhead x1.3
    bandwidth_mbps = math.ceil((concurrent_users * 20 * 8 / 1000) * 1.3 / 10) * 10  # round to 10

    # Cost estimate (test assumed 2h run + 1h setup = 3h)
    test_hours = 3
    worker_cost_h = (shape_info["ocpus"] * PRICE_PER_OCPU_HOUR +
                     shape_info["ram_gb"] * PRICE_PER_GB_RAM_HOUR)
    ctrl_cost_h   = (ctrl_info["ocpus"] * PRICE_PER_OCPU_HOUR +
                     ctrl_info["ram_gb"] * PRICE_PER_GB_RAM_HOUR)
    disk_cost_mo  = ((shape_info["disk_gb"] * num_workers + ctrl_info["disk_gb"])
                     * PRICE_PER_GB_DISK_MONTH)
    total_cost    = round((worker_cost_h * num_workers + ctrl_cost_h) * test_hours
                          + disk_cost_mo / 30 * (test_hours / 24), 2)

    # Users per worker distribution
    base_users = concurrent_users // num_workers
    remainder  = concurrent_users % num_workers
    distribution = [base_users + (1 if i < remainder else 0) for i in range(num_workers)]

    plan = {
        "concurrent_users": concurrent_users,
        "worker_shape_key": shape_key,
        "workers": {
            "count": num_workers,
            "shape": shape_info["shape"],
            "ocpus": shape_info["ocpus"],
            "ram_gb": shape_info["ram_gb"],
            "disk_gb": shape_info["disk_gb"],
            "jvm_heap": JVM_HEAP[shape_key],
            "users_per_worker": USERS_PER_WORKER[shape_key],
            "user_distribution": distribution,
        },
        "controller": {
            "count": 1,
            "shape": ctrl_info["shape"],
            "ocpus": ctrl_info["ocpus"],
            "ram_gb": ctrl_info["ram_gb"],
            "disk_gb": ctrl_info["disk_gb"],
            "jvm_heap": JVM_HEAP["controller"],
        },
        "network": {
            "bandwidth_mbps": bandwidth_mbps,
            "load_balancer": "OCI Load Balancer Flexible",
        },
        "totals": {
            "total_vms": num_workers + 1,
            "total_ocpus": shape_info["ocpus"] * num_workers + ctrl_info["ocpus"],
            "total_ram_gb": shape_info["ram_gb"] * num_workers + ctrl_info["ram_gb"],
            "total_disk_gb": shape_info["disk_gb"] * num_workers + ctrl_info["disk_gb"],
        },
        "cost_estimate_usd": {
            "per_worker_per_hour": round(worker_cost_h, 4),
            "controller_per_hour": round(ctrl_cost_h, 4),
            "estimated_test_hours": test_hours,
            "estimated_total_usd": total_cost,
            "note": "Estimate for us-ashburn-1. Actual cost may vary.",
        },
        "oci_image": "Oracle-Linux-8.9-2024.05.29-0",
        "os": "Oracle Linux 8.9",
    }

    # Print summary
    print(f"\n{'='*55}")
    print(f"  Sizing Plan for {concurrent_users} concurrent users")
    print(f"{'='*55}")
    print(f"  Worker VMs   : {num_workers} × {shape_info['shape']}")
    print(f"  Worker spec  : {shape_info['ocpus']} OCPU / {shape_info['ram_gb']} GB RAM / {shape_info['disk_gb']} GB disk")
    print(f"  Controller   : 1 × {ctrl_info['shape']} ({ctrl_info['ocpus']} OCPU / {ctrl_info['ram_gb']} GB RAM)")
    print(f"  Total VMs    : {num_workers + 1}")
    print(f"  Bandwidth    : {bandwidth_mbps} Mbps")
    print(f"  Est. cost    : ~${total_cost} USD ({test_hours}h run)")
    print(f"{'='*55}\n")

    return plan


def main():
    parser = argparse.ArgumentParser(description="Calculate OCI VM sizing for JMeter")
    parser.add_argument("--users",  type=int, required=True, help="Concurrent users")
    parser.add_argument("--output", required=True, help="Output JSON file")
    args = parser.parse_args()

    plan = calculate(args.users)

    with open(args.output, "w") as f:
        json.dump(plan, f, indent=2)

    print(f"[OK] Sizing plan saved: {args.output}")


if __name__ == "__main__":
    main()
