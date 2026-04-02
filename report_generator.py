#!/usr/bin/env python3
"""
report_generator.py - Generates a self-contained HTML report from JMeter JTL results.

Includes: summary stats, response time chart, error rate chart, throughput over time,
          infrastructure sizing used, and per-sampler breakdown table.
"""

import argparse
import json
import os
import sys
from datetime import datetime
from collections import defaultdict


# ── JTL parser ────────────────────────────────────────────────────────────────

def parse_jtl(jtl_path):
    rows = []
    with open(jtl_path, encoding="utf-8") as f:
        lines = f.readlines()

    header = lines[0].strip().split(",")
    col = {name: i for i, name in enumerate(header)}

    for line in lines[1:]:
        parts = line.strip().split(",")
        if len(parts) < 8:
            continue
        try:
            rows.append({
                "ts":      int(parts[col.get("timeStamp", 0)]),
                "elapsed": int(parts[col.get("elapsed", 1)]),
                "label":   parts[col.get("label", 2)],
                "code":    parts[col.get("responseCode", 3)],
                "success": parts[col.get("success", 7)].lower() == "true",
                "bytes":   int(parts[col.get("bytes", 9)] or 0),
            })
        except (ValueError, IndexError):
            continue
    return rows


def compute_stats(rows):
    if not rows:
        return {}

    total   = len(rows)
    success = sum(1 for r in rows if r["success"])
    errors  = total - success
    elapsed = sorted(r["elapsed"] for r in rows)
    ts_list = [r["ts"] for r in rows]
    duration_s = (max(ts_list) - min(ts_list)) / 1000 if len(ts_list) > 1 else 1
    tps = round(total / duration_s, 2)
    avg = sum(elapsed) // len(elapsed)

    def pct(p):
        return elapsed[int(len(elapsed) * p / 100)]

    # Per-label stats
    by_label = defaultdict(list)
    for r in rows:
        by_label[r["label"]].append(r)

    label_stats = []
    for label, lrows in sorted(by_label.items()):
        lt = len(lrows)
        ls = sum(1 for r in lrows if r["success"])
        le = [r["elapsed"] for r in lrows]
        le_sorted = sorted(le)
        label_stats.append({
            "label":   label,
            "samples": lt,
            "errors":  lt - ls,
            "err_pct": round((lt - ls) / lt * 100, 1),
            "avg":     sum(le) // len(le),
            "p90":     le_sorted[int(len(le_sorted) * 0.90)],
            "p95":     le_sorted[int(len(le_sorted) * 0.95)],
            "min":     min(le),
            "max":     max(le),
        })

    # Throughput over time (5s buckets)
    bucket_size = 5000  # ms
    min_ts = min(ts_list)
    buckets = defaultdict(int)
    err_buckets = defaultdict(int)
    for r in rows:
        b = (r["ts"] - min_ts) // bucket_size
        buckets[b] += 1
        if not r["success"]:
            err_buckets[b] += 1

    max_bucket = max(buckets.keys()) if buckets else 0
    tps_series  = [round(buckets.get(i, 0) / (bucket_size / 1000), 1) for i in range(max_bucket + 1)]
    err_series  = [round(err_buckets.get(i, 0) / (bucket_size / 1000), 1) for i in range(max_bucket + 1)]
    time_labels = [round(i * bucket_size / 1000, 0) for i in range(max_bucket + 1)]

    return {
        "total": total, "success": success, "errors": errors,
        "error_rate": round(errors / total * 100, 2),
        "avg": avg, "min": min(elapsed), "max": max(elapsed),
        "p90": pct(90), "p95": pct(95), "p99": pct(99),
        "tps": tps, "duration_s": round(duration_s, 1),
        "label_stats": label_stats,
        "tps_series": tps_series,
        "err_series": err_series,
        "time_labels": time_labels,
    }


# ── HTML template ─────────────────────────────────────────────────────────────

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Load Test Report - {title}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
          background: #0f1117; color: #e2e8f0; }}
  .header {{ background: linear-gradient(135deg, #1a1f2e 0%, #252d3d 100%);
             padding: 32px 40px; border-bottom: 1px solid #2d3748; }}
  .header h1 {{ font-size: 1.8rem; color: #63b3ed; }}
  .header p  {{ color: #718096; margin-top: 6px; font-size: 0.9rem; }}
  .container {{ max-width: 1400px; margin: 0 auto; padding: 32px 40px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
               gap: 16px; margin-bottom: 32px; }}
  .kpi {{ background: #1a1f2e; border: 1px solid #2d3748; border-radius: 10px;
          padding: 20px; text-align: center; }}
  .kpi .value {{ font-size: 2rem; font-weight: 700; color: #63b3ed; }}
  .kpi .label {{ font-size: 0.75rem; color: #718096; margin-top: 4px; text-transform: uppercase; }}
  .kpi.error .value {{ color: #fc8181; }}
  .kpi.good  .value {{ color: #68d391; }}
  .charts-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 24px; margin-bottom: 32px; }}
  .chart-box {{ background: #1a1f2e; border: 1px solid #2d3748; border-radius: 10px; padding: 24px; }}
  .chart-box h3 {{ color: #a0aec0; font-size: 0.85rem; text-transform: uppercase;
                   letter-spacing: 0.05em; margin-bottom: 16px; }}
  .table-box {{ background: #1a1f2e; border: 1px solid #2d3748; border-radius: 10px;
                padding: 24px; margin-bottom: 32px; overflow-x: auto; }}
  .table-box h3 {{ color: #a0aec0; font-size: 0.85rem; text-transform: uppercase;
                   letter-spacing: 0.05em; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
  th {{ background: #252d3d; color: #a0aec0; padding: 10px 14px; text-align: left;
        font-weight: 600; border-bottom: 1px solid #2d3748; }}
  td {{ padding: 10px 14px; border-bottom: 1px solid #1e2533; color: #cbd5e0; }}
  tr:hover td {{ background: #1e2533; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 4px;
            font-size: 0.75rem; font-weight: 600; }}
  .badge-ok  {{ background: #1c4532; color: #68d391; }}
  .badge-err {{ background: #742a2a; color: #fc8181; }}
  .infra-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
                 gap: 16px; margin-bottom: 32px; }}
  .infra-card {{ background: #1a1f2e; border: 1px solid #2d3748; border-radius: 10px; padding: 20px; }}
  .infra-card h4 {{ color: #63b3ed; margin-bottom: 12px; font-size: 0.95rem; }}
  .infra-row {{ display: flex; justify-content: space-between; padding: 4px 0;
                border-bottom: 1px solid #1e2533; font-size: 0.85rem; }}
  .infra-row:last-child {{ border-bottom: none; }}
  .infra-row .k {{ color: #718096; }}
  .infra-row .v {{ color: #e2e8f0; font-weight: 500; }}
  .section-title {{ font-size: 1.1rem; color: #a0aec0; margin-bottom: 16px;
                    padding-bottom: 8px; border-bottom: 1px solid #2d3748; }}
  @media (max-width: 768px) {{ .charts-grid {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="header">
  <h1>Load Test Report</h1>
  <p>{subtitle}</p>
</div>
<div class="container">

  <!-- KPIs -->
  <div class="kpi-grid">
    <div class="kpi"><div class="value">{total}</div><div class="label">Total Requests</div></div>
    <div class="kpi good"><div class="value">{success}</div><div class="label">Successful</div></div>
    <div class="kpi error"><div class="value">{error_rate}%</div><div class="label">Error Rate</div></div>
    <div class="kpi"><div class="value">{avg}ms</div><div class="label">Avg Response</div></div>
    <div class="kpi"><div class="value">{p90}ms</div><div class="label">P90 Response</div></div>
    <div class="kpi"><div class="value">{p95}ms</div><div class="label">P95 Response</div></div>
    <div class="kpi"><div class="value">{p99}ms</div><div class="label">P99 Response</div></div>
    <div class="kpi"><div class="value">{tps}</div><div class="label">Req/sec</div></div>
    <div class="kpi"><div class="value">{duration_s}s</div><div class="label">Duration</div></div>
    <div class="kpi"><div class="value">{concurrent_users}</div><div class="label">Concurrent Users</div></div>
  </div>

  <!-- Charts -->
  <div class="charts-grid">
    <div class="chart-box">
      <h3>Throughput over Time (req/s)</h3>
      <canvas id="tpsChart" height="200"></canvas>
    </div>
    <div class="chart-box">
      <h3>Error Rate over Time (err/s)</h3>
      <canvas id="errChart" height="200"></canvas>
    </div>
  </div>

  <!-- Per-sampler table -->
  <div class="table-box">
    <h3>Per-Sampler Breakdown</h3>
    <table>
      <thead>
        <tr>
          <th>Sampler</th><th>Samples</th><th>Errors</th><th>Err%</th>
          <th>Avg (ms)</th><th>P90 (ms)</th><th>P95 (ms)</th>
          <th>Min (ms)</th><th>Max (ms)</th><th>Status</th>
        </tr>
      </thead>
      <tbody>
        {label_rows}
      </tbody>
    </table>
  </div>

  <!-- Infrastructure -->
  <p class="section-title">Infrastructure Used (OCI)</p>
  <div class="infra-grid">
    {infra_cards}
  </div>

</div>

<script>
const tpsData = {tps_series};
const errData = {err_series};
const timeLabels = {time_labels};

const chartDefaults = {{
  responsive: true,
  plugins: {{ legend: {{ display: false }} }},
  scales: {{
    x: {{ ticks: {{ color: '#718096', maxTicksLimit: 10 }}, grid: {{ color: '#1e2533' }} }},
    y: {{ ticks: {{ color: '#718096' }}, grid: {{ color: '#1e2533' }} }},
  }}
}};

new Chart(document.getElementById('tpsChart'), {{
  type: 'line',
  data: {{
    labels: timeLabels,
    datasets: [{{ data: tpsData, borderColor: '#63b3ed', backgroundColor: 'rgba(99,179,237,0.1)',
                  fill: true, tension: 0.3, pointRadius: 0, borderWidth: 2 }}]
  }},
  options: {{ ...chartDefaults, scales: {{ ...chartDefaults.scales,
    x: {{ ...chartDefaults.scales.x, title: {{ display: true, text: 'Time (s)', color: '#718096' }} }},
    y: {{ ...chartDefaults.scales.y, title: {{ display: true, text: 'req/s', color: '#718096' }} }},
  }} }}
}});

new Chart(document.getElementById('errChart'), {{
  type: 'line',
  data: {{
    labels: timeLabels,
    datasets: [{{ data: errData, borderColor: '#fc8181', backgroundColor: 'rgba(252,129,129,0.1)',
                  fill: true, tension: 0.3, pointRadius: 0, borderWidth: 2 }}]
  }},
  options: {{ ...chartDefaults, scales: {{ ...chartDefaults.scales,
    x: {{ ...chartDefaults.scales.x, title: {{ display: true, text: 'Time (s)', color: '#718096' }} }},
    y: {{ ...chartDefaults.scales.y, title: {{ display: true, text: 'err/s', color: '#718096' }} }},
  }} }}
}});
</script>
</body>
</html>
"""


def build_label_rows(label_stats):
    rows = []
    for s in label_stats:
        badge = f'<span class="badge badge-err">{s["err_pct"]}%</span>' if s["err_pct"] > 0 \
                else '<span class="badge badge-ok">OK</span>'
        rows.append(
            f'<tr><td>{s["label"]}</td>'
            f'<td>{s["samples"]}</td>'
            f'<td>{s["errors"]}</td>'
            f'<td>{s["err_pct"]}%</td>'
            f'<td>{s["avg"]}</td>'
            f'<td>{s["p90"]}</td>'
            f'<td>{s["p95"]}</td>'
            f'<td>{s["min"]}</td>'
            f'<td>{s["max"]}</td>'
            f'<td>{badge}</td></tr>'
        )
    return "\n".join(rows)


def build_infra_cards(sizing, inventory):
    cards = []

    def card(title, rows_data):
        rows_html = "".join(
            f'<div class="infra-row"><span class="k">{k}</span><span class="v">{v}</span></div>'
            for k, v in rows_data
        )
        return f'<div class="infra-card"><h4>{title}</h4>{rows_html}</div>'

    w = sizing.get("workers", {})
    c = sizing.get("controller", {})
    net = sizing.get("network", {})
    cost = sizing.get("cost_estimate_usd", {})

    cards.append(card("Worker VMs", [
        ("Count",       w.get("count", "-")),
        ("Shape",       w.get("shape", "-")),
        ("vCPUs each",  w.get("ocpus", "-")),
        ("RAM each",    f'{w.get("ram_gb", "-")} GB'),
        ("Disk each",   f'{w.get("disk_gb", "-")} GB'),
        ("JVM Heap",    w.get("jvm_heap", "-")),
    ]))

    cards.append(card("Controller VM", [
        ("Count",    c.get("count", 1)),
        ("Shape",    c.get("shape", "-")),
        ("vCPUs",    c.get("ocpus", "-")),
        ("RAM",      f'{c.get("ram_gb", "-")} GB'),
        ("Disk",     f'{c.get("disk_gb", "-")} GB'),
        ("JVM Heap", c.get("jvm_heap", "-")),
    ]))

    totals = sizing.get("totals", {})
    cards.append(card("Totals", [
        ("Total VMs",   totals.get("total_vms", "-")),
        ("Total vCPUs", totals.get("total_ocpus", "-")),
        ("Total RAM",   f'{totals.get("total_ram_gb", "-")} GB'),
        ("Total Disk",  f'{totals.get("total_disk_gb", "-")} GB'),
        ("Bandwidth",   f'{net.get("bandwidth_mbps", "-")} Mbps'),
    ]))

    cards.append(card("Cost Estimate (OCI)", [
        ("Per worker/hr",  f'${cost.get("per_worker_per_hour", "-")}'),
        ("Controller/hr",  f'${cost.get("controller_per_hour", "-")}'),
        ("Test hours",     cost.get("estimated_test_hours", "-")),
        ("Total estimate", f'${cost.get("estimated_total_usd", "-")} USD'),
        ("Note",           "us-ashburn-1 pricing"),
    ]))

    # Worker IPs from inventory
    if inventory and "workers" in inventory:
        ip_rows = [(f'Worker {w["name"]}', f'{w["public_ip"]} ({w["users"]} users)')
                   for w in inventory["workers"]]
        ip_rows.append(("Controller", inventory["controller"]["public_ip"]))
        cards.append(card("VM IP Addresses", ip_rows))

    return "\n".join(cards)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Generate HTML load test report")
    parser.add_argument("--results-dir", required=True)
    parser.add_argument("--sizing",      required=True)
    parser.add_argument("--inventory",   required=True)
    parser.add_argument("--users",       type=int, required=True)
    parser.add_argument("--har",         required=True)
    parser.add_argument("--output-dir",  required=True)
    args = parser.parse_args()

    jtl_path = os.path.join(args.results_dir, "results.jtl")
    if not os.path.exists(jtl_path):
        print(f"[ERROR] JTL not found: {jtl_path}", file=sys.stderr)
        sys.exit(1)

    with open(args.sizing) as f:
        sizing = json.load(f)

    inventory = {}
    if os.path.exists(args.inventory):
        with open(args.inventory) as f:
            inventory = json.load(f)

    stats_path = os.path.join(args.results_dir, "stats.json")
    if os.path.exists(stats_path):
        with open(stats_path) as f:
            stats = json.load(f)
    else:
        print("[INFO] Parsing JTL for stats...")
        rows = parse_jtl(jtl_path)
        stats = compute_stats(rows)

    # If stats came from run_distributed (simpler format), re-parse for charts
    if "tps_series" not in stats:
        rows = parse_jtl(jtl_path)
        stats = compute_stats(rows)

    os.makedirs(args.output_dir, exist_ok=True)

    har_name = os.path.basename(args.har)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    html = HTML_TEMPLATE.format(
        title=har_name,
        subtitle=f"HAR: {har_name} | {args.users} concurrent users | Generated: {now}",
        total=stats.get("total", 0),
        success=stats.get("success", 0),
        error_rate=stats.get("error_rate", 0),
        avg=stats.get("avg", 0),
        p90=stats.get("p90", 0),
        p95=stats.get("p95", 0),
        p99=stats.get("p99", 0),
        tps=stats.get("tps", 0),
        duration_s=stats.get("duration_s", 0),
        concurrent_users=args.users,
        label_rows=build_label_rows(stats.get("label_stats", [])),
        infra_cards=build_infra_cards(sizing, inventory),
        tps_series=json.dumps(stats.get("tps_series", [])),
        err_series=json.dumps(stats.get("err_series", [])),
        time_labels=json.dumps(stats.get("time_labels", [])),
    )

    out_path = os.path.join(args.output_dir, "index.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"[OK] Report saved: {out_path}")


if __name__ == "__main__":
    main()
