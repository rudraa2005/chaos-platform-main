# PromQL Reference — Useful Queries for Chaos Engineering

## Access Prometheus
```bash
# Via Minikube
minikube service prometheus-svc -n chaos-demo
# Or port-forward
kubectl port-forward svc/prometheus-svc 9090:9090 -n chaos-demo
# Then open http://localhost:9090
```

---

## 1. Request Rate (requests per second)
```promql
# Total request rate across all backend endpoints
sum(rate(http_requests_total{app="backend"}[1m]))

# Per-endpoint breakdown
sum(rate(http_requests_total{app="backend"}[1m])) by (endpoint)

# Per-status-code (spot the 500s!)
sum(rate(http_requests_total{app="backend"}[1m])) by (status)
```

## 2. Error Rate
```promql
# Absolute 5xx errors per second
sum(rate(http_errors_total{app="backend"}[1m]))

# Error ratio (errors / total requests) — as percentage
sum(rate(http_errors_total{app="backend"}[1m]))
/
sum(rate(http_requests_total{app="backend"}[1m]))
* 100

# 500 status codes specifically
sum(rate(http_requests_total{app="backend", status="500"}[1m]))
```

## 3. Request Latency
```promql
# P50 (median) latency
histogram_quantile(0.50,
  sum(rate(request_latency_seconds_bucket{app="backend"}[1m])) by (le)
)

# P95 latency (most important for anomaly detection)
histogram_quantile(0.95,
  sum(rate(request_latency_seconds_bucket{app="backend"}[1m])) by (le)
)

# P99 latency
histogram_quantile(0.99,
  sum(rate(request_latency_seconds_bucket{app="backend"}[1m])) by (le)
)

# Per-endpoint P95
histogram_quantile(0.95,
  sum(rate(request_latency_seconds_bucket{app="backend"}[1m])) by (le, endpoint)
)

# Average latency
sum(rate(request_latency_seconds_sum{app="backend"}[1m]))
/
sum(rate(request_latency_seconds_count{app="backend"}[1m]))
```

## 4. Pod Liveness
```promql
# Which pods are up right now
up{namespace="chaos-demo"}

# Count of running backend pods
count(up{app="backend"} == 1)

# Pods that went down (useful for detecting pod-kill experiments)
up{app="backend"} == 0
```

## 5. Chaos Experiment Metrics
```promql
# Total chaos experiments run
sum(chaos_experiments_total)

# By experiment type
sum(chaos_experiments_total) by (experiment_type)

# Failed experiments
sum(chaos_experiments_total{status="error"}) by (experiment_type)
```

## 6. Healing Metrics (once healer is deployed)
```promql
# Total healing actions
sum(healing_actions_total)

# By action type
sum(healing_actions_total) by (action)

# Healing rate over time
sum(rate(healing_actions_total[5m])) by (service)
```

## 7. Composite Queries (for anomaly detection input)
```promql
# "Anomaly score inputs" — query all 4 metrics the ML model uses:

# 1. Error rate for backend
sum(rate(http_errors_total{app="backend"}[1m]))

# 2. P95 latency for backend
histogram_quantile(0.95, sum(rate(request_latency_seconds_bucket{app="backend"}[1m])) by (le))

# 3. Request throughput
sum(rate(http_requests_total{app="backend"}[1m]))

# 4. Pod up count
count(up{app="backend"} == 1)
```

---

## Alert-worthy Thresholds (reference)
| Metric | Normal | Warning | Critical |
|--------|--------|---------|----------|
| Error rate | < 1% | 1-5% | > 5% |
| P95 latency | < 500ms | 500ms-2s | > 2s |
| Pod count (backend) | 2 | 1 | 0 |
| Request rate drop | ±20% | > 50% drop | > 80% drop |
