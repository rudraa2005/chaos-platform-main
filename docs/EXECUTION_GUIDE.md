# Execution Instructions — Self-Healing Orchestrator

## What It Does

The orchestrator is the **brain** of the platform. It runs a continuous loop that:

```
┌──────────────────────────────────────────────────────────┐
│  Every 30 seconds:                                       │
│                                                          │
│  1. FETCH   → Query Prometheus for 4 metrics             │
│  2. DETECT  → Feed into Isolation Forest ML model        │
│  3. DECIDE  → Match anomaly to healing rule              │
│  4. HEAL    → Execute action via Kubernetes API           │
└──────────────────────────────────────────────────────────┘
```

---

## Quick Start (Full Platform on Minikube)

```bash
# 1. Deploy everything (one command)
bash scripts/deploy.sh

# 2. Watch orchestrator logs (the main show)
kubectl logs -f deploy/orchestrator -n chaos-demo

# 3. Open dashboards
minikube service grafana-svc -n chaos-demo       # Grafana → :30030
minikube service prometheus-svc -n chaos-demo     # Prometheus → :30090
minikube service frontend-svc -n chaos-demo       # App frontend → :30080
```

---

## Demo Walkthrough

### Step 1: Wait for Baseline (~5 min)
The orchestrator collects 20 normal-state metric samples before training the ML model.

```bash
# Watch it happen:
kubectl logs -f deploy/orchestrator -n chaos-demo

# You'll see:
# [BASELINE] Sample 1/20: error_rate=0.0000 | p95_latency=0.0150 | request_rate=2.3400 | pod_count=2.0000
# [BASELINE] Sample 2/20: ...
# ...
# [TRAINING] ✅ Model trained
# [MONITORING] 🟢 Autonomous loop active (every 30s)
```

### Step 2: Inject Chaos
Open a second terminal and trigger experiments:

```bash
# Option A: Kill a pod
kubectl delete pod -l app=backend -n chaos-demo --wait=false

# Option B: Enable error injection
kubectl exec deploy/backend -n chaos-demo -- \
  curl -s -X POST http://localhost:5001/chaos/config \
  -H "Content-Type: application/json" \
  -d '{"error_rate": 0.5}'

# Option C: Enable latency injection
kubectl exec deploy/backend -n chaos-demo -- \
  curl -s -X POST http://localhost:5001/chaos/config \
  -H "Content-Type: application/json" \
  -d '{"latency_ms": 3000}'

# Option D: Use the chaos script
bash scripts/chaos.sh pod-kill
bash scripts/chaos.sh errors-on
bash scripts/chaos.sh latency-on
```

### Step 3: Watch Self-Healing
Back in the orchestrator logs:

```
[STEP 1: FETCH ] error_rate=0.4200 | p95_latency=0.0150 | request_rate=1.2000 | pod_count=2.0000
[STEP 2: DETECT] 🚨 ANOMALY #1 — score=-0.4700 type=high_error_rate
  → error_rate=0.4200 (high, z=8.1, baseline=0.0012±0.0005)
[STEP 3: DECIDE] Action=rolling_restart target=backend confidence=85% rule=high_error_rate_rule
  Reason: Error rate at 42.0% (threshold: 5.0%). Rolling restart to clear bad state.
[STEP 4: HEAL ] ⚡ Executing: rolling_restart on backend
[STEP 4: HEAL ] ✅ Rolling restart triggered at 2026-03-26T...
```

### Step 4: Watch Recovery
After the restart completes:

```
[STEP 2: DETECT] ✅ RECOVERED — score=0.1234 (anomalous for 3 cycles)
```

---

## API Endpoints (NodePort :30091)

```bash
# Check orchestrator status
curl http://$(minikube ip):30091/status | python -m json.tool

# View pipeline event log
curl http://$(minikube ip):30091/pipeline | python -m json.tool

# Reset circuit breaker (if it tripped)
curl -X POST http://$(minikube ip):30091/reset-circuit

# Health check
curl http://$(minikube ip):30091/health

# Prometheus metrics
curl http://$(minikube ip):30091/metrics
```

---

## Fail-Safes

| Protection | Default | Purpose |
|---|---|---|
| **Cooldown** | 120s per service | Prevents rapid-fire restarts |
| **Hourly cap** | 10 actions/hr | Limits total healing activity |
| **Circuit breaker** | 5 consecutive failures → OPEN | Stops healing if K8s API keeps failing |
| **Auto scale-back** | 180s after recovery | Returns replicas to baseline |

### Reset Circuit Breaker
```bash
curl -X POST http://$(minikube ip):30091/reset-circuit
```

---

## Configuration (Environment Variables)

| Variable | Default | Description |
|---|---|---|
| `PROMETHEUS_URL` | `http://prometheus-svc:9090` | Prometheus endpoint |
| `TARGET_APP` | `backend` | Service to monitor |
| `NAMESPACE` | `chaos-demo` | K8s namespace |
| `BASELINE_COUNT` | `20` | Samples before ML training |
| `BASELINE_INTERVAL` | `15` | Seconds between baseline samples |
| `MONITOR_INTERVAL` | `30` | Seconds between monitoring cycles |
| `CONTAMINATION` | `0.1` | Isolation Forest anomaly fraction |
| `ANOMALY_THRESHOLD` | `-0.3` | Score below = anomaly |
| `COOLDOWN_SECONDS` | `120` | Min gap between actions per service |
| `MAX_ACTIONS_PER_HOUR` | `10` | Hourly action limit |

---

## Troubleshooting

```bash
# Check all pod statuses
kubectl get pods -n chaos-demo -o wide

# Check orchestrator logs
kubectl logs deploy/orchestrator -n chaos-demo --tail=50

# Check if Prometheus has targets
curl http://$(minikube ip):30090/api/v1/targets | python -m json.tool

# Restart the orchestrator
kubectl rollout restart deploy/orchestrator -n chaos-demo

# Port-forward for detailed debugging
kubectl port-forward svc/orchestrator-svc 8090:8090 -n chaos-demo
# Then: curl http://localhost:8090/status
```
