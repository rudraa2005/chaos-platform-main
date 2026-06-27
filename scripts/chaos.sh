#!/bin/bash
# ============================================================================
# Standalone Chaos Scripts — kubectl-based (no chaos-injector service needed)
# Usage: bash scripts/chaos.sh <experiment>
#
# Experiments:
#   pod-kill       Kill a random backend pod
#   cpu-stress     CPU stress on a backend pod (30s)
#   latency-on     Enable artificial latency on the backend
#   latency-off    Disable artificial latency
#   errors-on      Enable error simulation (50% 500s)
#   errors-off     Disable error simulation
#   stop-all       Disable all chaos experiments
#   status         Show current chaos configuration
# ============================================================================

set -euo pipefail

NAMESPACE="chaos-demo"
BACKEND_APP="backend"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

log()  { echo -e "${CYAN}[CHAOS]${NC} $1"; }
ok()   { echo -e "${GREEN}[OK]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
err()  { echo -e "${RED}[ERROR]${NC} $1"; }

# ---- Get backend service URL via port-forward ----
get_backend_url() {
    # If chaos-injector service is running, use its port-forward
    # Otherwise, talk to backend directly
    local pod=$(kubectl get pods -n "$NAMESPACE" -l app=backend -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
    if [ -z "$pod" ]; then
        err "No backend pods found in namespace $NAMESPACE"
        exit 1
    fi
    # Start port-forward in background
    kubectl port-forward -n "$NAMESPACE" "pod/$pod" 15001:5001 &>/dev/null &
    PF_PID=$!
    sleep 2
    echo "http://localhost:15001"
}

cleanup_pf() {
    if [ -n "${PF_PID:-}" ]; then
        kill $PF_PID 2>/dev/null || true
    fi
}
trap cleanup_pf EXIT

# ============================================================================
# Experiment 1: Pod Kill
# ============================================================================
experiment_pod_kill() {
    log "Experiment: POD KILL"
    log "Selecting a random backend pod to terminate..."

    local pods=$(kubectl get pods -n "$NAMESPACE" -l "app=$BACKEND_APP" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}')

    if [ -z "$pods" ]; then
        err "No running backend pods found"
        exit 1
    fi

    # Pick a random pod
    local pod_array=($pods)
    local target=${pod_array[$RANDOM % ${#pod_array[@]}]}

    warn "Target: $target"
    log "Deleting pod with 10s grace period..."
    kubectl delete pod "$target" -n "$NAMESPACE" --grace-period=10

    ok "Pod $target deleted!"
    log "Expected impact:"
    echo "  • Temporary request failures (~10-30s)"
    echo "  • Deployment controller will recreate the pod"
    echo "  • Watch recovery: kubectl get pods -n $NAMESPACE -w"
}

# ============================================================================
# Experiment 2: CPU Stress
# ============================================================================
experiment_cpu_stress() {
    local DURATION=${1:-30}
    local WORKERS=${2:-2}

    log "Experiment: CPU STRESS (${DURATION}s, ${WORKERS} workers)"

    local pods=$(kubectl get pods -n "$NAMESPACE" -l "app=$BACKEND_APP" --field-selector=status.phase=Running -o jsonpath='{.items[*].metadata.name}')

    if [ -z "$pods" ]; then
        err "No running backend pods found"
        exit 1
    fi

    local pod_array=($pods)
    local target=${pod_array[$RANDOM % ${#pod_array[@]}]}

    warn "Target: $target"
    log "Injecting CPU stress for ${DURATION}s..."

    # Use Python-based CPU burn (guaranteed to exist in our Python containers)
    kubectl exec "$target" -n "$NAMESPACE" -- /bin/sh -c \
        "nohup python -c \"
import multiprocessing, time
def burn():
    end = time.time() + $DURATION
    while time.time() < end:
        _ = sum(i*i for i in range(10000))
procs = [multiprocessing.Process(target=burn) for _ in range($WORKERS)]
[p.start() for p in procs]
[p.join() for p in procs]
\" > /dev/null 2>&1 &"

    ok "CPU stress injected on $target!"
    log "Expected impact:"
    echo "  • CPU usage spikes for ${DURATION}s"
    echo "  • Increased request latency"
    echo "  • May trigger CPU throttling at resource limits"
    echo "  • Watch: kubectl top pod -n $NAMESPACE"
}

# ============================================================================
# Experiment 3: Network Latency
# ============================================================================
experiment_latency() {
    local ENABLE=${1:-true}
    local URL=$(get_backend_url)

    if [ "$ENABLE" = "true" ]; then
        log "Experiment: NETWORK LATENCY — Enabling 2-5s delay"
        curl -s -X POST "$URL/chaos/config" \
            -H "Content-Type: application/json" \
            -d '{"simulate_latency": true, "latency_ms_min": 2000, "latency_ms_max": 5000}' | python -m json.tool
        ok "Latency injection enabled!"
        log "Expected impact:"
        echo "  • All backend requests delayed by 2-5s"
        echo "  • Frontend will appear slow"
        echo "  • p95 latency metric will spike"
    else
        log "Disabling latency injection..."
        curl -s -X POST "$URL/chaos/config" \
            -H "Content-Type: application/json" \
            -d '{"simulate_latency": false}' | python -m json.tool
        ok "Latency injection disabled."
    fi
}

# ============================================================================
# Experiment 4: Error Injection
# ============================================================================
experiment_errors() {
    local ENABLE=${1:-true}
    local URL=$(get_backend_url)

    if [ "$ENABLE" = "true" ]; then
        log "Experiment: ERROR INJECTION — Enabling 50% failure rate"
        curl -s -X POST "$URL/chaos/config" \
            -H "Content-Type: application/json" \
            -d '{"simulate_errors": true, "error_rate": 0.5}' | python -m json.tool
        ok "Error injection enabled!"
        log "Expected impact:"
        echo "  • ~50% of requests return HTTP 500"
        echo "  • error_count metric spikes"
        echo "  • Frontend shows intermittent failures"
    else
        log "Disabling error injection..."
        curl -s -X POST "$URL/chaos/config" \
            -H "Content-Type: application/json" \
            -d '{"simulate_errors": false}' | python -m json.tool
        ok "Error injection disabled."
    fi
}

# ============================================================================
# Stop All
# ============================================================================
stop_all() {
    log "Stopping all chaos experiments..."
    local URL=$(get_backend_url)
    curl -s -X POST "$URL/chaos/config" \
        -H "Content-Type: application/json" \
        -d '{"simulate_latency": false, "simulate_errors": false}' | python -m json.tool
    ok "All chaos experiments stopped."
}

# ============================================================================
# Status
# ============================================================================
show_status() {
    log "Current chaos configuration:"
    local URL=$(get_backend_url)
    curl -s "$URL/chaos/config" | python -m json.tool
    echo ""
    log "Pod status:"
    kubectl get pods -n "$NAMESPACE" -o wide
}

# ============================================================================
# Main
# ============================================================================
case "${1:-help}" in
    pod-kill)     experiment_pod_kill ;;
    cpu-stress)   experiment_cpu_stress "${2:-30}" "${3:-2}" ;;
    latency-on)   experiment_latency true ;;
    latency-off)  experiment_latency false ;;
    errors-on)    experiment_errors true ;;
    errors-off)   experiment_errors false ;;
    stop-all)     stop_all ;;
    status)       show_status ;;
    *)
        echo "Usage: bash scripts/chaos.sh <experiment>"
        echo ""
        echo "Experiments:"
        echo "  pod-kill              Kill a random backend pod"
        echo "  cpu-stress [dur] [n]  CPU stress (default: 30s, 2 workers)"
        echo "  latency-on            Enable 2-5s artificial latency"
        echo "  latency-off           Disable latency"
        echo "  errors-on             Enable 50% error rate"
        echo "  errors-off            Disable errors"
        echo "  stop-all              Disable all chaos"
        echo "  status                Show current chaos config + pod status"
        ;;
esac
