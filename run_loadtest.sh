#!/usr/bin/env bash
# =============================================================================
# run_loadtest.sh - End-to-end load test orchestrator for OCI
# Usage: ./run_loadtest.sh <har_file> <concurrent_users> [options]
#
# Options:
#   --region       OCI region (default: us-ashburn-1)
#   --compartment  OCI compartment OCID (default: from env OCI_COMPARTMENT_ID)
#   --rampup       Ramp-up seconds (default: auto = users/10)
#   --duration     Test duration in seconds (default: 300)
#   --keep-vms     Do not destroy VMs after test (default: destroy)
#   --dry-run      Show plan without deploying
#
# Requirements (OCI Cloud Shell has all of these pre-installed):
#   - oci cli, python3, ssh, jq, bc
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
LOG_FILE="${SCRIPT_DIR}/loadtest_${TIMESTAMP}.log"

# ── Colors ────────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; NC='\033[0m'

log()  { echo -e "${GREEN}[$(date +%H:%M:%S)]${NC} $*" | tee -a "$LOG_FILE"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*" | tee -a "$LOG_FILE"; }
err()  { echo -e "${RED}[ERROR]${NC} $*" | tee -a "$LOG_FILE"; exit 1; }
info() { echo -e "${CYAN}[INFO]${NC} $*" | tee -a "$LOG_FILE"; }
step() { echo -e "\n${BLUE}━━━ STEP $1: $2 ━━━${NC}" | tee -a "$LOG_FILE"; }

# ── Argument parsing ──────────────────────────────────────────────────────────
HAR_FILE=""
CONCURRENT_USERS=""
OCI_REGION="${OCI_REGION:-us-ashburn-1}"
COMPARTMENT_ID="${OCI_COMPARTMENT_ID:-}"
RAMPUP=""
DURATION=300
KEEP_VMS=false
DRY_RUN=false

usage() {
  echo "Usage: $0 <har_file> <concurrent_users> [options]"
  echo ""
  echo "Options:"
  echo "  --region       OCI region (default: us-ashburn-1)"
  echo "  --compartment  OCI compartment OCID"
  echo "  --rampup       Ramp-up seconds (default: users/10)"
  echo "  --duration     Test duration seconds (default: 300)"
  echo "  --keep-vms     Keep VMs after test"
  echo "  --dry-run      Show plan only, no deployment"
  exit 1
}

[[ $# -lt 2 ]] && usage

HAR_FILE="$1"; shift
CONCURRENT_USERS="$1"; shift

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region)      OCI_REGION="$2";      shift 2 ;;
    --compartment) COMPARTMENT_ID="$2";  shift 2 ;;
    --rampup)      RAMPUP="$2";          shift 2 ;;
    --duration)    DURATION="$2";        shift 2 ;;
    --keep-vms)    KEEP_VMS=true;        shift   ;;
    --dry-run)     DRY_RUN=true;         shift   ;;
    *) err "Unknown option: $1" ;;
  esac
done

# ── Validate inputs ───────────────────────────────────────────────────────────
[[ ! -f "$HAR_FILE" ]] && err "HAR file not found: $HAR_FILE"
[[ ! "$CONCURRENT_USERS" =~ ^[0-9]+$ ]] && err "concurrent_users must be a number"
[[ -z "$COMPARTMENT_ID" ]] && err "Compartment OCID required. Set OCI_COMPARTMENT_ID or use --compartment"

RAMPUP="${RAMPUP:-$(( CONCURRENT_USERS / 10 ))}"
[[ "$RAMPUP" -lt 30 ]] && RAMPUP=30

HAR_BASENAME=$(basename "$HAR_FILE" .har)
WORK_DIR="${SCRIPT_DIR}/run_${HAR_BASENAME}_${TIMESTAMP}"
mkdir -p "$WORK_DIR"

JMX_FILE="${WORK_DIR}/${HAR_BASENAME}.jmx"
SIZING_FILE="${WORK_DIR}/sizing.json"
INVENTORY_FILE="${WORK_DIR}/inventory.json"
RESULTS_DIR="${WORK_DIR}/results"
REPORT_DIR="${WORK_DIR}/report"
mkdir -p "$RESULTS_DIR" "$REPORT_DIR"

# ── Banner ────────────────────────────────────────────────────────────────────
echo -e "${BLUE}"
echo "╔══════════════════════════════════════════════════════════╗"
echo "║         OCI Distributed Load Test Orchestrator           ║"
echo "╚══════════════════════════════════════════════════════════╝"
echo -e "${NC}"
info "HAR file        : $HAR_FILE"
info "Concurrent users: $CONCURRENT_USERS"
info "Ramp-up         : ${RAMPUP}s"
info "Duration        : ${DURATION}s"
info "OCI Region      : $OCI_REGION"
info "Compartment     : $COMPARTMENT_ID"
info "Work directory  : $WORK_DIR"
info "Dry run         : $DRY_RUN"

# ── Step 1: Convert HAR → JMX ─────────────────────────────────────────────────
step 1 "Converting HAR to JMX"
python3 "${SCRIPT_DIR}/har_to_jmx.py" "$HAR_FILE" "$JMX_FILE" \
  --users "$CONCURRENT_USERS" --rampup "$RAMPUP" --duration "$DURATION"
log "JMX generated: $JMX_FILE"

# ── Step 2: Calculate VM sizing ───────────────────────────────────────────────
step 2 "Calculating VM sizing"
python3 "${SCRIPT_DIR}/size_calculator.py" \
  --users "$CONCURRENT_USERS" \
  --output "$SIZING_FILE"
log "Sizing plan: $SIZING_FILE"
cat "$SIZING_FILE" | python3 -m json.tool | tee -a "$LOG_FILE"

if [[ "$DRY_RUN" == "true" ]]; then
  log "Dry run complete. Exiting."
  exit 0
fi

# ── Step 3: Deploy OCI infrastructure ────────────────────────────────────────
step 3 "Deploying OCI infrastructure"
python3 "${SCRIPT_DIR}/oci_deploy.py" \
  --sizing "$SIZING_FILE" \
  --compartment "$COMPARTMENT_ID" \
  --region "$OCI_REGION" \
  --work-dir "$WORK_DIR" \
  --output "$INVENTORY_FILE"
log "Infrastructure deployed. Inventory: $INVENTORY_FILE"

# ── Step 4: Install JMeter on all VMs ────────────────────────────────────────
step 4 "Installing JMeter on worker VMs"
python3 "${SCRIPT_DIR}/setup_workers.py" \
  --inventory "$INVENTORY_FILE" \
  --jmx "$JMX_FILE" \
  --work-dir "$WORK_DIR"
log "JMeter installed and JMX distributed"

# ── Step 5: Run distributed load test ────────────────────────────────────────
step 5 "Running distributed load test"
python3 "${SCRIPT_DIR}/run_distributed.py" \
  --inventory "$INVENTORY_FILE" \
  --jmx "$JMX_FILE" \
  --users "$CONCURRENT_USERS" \
  --rampup "$RAMPUP" \
  --duration "$DURATION" \
  --results-dir "$RESULTS_DIR"
log "Test completed. Results in: $RESULTS_DIR"

# ── Step 6: Generate HTML report ─────────────────────────────────────────────
step 6 "Generating HTML report"
python3 "${SCRIPT_DIR}/report_generator.py" \
  --results-dir "$RESULTS_DIR" \
  --sizing "$SIZING_FILE" \
  --inventory "$INVENTORY_FILE" \
  --users "$CONCURRENT_USERS" \
  --har "$HAR_FILE" \
  --output-dir "$REPORT_DIR"
log "Report generated: ${REPORT_DIR}/index.html"

# ── Step 7: Cleanup ───────────────────────────────────────────────────────────
if [[ "$KEEP_VMS" == "false" ]]; then
  step 7 "Destroying OCI infrastructure"
  python3 "${SCRIPT_DIR}/oci_deploy.py" \
    --destroy \
    --inventory "$INVENTORY_FILE" \
    --region "$OCI_REGION"
  log "Infrastructure destroyed"
else
  warn "VMs kept alive (--keep-vms). Remember to destroy them manually."
  warn "Run: python3 oci_deploy.py --destroy --inventory $INVENTORY_FILE --region $OCI_REGION"
fi

# ── Final summary ─────────────────────────────────────────────────────────────
echo -e "\n${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}  Load test complete!${NC}"
echo -e "${GREEN}  Report : ${REPORT_DIR}/index.html${NC}"
echo -e "${GREEN}  Log    : ${LOG_FILE}${NC}"
echo -e "${GREEN}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}\n"
