# OCI Distributed Load Test Orchestrator

> End-to-end load testing pipeline: capture browser traffic → convert to JMeter → auto-provision OCI infrastructure → run distributed test → generate HTML report. Designed to run entirely from **OCI Cloud Shell** with a single command.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![JMeter](https://img.shields.io/badge/JMeter-5.6.3-red.svg)](https://jmeter.apache.org/)
[![OCI](https://img.shields.io/badge/Oracle%20Cloud-Infrastructure-orange.svg)](https://cloud.oracle.com/)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://python.org)

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Repository Structure](#repository-structure)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [File Reference](#file-reference)
  - [run_loadtest.sh](#run_loadtestsh)
  - [har_to_jmx.py](#har_to_jmxpy)
  - [size_calculator.py](#size_calculatorpy)
  - [oci_deploy.py](#oci_deploypy)
  - [setup_workers.py](#setup_workerspy)
  - [run_distributed.py](#run_distributedpy)
  - [report_generator.py](#report_generatorpy)
- [VM Sizing Logic](#vm-sizing-logic)
- [OCI Permissions](#oci-permissions)
- [Output Structure](#output-structure)
- [Known Limitations](#known-limitations)
- [License](#license)

---

## Overview

This toolset automates the full lifecycle of a distributed load test on Oracle Cloud Infrastructure:

1. You capture real browser traffic as a `.har` file from Chrome/Firefox DevTools
2. You run one command with the HAR file and a target user count
3. The pipeline converts the HAR to a JMeter test plan, calculates how many OCI VMs are needed, provisions them, installs JMeter, runs the test in distributed mode, collects results, generates an HTML report, and destroys all VMs

No manual infrastructure setup. No JMeter GUI. No post-processing scripts.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                         OCI Cloud Shell                                  │
│                                                                          │
│   run_loadtest.sh myapp.har 2000                                         │
│         │                                                                │
│         ├─ Step 1 ──► har_to_jmx.py ──────────► myapp.jmx              │
│         │              Parses HAR entries                                │
│         │              Filters static/CDN assets                        │
│         │              Builds JMeter XML test plan                      │
│         │                                                                │
│         ├─ Step 2 ──► size_calculator.py ──────► sizing.json            │
│         │              Calculates worker count                           │
│         │              Selects OCI shape (E4.Flex)                      │
│         │              Estimates cost                                    │
│         │                                                                │
│         ├─ Step 3 ──► oci_deploy.py ───────────► inventory.json         │
│         │              Creates VCN + subnet                              │
│         │              Creates security list                             │
│         │              Launches worker VMs                               │
│         │              Launches controller VM                            │
│         │                                                                │
│         ├─ Step 4 ──► setup_workers.py                                  │
│         │              SSH into each VM                                  │
│         │              Installs Java 17 + JMeter 5.6.3                  │
│         │              Configures JVM heap                               │
│         │              Starts jmeter-server on workers                  │
│         │              Uploads JMX to controller                        │
│         │                                                                │
│         ├─ Step 5 ──► run_distributed.py ──────► results/               │
│         │              Triggers test from controller                     │
│         │              Streams live output                               │
│         │              Collects JTL + logs via SCP                      │
│         │                                                                │
│         ├─ Step 6 ──► report_generator.py ────► report/index.html       │
│         │              Parses JTL CSV                                    │
│         │              Computes P90/P95/P99                              │
│         │              Renders dark-theme HTML + charts                 │
│         │                                                                │
│         └─ Step 7 ──► oci_deploy.py --destroy                           │
│                        Terminates all VMs                                │
│                        Removes VCN and network resources                 │
└─────────────────────────────────────────────────────────────────────────┘

                         OCI Infrastructure (ephemeral)
┌──────────────────────────────────────────────────────────────────────────┐
│  VCN 10.0.0.0/16                                                         │
│  Subnet 10.0.1.0/24                                                      │
│                                                                          │
│  ┌─────────────────┐    RMI :1099/:4000    ┌──────────────────────┐     │
│  │  Controller VM  │ ◄──────────────────── │  Worker VM 1         │     │
│  │  VM.E4.Flex     │                        │  VM.E4.Flex          │     │
│  │  2 OCPU / 8 GB  │ ◄──────────────────── │  Worker VM 2         │     │
│  │  jmeter -n -R   │                        │  VM.E4.Flex          │     │
│  └────────┬────────┘ ◄──────────────────── │  Worker VM N         │     │
│           │                                 └──────────────────────┘     │
│           │ HTTPS                                    │ HTTPS             │
│           └──────────────────┬──────────────────────┘                   │
│                              ▼                                           │
│                    Target Application                                    │
│                    (your web server)                                     │
└──────────────────────────────────────────────────────────────────────────┘
```

### Data flow

```
Browser DevTools
      │
      │  Export as .har
      ▼
  myapp.har  ──►  har_to_jmx.py  ──►  myapp.jmx
                                            │
                                            │  SCP upload
                                            ▼
                                     Controller VM
                                            │
                                            │  JMeter -R (RMI)
                              ┌─────────────┼─────────────┐
                              ▼             ▼             ▼
                          Worker 1      Worker 2      Worker N
                              │             │             │
                              └─────────────┴─────────────┘
                                            │
                                            │  results.jtl (SCP back)
                                            ▼
                                   report_generator.py
                                            │
                                            ▼
                                    report/index.html
```

---

## Repository Structure

```
loadtest/
├── run_loadtest.sh        # Main orchestrator — the only script you call
├── har_to_jmx.py          # HAR → JMX converter
├── size_calculator.py     # OCI VM sizing calculator
├── oci_deploy.py          # OCI infrastructure provisioner / destroyer
├── setup_workers.py       # Remote JMeter installer via SSH
├── run_distributed.py     # Distributed test runner + result collector
├── report_generator.py    # HTML report generator from JTL
└── README.md              # This file
```

---

## Prerequisites

All of the following are **pre-installed in OCI Cloud Shell**. No local setup needed.

| Tool | Version | Purpose |
|------|---------|---------|
| `oci` CLI | any | Provision OCI resources |
| `python3` | 3.8+ | Run all Python scripts |
| `ssh` / `scp` | any | Remote VM access |
| `ssh-keygen` | any | Generate ephemeral SSH key pair |
| `jq` | any | JSON parsing in shell |
| `bc` | any | Arithmetic in shell |

If running locally (not in Cloud Shell), ensure your OCI CLI is configured:

```bash
oci setup config
# or use instance principal / resource principal authentication
```

---

## Quick Start

### 1. Upload files to OCI Cloud Shell

Open OCI Cloud Shell from the OCI Console (top-right cloud icon), then upload your `.har` file and the `loadtest/` folder using the upload button, or clone this repo:

```bash
git clone https://github.com/your-org/oci-loadtest.git
cd oci-loadtest/loadtest
chmod +x run_loadtest.sh
```

### 2. Set your compartment

```bash
export OCI_COMPARTMENT_ID="ocid1.compartment.oc1..aaaaaaaaxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
```

### 3. Run the test

```bash
# Minimal — 500 users, default 5 min duration
./run_loadtest.sh myapp.har 500

# Full options — 2000 users, 2 min ramp-up, 10 min test, keep VMs after
./run_loadtest.sh myapp.har 2000 \
  --region us-ashburn-1 \
  --compartment ocid1.compartment.oc1..xxx \
  --rampup 120 \
  --duration 600 \
  --keep-vms

# Dry run — see the sizing plan without deploying anything
./run_loadtest.sh myapp.har 2000 --dry-run
```

### 4. Get your report

When the test finishes, the HTML report is at:

```
run_myapp_20260402_143022/report/index.html
```

Download it from Cloud Shell using the download button, or view it directly in a browser.

---

## File Reference

---

### `run_loadtest.sh`

The main entry point. Orchestrates all 7 steps in sequence, handles logging, argument parsing, and cleanup.

**Usage:**

```bash
./run_loadtest.sh <har_file> <concurrent_users> [options]
```

**Arguments:**

| Argument | Required | Description |
|----------|----------|-------------|
| `har_file` | yes | Path to the `.har` file captured from browser DevTools |
| `concurrent_users` | yes | Total number of virtual users to simulate |
| `--region` | no | OCI region (default: `us-ashburn-1`) |
| `--compartment` | no | OCI compartment OCID (default: `$OCI_COMPARTMENT_ID`) |
| `--rampup` | no | Seconds to ramp up to full user count (default: `users / 10`, min 30) |
| `--duration` | no | Test duration in seconds (default: `300`) |
| `--keep-vms` | no | Do not destroy VMs after the test completes |
| `--dry-run` | no | Print the sizing plan and exit without deploying |

**Example input:**

```bash
./run_loadtest.sh portal.har 1000 --region eu-frankfurt-1 --duration 600
```

**Example output (console):**

```
╔══════════════════════════════════════════════════════════╗
║         OCI Distributed Load Test Orchestrator           ║
╚══════════════════════════════════════════════════════════╝
[INFO] HAR file        : portal.har
[INFO] Concurrent users: 1000
[INFO] Ramp-up         : 100s
[INFO] Duration        : 600s
[INFO] OCI Region      : eu-frankfurt-1

━━━ STEP 1: Converting HAR to JMX ━━━
[OK] 12 samplers | base host: portal.example.com | users: 1000

━━━ STEP 2: Calculating VM sizing ━━━
  Worker VMs   : 1 × VM.Standard.E4.Flex
  Worker spec  : 8 OCPU / 32 GB RAM / 100 GB disk
  Controller   : 1 × VM.Standard.E4.Flex (2 OCPU / 8 GB RAM)
  Total VMs    : 2
  Bandwidth    : 210 Mbps
  Est. cost    : ~$1.47 USD (3h run)

━━━ STEP 3: Deploying OCI infrastructure ━━━
[OK] Availability Domain: AD-1
[NET] Creating VCN...
[VM] Launching jmeter-worker-1-lt1743600000 (VM.Standard.E4.Flex 8OCPU/32GB)...
[VM] Launching jmeter-controller-lt1743600000 (VM.Standard.E4.Flex 2OCPU/8GB)...
[OK] Worker 1: 130.61.45.12 (1000 users)
[OK] Controller: 130.61.45.99

━━━ STEP 4: Installing JMeter on worker VMs ━━━
[SETUP] Setting up worker-1 (130.61.45.12)...
  [OK] worker-1 configured
[SETUP] Uploading JMX to controller...
  [OK] JMX uploaded

━━━ STEP 5: Running distributed load test ━━━
  [JMETER] summary +  1200 in 00:00:10 = 120.0/s Avg: 312 Err: 0 (0.00%)
  [JMETER] summary +  2400 in 00:00:10 = 240.0/s Avg: 298 Err: 0 (0.00%)
  ...

━━━ STEP 6: Generating HTML report ━━━
[OK] Report saved: run_portal_20260402_143022/report/index.html

━━━ STEP 7: Destroying OCI infrastructure ━━━
[OK] All resources destroyed.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Load test complete!
  Report : run_portal_20260402_143022/report/index.html
  Log    : loadtest_20260402_143022.log
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

**Log file:** Every run produces `loadtest_<timestamp>.log` with the full output.

---

### `har_to_jmx.py`

Converts a browser HAR (HTTP Archive) file into a JMeter-compatible `.jmx` test plan.

**What it does:**
- Parses all HTTP entries from the HAR
- Filters out static assets (`.png`, `.css`, `.js`, `.woff`, etc.) — these inflate test plans without adding value
- Filters out external CDN domains (Google Fonts, Cloudflare, Apple Pay, etc.)
- Builds proper JMeter XML with: Cookie Manager, Cache Manager, HTTP Defaults, Thread Group, per-request HTTP Samplers with Header Managers, UniformRandomTimer think times, Response Assertion (HTTP 200), and Result Collectors
- Encodes POST bodies — `application/x-www-form-urlencoded` params are parsed into individual JMeter `HTTPArgument` elements; raw bodies are set as `postBodyRaw`
- Think times are derived from the actual elapsed time of the previous request, capped between 500ms and 3000ms

**Usage:**

```bash
python3 har_to_jmx.py <input.har> <output.jmx> [--users N] [--rampup S] [--duration S]
```

**Arguments:**

| Argument | Default | Description |
|----------|---------|-------------|
| `har` | required | Input `.har` file path |
| `jmx` | required | Output `.jmx` file path |
| `--users` | `100` | Number of concurrent threads in the Thread Group |
| `--rampup` | `60` | Ramp-up period in seconds |
| `--duration` | `300` | Test duration in seconds (scheduler mode) |

**Example:**

```bash
python3 har_to_jmx.py portal.har portal_test.jmx --users 500 --rampup 60 --duration 300
```

**Example output:**

```
[OK] 15 samplers | base host: uatportal.nibtt.net | users: 500 | rampup: 60s | duration: 300s
[OK] JMX saved: portal_test.jmx
```

**Filtered assets (not included in JMX):**

```
Static extensions : .png .jpg .gif .ico .svg .woff .woff2 .ttf .eot .css .js .cur .html .htm .map .txt
External domains  : fonts.googleapis.com, fonts.gstatic.com, cdnjs.cloudflare.com,
                    code.jquery.com, applepay.cdn-apple.com, cdn.anglpay.gr4vy.app
```

**JMX structure generated:**

```xml
<jmeterTestPlan>
  <TestPlan>
    <CookieManager />          <!-- Handles session cookies automatically -->
    <CacheManager />           <!-- Simulates browser cache -->
    <ConfigTestElement />      <!-- HTTP Defaults: host, port, protocol -->
    <ThreadGroup>              <!-- N users, ramp-up, duration -->
      <HTTPSamplerProxy />     <!-- #01 POST /path -->
        <HeaderManager />      <!-- Per-request headers -->
        <UniformRandomTimer /> <!-- Think time -->
      <HTTPSamplerProxy />     <!-- #02 GET /path -->
        ...
      <ResponseAssertion />    <!-- Assert HTTP 200 -->
      <ResultCollector />      <!-- Aggregate Report → results.jtl -->
      <ResultCollector />      <!-- View Results Tree (disabled) -->
    </ThreadGroup>
  </TestPlan>
</jmeterTestPlan>
```

---

### `size_calculator.py`

Calculates the optimal number and specification of OCI VMs needed to generate the target concurrent user load with JMeter.

**Sizing rules:**
- Prefers fewer, larger VMs over many small ones (reduces network overhead and RMI coordination cost)
- Maximum 10 worker VMs (JMeter distributed mode practical limit)
- JVM heap is automatically tuned per shape to use ~75% of available RAM
- Bandwidth estimate: `users × 20 KB/s × 1.3 (TLS overhead)`, rounded up to nearest 10 Mbps
- Cost estimate assumes 3 hours total (1h setup + 2h test) using OCI us-ashburn-1 E4.Flex pricing

**Usage:**

```bash
python3 size_calculator.py --users <N> --output <sizing.json>
```

**Arguments:**

| Argument | Required | Description |
|----------|----------|-------------|
| `--users` | yes | Target concurrent user count |
| `--output` | yes | Output JSON file path |

**Example:**

```bash
python3 size_calculator.py --users 2000 --output sizing.json
```

**Example console output:**

```
=======================================================
  Sizing Plan for 2000 concurrent users
=======================================================
  Worker VMs   : 1 × VM.Standard.E4.Flex
  Worker spec  : 16 OCPU / 64 GB RAM / 200 GB disk
  Controller   : 1 × VM.Standard.E4.Flex (2 OCPU / 8 GB RAM)
  Total VMs    : 2
  Bandwidth    : 420 Mbps
  Est. cost    : ~$2.63 USD (3h run)
=======================================================
```

**Example `sizing.json` output:**

```json
{
  "concurrent_users": 2000,
  "worker_shape_key": "worker_large",
  "workers": {
    "count": 1,
    "shape": "VM.Standard.E4.Flex",
    "ocpus": 16,
    "ram_gb": 64,
    "disk_gb": 200,
    "jvm_heap": "-Xms16g -Xmx48g",
    "users_per_worker": 2000,
    "user_distribution": [2000]
  },
  "controller": {
    "count": 1,
    "shape": "VM.Standard.E4.Flex",
    "ocpus": 2,
    "ram_gb": 8,
    "disk_gb": 100,
    "jvm_heap": "-Xms2g -Xmx6g"
  },
  "network": {
    "bandwidth_mbps": 420,
    "load_balancer": "OCI Load Balancer Flexible"
  },
  "totals": {
    "total_vms": 2,
    "total_ocpus": 18,
    "total_ram_gb": 72,
    "total_disk_gb": 300
  },
  "cost_estimate_usd": {
    "per_worker_per_hour": 0.496,
    "controller_per_hour": 0.062,
    "estimated_test_hours": 3,
    "estimated_total_usd": 2.63,
    "note": "Estimate for us-ashburn-1. Actual cost may vary."
  },
  "os": "Oracle Linux 8.9"
}
```

**Shape selection table:**

| Concurrent Users | Workers | Shape | OCPUs | RAM | Disk | JVM Heap |
|-----------------|---------|-------|-------|-----|------|----------|
| 1 – 500 | 1 | VM.Standard.E4.Flex | 4 | 16 GB | 100 GB | `-Xms4g -Xmx12g` |
| 501 – 1,000 | 1 | VM.Standard.E4.Flex | 8 | 32 GB | 100 GB | `-Xms8g -Xmx24g` |
| 1,001 – 2,000 | 1 | VM.Standard.E4.Flex | 16 | 64 GB | 200 GB | `-Xms16g -Xmx48g` |
| 2,001 – 4,000 | 2 | VM.Standard.E4.Flex | 16 | 64 GB | 200 GB | `-Xms16g -Xmx48g` |
| 4,001 – 6,000 | 3 | VM.Standard.E4.Flex | 16 | 64 GB | 200 GB | `-Xms16g -Xmx48g` |
| 6,001 – 8,000 | 4 | VM.Standard.E4.Flex | 16 | 64 GB | 200 GB | `-Xms16g -Xmx48g` |
| 8,001 – 20,000 | 5–10 | VM.Standard.E4.Flex | 16 | 64 GB | 200 GB | `-Xms16g -Xmx48g` |

Controller is always: `VM.Standard.E4.Flex` — 2 OCPU / 8 GB RAM / 100 GB disk.

---

### `oci_deploy.py`

Provisions or destroys all OCI infrastructure needed for the load test. Uses the `oci` CLI under the hood (no OCI Python SDK required).

**Deploy mode — creates:**
- RSA 4096-bit SSH key pair (stored in the work directory)
- VCN (`10.0.0.0/16`)
- Internet Gateway + default route table update
- Security List with ingress rules: SSH (22), JMeter RMI (1099, 4000), ICMP
- Public subnet (`10.0.1.0/24`)
- N worker VMs + 1 controller VM (Oracle Linux 8, latest image)
- Waits for all instances to reach `RUNNING` state before returning

**Destroy mode — removes:**
- All compute instances (waits for `TERMINATED`)
- Subnet, Security List, Internet Gateway, VCN

**Usage:**

```bash
# Deploy
python3 oci_deploy.py \
  --sizing sizing.json \
  --compartment ocid1.compartment.oc1..xxx \
  --region us-ashburn-1 \
  --work-dir ./run_portal_20260402 \
  --output inventory.json

# Destroy
python3 oci_deploy.py \
  --destroy \
  --inventory inventory.json \
  --region us-ashburn-1
```

**Arguments:**

| Argument | Mode | Description |
|----------|------|-------------|
| `--sizing` | deploy | Path to `sizing.json` from `size_calculator.py` |
| `--compartment` | deploy | OCI compartment OCID |
| `--region` | both | OCI region (default: `us-ashburn-1`) |
| `--work-dir` | deploy | Directory to store SSH keys and temp files |
| `--output` | deploy | Output path for `inventory.json` |
| `--destroy` | destroy | Enable destroy mode |
| `--inventory` | destroy | Path to `inventory.json` from a previous deploy |

**Example `inventory.json` output:**

```json
{
  "tag": "lt1743600000",
  "region": "us-ashburn-1",
  "compartment_id": "ocid1.compartment.oc1..xxx",
  "ssh_key": "/home/user/run_portal/jmeter_key",
  "network": {
    "vcn_id": "ocid1.vcn.oc1.iad.xxx",
    "igw_id": "ocid1.internetgateway.oc1.iad.xxx",
    "rt_id":  "ocid1.routetable.oc1.iad.xxx",
    "sl_id":  "ocid1.securitylist.oc1.iad.xxx",
    "subnet_id": "ocid1.subnet.oc1.iad.xxx"
  },
  "workers": [
    {
      "id": "ocid1.instance.oc1.iad.xxx",
      "name": "worker-1",
      "public_ip": "130.61.45.12",
      "users": 2000
    }
  ],
  "controller": {
    "id": "ocid1.instance.oc1.iad.yyy",
    "public_ip": "130.61.45.99"
  },
  "worker_ips_csv": "130.61.45.12",
  "jmx_remote_path": "/tmp/portal.jmx"
}
```

---

### `setup_workers.py`

Installs JMeter on every VM (workers and controller) via SSH and SCP. Uses only standard Unix tools — no Python SSH libraries required.

**What it does on each VM:**
1. Waits for SSH to become available (polls every 10s, up to 5 minutes)
2. Installs `java-17-openjdk-headless` via `dnf` / `yum`
3. Downloads Apache JMeter 5.6.3 from the official Apache archive
4. Configures JVM heap in `bin/setenv.sh` based on the shape
5. Writes `user.properties` with distributed testing settings (RMI ports, CSV save config)
6. Opens firewall ports 22, 1099, 4000 via `firewall-cmd`
7. On workers: starts `jmeter-server` as a background daemon
8. On controller: uploads the `.jmx` file via SCP
9. Updates `inventory.json` with `worker_ips_csv` and `jmx_remote_path`

**Usage:**

```bash
python3 setup_workers.py \
  --inventory inventory.json \
  --jmx portal.jmx \
  --work-dir ./run_portal_20260402
```

**Arguments:**

| Argument | Required | Description |
|----------|----------|-------------|
| `--inventory` | yes | Path to `inventory.json` from `oci_deploy.py` |
| `--jmx` | yes | Local path to the `.jmx` file to upload |
| `--work-dir` | yes | Directory where per-VM setup scripts are written |

**Example output:**

```
[SETUP] Waiting for SSH availability on all VMs...
  Waiting for SSH on 130.61.45.12... ready
  Waiting for SSH on 130.61.45.99... ready

[SETUP] Setting up worker-1 (130.61.45.12)...
  [SETUP] Installing Java...
  [SETUP] Downloading JMeter 5.6.3...
  [SETUP] Configuring JMeter JVM heap (-Xms16g -Xmx48g)...
  [SETUP] Opening firewall ports...
  [SETUP] Role: worker
  Worker JMeter server started
  [OK] worker-1 configured

[SETUP] Setting up controller (130.61.45.99)...
  [OK] controller configured

[SETUP] Uploading JMX to controller (130.61.45.99)...
  [OK] JMX uploaded

[OK] All 2 VMs configured and ready.
```

---

### `run_distributed.py`

Triggers the JMeter distributed test from the controller VM, streams live output, and collects all result files back to the local machine.

**What it does:**
1. Reads `inventory.json` to get controller IP, worker IPs, and SSH key
2. Verifies `jmeter-server` is running on each worker (auto-restarts if not)
3. Builds and executes the JMeter command on the controller via SSH:
   ```
   jmeter -n -t <jmx> -R <worker1>,<worker2> -l results.jtl -Jthreads=N -Jrampup=S -Jduration=S
   ```
4. Streams JMeter's stdout in real time to your terminal
5. After completion, SCPs `results.jtl` and `jmeter_run.log` from the controller
6. SCPs `jmeter-server.log` from each worker
7. Parses the JTL and prints a quick summary table
8. Saves `stats.json` alongside the JTL

**Usage:**

```bash
python3 run_distributed.py \
  --inventory inventory.json \
  --jmx portal.jmx \
  --users 2000 \
  --rampup 120 \
  --duration 300 \
  --results-dir ./run_portal/results
```

**Arguments:**

| Argument | Required | Description |
|----------|----------|-------------|
| `--inventory` | yes | Path to `inventory.json` |
| `--jmx` | yes | Local JMX path (used to derive remote path) |
| `--users` | yes | Total concurrent users |
| `--rampup` | yes | Ramp-up seconds |
| `--duration` | yes | Test duration seconds |
| `--results-dir` | yes | Local directory to save collected results |

**Example output:**

```
[RUN] Controller : 130.61.45.99
[RUN] Workers    : 130.61.45.12
[RUN] Users      : 2000 | Ramp-up: 120s | Duration: 300s
[RUN] Verifying JMeter server on workers...
  [OK] worker-1 (130.61.45.12) - JMeter server running

[RUN] Starting distributed test...

  [JMETER] summary +   3200 in 00:00:10 = 320.0/s Avg:  412 Min:   93 Max: 2100 Err:   0 (0.00%)
  [JMETER] summary +   6400 in 00:00:10 = 640.0/s Avg:  398 Min:   91 Max: 1980 Err:   0 (0.00%)
  [JMETER] summary =  32000 in 00:01:40 = 320.0/s Avg:  405 Min:   91 Max: 2754 Err: 128 (0.40%)

==================================================
  QUICK RESULTS SUMMARY
==================================================
  total_requests           : 32000
  successful               : 31872
  errors                   : 128
  error_rate               : 0.4%
  avg_response_ms          : 405
  p90_response_ms          : 812
  p95_response_ms          : 1043
  p99_response_ms          : 1876
  min_response_ms          : 91
  max_response_ms          : 2754
  throughput_rps           : 320.0
  duration_seconds         : 300.1
==================================================
```

**`stats.json` output:**

```json
{
  "total_requests": 32000,
  "successful": 31872,
  "errors": 128,
  "error_rate": "0.4%",
  "avg_response_ms": 405,
  "p90_response_ms": 812,
  "p95_response_ms": 1043,
  "p99_response_ms": 1876,
  "min_response_ms": 91,
  "max_response_ms": 2754,
  "throughput_rps": 320.0,
  "duration_seconds": 300.1
}
```

---

### `report_generator.py`

Parses the JTL results file and generates a self-contained, dark-theme HTML report with interactive charts. No external dependencies — the HTML file embeds everything and loads Chart.js from a CDN.

**What it includes:**
- 10 KPI cards: total requests, successful, error rate, avg/P90/P95/P99 response times, req/sec, duration, concurrent users
- Throughput over time chart (5-second buckets, line chart)
- Error rate over time chart (5-second buckets, line chart)
- Per-sampler breakdown table with avg, P90, P95, min, max, error count and badge
- Infrastructure section: worker specs, controller specs, totals, cost estimate, VM IP addresses

**Usage:**

```bash
python3 report_generator.py \
  --results-dir ./run_portal/results \
  --sizing sizing.json \
  --inventory inventory.json \
  --users 2000 \
  --har portal.har \
  --output-dir ./run_portal/report
```

**Arguments:**

| Argument | Required | Description |
|----------|----------|-------------|
| `--results-dir` | yes | Directory containing `results.jtl` (and optionally `stats.json`) |
| `--sizing` | yes | Path to `sizing.json` from `size_calculator.py` |
| `--inventory` | yes | Path to `inventory.json` from `oci_deploy.py` |
| `--users` | yes | Concurrent user count (for display) |
| `--har` | yes | Original HAR filename (for display in report title) |
| `--output-dir` | yes | Directory where `index.html` will be written |

**Example output:**

```
[INFO] Parsing JTL for stats...
[OK] Report saved: run_portal_20260402_143022/report/index.html
```

**Report sections:**

```
┌─────────────────────────────────────────────────────────────┐
│  Load Test Report                                           │
│  HAR: portal.har | 2000 concurrent users | 2026-04-02      │
├─────────────────────────────────────────────────────────────┤
│  [32000]  [31872]  [0.4%]  [405ms]  [812ms]  [1043ms] ...  │
│  Total    Success  Errors  Avg      P90      P95            │
├─────────────────────────────────────────────────────────────┤
│  Throughput over Time (req/s)  │  Error Rate over Time      │
│  [line chart]                  │  [line chart]              │
├─────────────────────────────────────────────────────────────┤
│  Per-Sampler Breakdown                                      │
│  Sampler | Samples | Errors | Err% | Avg | P90 | P95 | ... │
├─────────────────────────────────────────────────────────────┤
│  Infrastructure Used (OCI)                                  │
│  [Worker VMs] [Controller] [Totals] [Cost] [IP Addresses]  │
└─────────────────────────────────────────────────────────────┘
```

---

## VM Sizing Logic

The calculator always tries to fit the load into the fewest VMs possible, starting from the largest shape and working down. The cap is 10 workers.

```
Input: concurrent_users = 3500

Try worker_large  (2000 users/VM): ceil(3500/2000) = 2 workers  ✓ (≤10)
→ Selected: 2 × VM.Standard.E4.Flex (16 OCPU / 64 GB)

User distribution: [1750, 1750]
```

```
Input: concurrent_users = 500

Try worker_large  (2000 users/VM): ceil(500/2000) = 1 worker  ✓
→ Selected: 1 × VM.Standard.E4.Flex (16 OCPU / 64 GB)

But size_calculator also checks worker_medium and worker_small first
to avoid over-provisioning. For 500 users:

Try worker_large  → 1 VM  ✓
Try worker_medium → 1 VM  ✓
Try worker_small  → 1 VM  ✓
→ Selected: worker_small (most cost-efficient for ≤500 users)
```

The actual selection logic iterates `[worker_large, worker_medium, worker_small]` and picks the first that results in ≤10 workers. For small user counts this means the smallest sufficient shape is chosen.

---

## OCI Permissions

The OCI identity (user or instance principal in Cloud Shell) needs these IAM policies in the target compartment:

```
Allow group LoadTestGroup to manage instances in compartment MyCompartment
Allow group LoadTestGroup to manage vcns in compartment MyCompartment
Allow group LoadTestGroup to manage subnets in compartment MyCompartment
Allow group LoadTestGroup to manage internet-gateways in compartment MyCompartment
Allow group LoadTestGroup to manage route-tables in compartment MyCompartment
Allow group LoadTestGroup to manage security-lists in compartment MyCompartment
Allow group LoadTestGroup to read images in tenancy
Allow group LoadTestGroup to read availability-domains in tenancy
```

OCI Cloud Shell uses your console user's identity automatically — no extra configuration needed if your user already has these permissions.

---

## Output Structure

Each run creates a timestamped directory:

```
run_<har_basename>_<YYYYMMDD_HHMMSS>/
│
├── <har_basename>.jmx          JMeter test plan (XML)
│
├── sizing.json                 VM sizing plan with shapes, costs, distribution
│
├── inventory.json              Deployed infrastructure: OCIDs, IPs, SSH key path
│
├── jmeter_key                  Generated RSA private key (chmod 600)
├── jmeter_key.pub              Generated RSA public key
│
├── setup_worker-1.sh           Remote setup script sent to worker-1
├── setup_controller.sh         Remote setup script sent to controller
│
├── results/
│   ├── results.jtl             Raw JMeter results in CSV format
│   ├── stats.json              Parsed statistics (P90, P95, P99, TPS, etc.)
│   ├── jmeter_run.log          JMeter controller log
│   ├── worker_worker-1.log     jmeter-server log from worker 1
│   └── worker_worker-N.log     jmeter-server log from worker N
│
└── report/
    └── index.html              Self-contained HTML report (open in any browser)
```

Additionally, in the `loadtest/` directory:

```
loadtest_<YYYYMMDD_HHMMSS>.log  Full orchestration log with timestamps
```

---

## Known Limitations

**Oracle ADF / WebCenter session correlation**

The HAR captured from Oracle ADF portals contains dynamic session tokens:
- `javax.faces.ViewState` — a server-side state token that changes per request
- `Adf-Window-Id` — unique per browser window/session

The generated JMX records the values captured at HAR export time. For realistic multi-user simulation, you need to add JMeter **Regex Extractors** to capture these values from each response and correlate them into subsequent requests. Without correlation, all virtual users will share the same recorded session tokens, which will cause server-side errors under load.

Example extractor to add after the first sampler:

```
Regular Expression Extractor:
  Reference Name : viewState
  Regular Expr   : javax\.faces\.ViewState[^>]*value="([^"]+)"
  Template       : $1$
  Match No.      : 1
```

Then replace the hardcoded `javax.faces.ViewState` value in POST bodies with `${viewState}`.

**RMI SSL disabled**

JMeter's distributed mode uses RMI for controller-worker communication. This setup disables RMI SSL (`server.rmi.ssl.disable=true`) for simplicity. For tests against sensitive environments, enable SSL and configure keystores accordingly.

**Single availability domain**

All VMs are launched in the first available AD of the selected region. For very large tests (>10,000 users) across multiple ADs, modify `oci_deploy.py` to distribute workers across ADs.

**Result collection**

Results are collected from the controller only. In JMeter distributed mode, the controller aggregates results from all workers in real time into a single JTL file. Individual worker JTL files are not separately collected (only the server logs are).

---

## License

MIT License — see [LICENSE](LICENSE) for details.
