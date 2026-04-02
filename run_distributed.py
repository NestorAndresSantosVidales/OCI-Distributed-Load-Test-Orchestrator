#!/usr/bin/env python3
"""
run_distributed.py - Runs a distributed JMeter test across OCI worker VMs.

The controller triggers all workers simultaneously via JMeter's distributed mode.
Results (JTL files) are collected from each worker and merged locally.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import threading

JMETER_VERSION = "5.6.3"
JMETER_BIN = f"/opt/apache-jmeter-{JMETER_VERSION}/bin/jmeter"


# ── SSH helpers (reuse from setup_workers) ────────────────────────────────────

SSH_OPTS = [
    "-o", "StrictHostKeyChecking=no",
    "-o", "ConnectTimeout=30",
    "-o", "ServerAliveInterval=30",
    "-o", "BatchMode=yes",
]

def ssh(ip, key, cmd, user="opc", check=True):
    result = subprocess.run(
        ["ssh"] + SSH_OPTS + ["-i", key, f"{user}@{ip}", cmd],
        capture_output=True, text=True
    )
    if check and result.returncode != 0:
        print(f"[ERROR] SSH failed on {ip}:\n{result.stderr}", file=sys.stderr)
        sys.exit(1)
    return result.stdout.strip()


def scp_from(ip, remote_path, local_path, key, user="opc"):
    result = subprocess.run(
        ["scp"] + SSH_OPTS + ["-i", key, f"{user}@{ip}:{remote_path}", local_path],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"[WARN] SCP from {ip} failed: {result.stderr}")
        return False
    return True


# ── Distributed test runner ───────────────────────────────────────────────────

def run_test(inventory_file, jmx_file, users, rampup, duration, results_dir):
    with open(inventory_file) as f:
        inv = json.load(f)

    key = inv["ssh_key"]
    controller_ip = inv["controller"]["public_ip"]
    workers = inv["workers"]
    worker_ips_csv = inv.get("worker_ips_csv", ",".join(w["public_ip"] for w in workers))
    jmx_remote = inv.get("jmx_remote_path", f"/tmp/{os.path.basename(jmx_file)}")

    print(f"[RUN] Controller : {controller_ip}")
    print(f"[RUN] Workers    : {worker_ips_csv}")
    print(f"[RUN] Users      : {users} | Ramp-up: {rampup}s | Duration: {duration}s")

    # Verify workers are running JMeter server
    print("[RUN] Verifying JMeter server on workers...")
    for w in workers:
        out = ssh(w["public_ip"], key, "pgrep -f jmeter-server && echo running || echo stopped", check=False)
        if "stopped" in out:
            print(f"  [WARN] JMeter server not running on {w['name']}, restarting...")
            ssh(w["public_ip"], key,
                f"nohup {JMETER_BIN}-server -Dserver.rmi.localport=4000 "
                f"-Dserver_port=1099 > /tmp/jmeter-server.log 2>&1 &")
            time.sleep(5)
        else:
            print(f"  [OK] {w['name']} ({w['public_ip']}) - JMeter server running")

    # Build JMeter command on controller
    remote_jtl = "/tmp/results.jtl"
    remote_log  = "/tmp/jmeter_run.log"

    jmeter_cmd = (
        f"{JMETER_BIN} -n "
        f"-t {jmx_remote} "
        f"-R {worker_ips_csv} "
        f"-l {remote_jtl} "
        f"-j {remote_log} "
        f"-Jthreads={users} "
        f"-Jrampup={rampup} "
        f"-Jduration={duration} "
        f"-Dserver.rmi.ssl.disable=true "
        f"-Dclient.rmi.localport=4000 "
        f"2>&1"
    )

    print(f"\n[RUN] Starting distributed test...")
    print(f"  Command: {jmeter_cmd}\n")

    # Stream output from controller
    ssh_proc = subprocess.Popen(
        ["ssh"] + SSH_OPTS + ["-i", key, f"opc@{controller_ip}", jmeter_cmd],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )

    # Print output in real time
    summary_lines = []
    while True:
        line = ssh_proc.stdout.readline()
        if not line:
            break
        line = line.rstrip()
        print(f"  [JMETER] {line}")
        if "summary" in line.lower():
            summary_lines.append(line)

    ssh_proc.wait()
    if ssh_proc.returncode != 0:
        print("[WARN] JMeter exited with non-zero code (may be normal for distributed mode)")

    print(f"\n[RUN] Test complete. Collecting results...")

    # Collect JTL from controller
    os.makedirs(results_dir, exist_ok=True)
    local_jtl = os.path.join(results_dir, "results.jtl")
    local_log  = os.path.join(results_dir, "jmeter_run.log")

    scp_from(controller_ip, remote_jtl, local_jtl, key)
    scp_from(controller_ip, remote_log, local_log, key)

    # Also collect individual worker logs
    for w in workers:
        worker_log = os.path.join(results_dir, f"worker_{w['name']}.log")
        scp_from(w["public_ip"], "/tmp/jmeter-server.log", worker_log, key)

    # Quick stats from JTL
    if os.path.exists(local_jtl):
        stats = parse_jtl(local_jtl)
        print(f"\n{'='*50}")
        print(f"  QUICK RESULTS SUMMARY")
        print(f"{'='*50}")
        for k, v in stats.items():
            print(f"  {k:<25}: {v}")
        print(f"{'='*50}\n")

        # Save stats JSON
        with open(os.path.join(results_dir, "stats.json"), "w") as f:
            json.dump(stats, f, indent=2)

    print(f"[OK] Results saved to: {results_dir}")
    return local_jtl


def parse_jtl(jtl_path):
    """Parse JTL CSV and return basic statistics."""
    try:
        with open(jtl_path, encoding="utf-8") as f:
            lines = f.readlines()

        if len(lines) < 2:
            return {"error": "No data in JTL"}

        data = [l.strip().split(",") for l in lines[1:] if l.strip()]
        total = len(data)
        if total == 0:
            return {"error": "Empty JTL"}

        # Column indices (standard JMeter CSV)
        # timeStamp,elapsed,label,responseCode,responseMessage,threadName,
        # dataType,success,failureMessage,bytes,sentBytes,...
        try:
            elapsed = [int(r[1]) for r in data if r[1].isdigit()]
            success = sum(1 for r in data if len(r) > 7 and r[7].lower() == "true")
            errors  = total - success
            ts      = [int(r[0]) for r in data if r[0].isdigit()]
            duration_s = (max(ts) - min(ts)) / 1000 if len(ts) > 1 else 1
            tps = round(total / duration_s, 1)
            avg = sum(elapsed) // len(elapsed) if elapsed else 0
            elapsed_sorted = sorted(elapsed)
            p90 = elapsed_sorted[int(len(elapsed_sorted) * 0.90)] if elapsed else 0
            p95 = elapsed_sorted[int(len(elapsed_sorted) * 0.95)] if elapsed else 0
            p99 = elapsed_sorted[int(len(elapsed_sorted) * 0.99)] if elapsed else 0

            return {
                "total_requests":    total,
                "successful":        success,
                "errors":            errors,
                "error_rate":        f"{round(errors/total*100, 2)}%",
                "avg_response_ms":   avg,
                "p90_response_ms":   p90,
                "p95_response_ms":   p95,
                "p99_response_ms":   p99,
                "min_response_ms":   min(elapsed) if elapsed else 0,
                "max_response_ms":   max(elapsed) if elapsed else 0,
                "throughput_rps":    tps,
                "duration_seconds":  round(duration_s, 1),
            }
        except (IndexError, ValueError) as e:
            return {"error": f"Parse error: {e}", "total_lines": total}

    except Exception as e:
        return {"error": str(e)}


def main():
    parser = argparse.ArgumentParser(description="Run distributed JMeter test on OCI")
    parser.add_argument("--inventory",   required=True)
    parser.add_argument("--jmx",         required=True)
    parser.add_argument("--users",       type=int, required=True)
    parser.add_argument("--rampup",      type=int, required=True)
    parser.add_argument("--duration",    type=int, required=True)
    parser.add_argument("--results-dir", required=True)
    args = parser.parse_args()

    run_test(
        inventory_file=args.inventory,
        jmx_file=args.jmx,
        users=args.users,
        rampup=args.rampup,
        duration=args.duration,
        results_dir=args.results_dir,
    )


if __name__ == "__main__":
    main()
