# Autonomous Chaos Engineering & Self-Healing Platform on Kubernetes

## 1. Architecture Diagram
python scripts/test_runner_mock.py RUN USING THIS

```
┌──────────────────────────────────────────────────────────────────────────────────┐
│                              MINIKUBE CLUSTER                                    │
│                                                                                  │
│  ┌─────────────────────── Target Application (namespace: app) ───────────────┐   │
│  │                                                                           │   │
│  │   ┌──────────┐      ┌──────────┐      ┌──────────┐      ┌──────────┐     │   │
│  │   │ frontend │─────▶│ order-   │─────▶│ inventory│─────▶│ postgres │     │   │
│  │   │ (Flask)  │      │ service  │      │ -service │      │   (DB)   │     │   │
│  │   │ :5000    │      │ (Flask)  │      │ (Flask)  │      │  :5432   │     │   │
│  │   └──────────┘      │ :5001    │      │ :5002    │      └──────────┘     │   │
│  │                      └──────────┘      └──────────┘                       │   │
│  └───────────────────────────────────────────────────────────────────────────┘   │
│                                       │                                          │
│                              metrics scrape (/metrics)                           │
│                                       ▼                                          │
│  ┌───────────────── Observability (namespace: monitoring) ───────────────────┐   │
│  │                                                                           │   │
│  │   ┌──────────────┐         ┌──────────────────┐                           │   │
│  │   │  Prometheus  │────────▶│ anomaly-detector │                           │   │
│  │   │   :9090      │ query   │   (Python + ML)  │                           │   │
│  │   └──────────────┘         │   :8080          │                           │   │
│  │                            └────────┬─────────┘                           │   │
│  └─────────────────────────────────────┼─────────────────────────────────────┘   │
│                                        │                                         │
│                              anomaly detected → trigger heal                     │
│                                        ▼                                         │
│  ┌───────────────── Control Plane (namespace: chaos) ────────────────────────┐   │
│  │                                                                           │   │
│  │   ┌──────────────┐         ┌──────────────────┐                           │   │
│  │   │chaos-injector│         │  healer-service  │                           │   │
│  │   │  (CronJob /  │         │  (Python + K8s   │                           │   │
│  │   │   on-demand) │         │   client)        │                           │   │
│  │   │  :8081       │         │  :8082           │                           │   │
│  │   └──────────────┘         └──────────────────┘                           │   │
│  │                                                                           │   │
│  └───────────────────────────────────────────────────────────────────────────┘   │
│                                                                                  │
│  ┌───────────── Dashboard (namespace: monitoring) ───────────────────────────┐   │
│  │   ┌──────────────┐                                                        │   │
│  │   │  Grafana      │  (optional, for visual monitoring)                    │   │
│  │   │  :3000        │                                                       │   │
│  │   └──────────────┘                                                        │   │
│  └───────────────────────────────────────────────────────────────────────────┘   │
│                                                                                  │
└──────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Components and Responsibilities

| # | Component              | Language/Stack    | Namespace    | Responsibility                                                                 |
|---|------------------------|-------------------|--------------|--------------------------------------------------------------------------------|
| 1 | **frontend**           | Python (Flask)    | `app`        | Simple web UI. Accepts user orders, calls `order-service`.                     |
| 2 | **order-service**      | Python (Flask)    | `app`        | Receives orders, validates, calls `inventory-service`, writes to Postgres.     |
| 3 | **inventory-service**  | Python (Flask)    | `app`        | Manages stock levels. Responds to inventory checks. Exposes `/metrics`.        |
| 4 | **postgres**           | PostgreSQL 15     | `app`        | Persistent store for orders and inventory data.                                |
| 5 | **Prometheus**         | Prometheus 2.x    | `monitoring` | Scrapes `/metrics` from all services every 15s. Stores time-series data.       |
| 6 | **anomaly-detector**   | Python (scikit-learn) | `monitoring` | Queries Prometheus, runs Isolation Forest on metrics, flags anomalies.      |
| 7 | **chaos-injector**     | Python (K8s client)   | `chaos`      | Injects failures: pod kills, CPU stress, network latency via API calls.    |
| 8 | **healer-service**     | Python (K8s client)   | `chaos`      | Receives anomaly alerts, executes healing actions via Kubernetes API.       |
| 9 | **Grafana** (optional) | Grafana            | `monitoring` | Dashboard to visualize metrics, anomalies, and healing events.              |

> **Total custom services: 6** (frontend, order-service, inventory-service, anomaly-detector, chaos-injector, healer-service)
> **Infrastructure: 2** (Prometheus, PostgreSQL) + 1 optional (Grafana)

---

## 3. Data Flow (Step-by-Step)

### Phase A — Normal Operation & Metric Collection

```
Step 1: User → frontend
        User hits the frontend UI to place an order.

Step 2: frontend → order-service (HTTP POST /orders)
        Frontend passes the order payload.

Step 3: order-service → inventory-service (HTTP GET /inventory/{item_id})
        Order-service checks stock availability.

Step 4: inventory-service → postgres (SQL SELECT)
        Inventory-service reads current stock from DB.

Step 5: Response flows back: postgres → inventory → order → frontend
        User sees "Order placed" or "Out of stock".

Step 6: Prometheus → all services (HTTP GET /metrics, every 15s)
        Scrapes: request_count, request_latency_seconds, error_count,
        http_requests_total, up (liveness).
```

### Phase B — Chaos Injection

```
Step 7: chaos-injector runs (triggered via CronJob every 5 min OR manual API call)
        Picks a random chaos action from:
          a) Pod kill     → kubectl delete pod <random-pod> in namespace "app"
          b) CPU stress   → exec into pod, run "stress --cpu 2 --timeout 30s"
          c) Latency      → inject sleep into a service's /health or /metrics endpoint

Step 8: Chaos event metadata logged to stdout (picked up by Prometheus via a
        push-gateway or a custom /metrics endpoint on chaos-injector).
```

### Phase C — Anomaly Detection

```
Step 9:  anomaly-detector queries Prometheus every 30s via PromQL:
           - rate(http_requests_total{status="500"}[1m])   → error rate
           - histogram_quantile(0.95, rate(request_latency_seconds_bucket[1m])) → p95 latency
           - up{namespace="app"}                           → pod liveness
           - rate(http_requests_total[1m])                  → request throughput

Step 10: anomaly-detector feeds the metric vectors into a pre-trained
         Isolation Forest model (scikit-learn):
           - Training: on first 10 minutes of "normal" baseline data (collected at startup)
           - Inference: every 30s, score current window
           - If anomaly_score < threshold (-0.3) → flag as ANOMALY

Step 11: On anomaly detection:
           - anomaly-detector identifies WHICH service is affected based on
             the metric labels (job="order-service", etc.)
           - POSTs alert to healer-service:
             POST /heal { "service": "order-service", "type": "high_error_rate", "score": -0.45 }
```

### Phase D — Self-Healing

```
Step 12: healer-service receives the alert and maps anomaly type → healing action:

         ┌─────────────────────┬────────────────────────────────────────────┐
         │ Anomaly Type        │ Healing Action                             │
         ├─────────────────────┼────────────────────────────────────────────┤
         │ pod_down            │ Restart pod (delete pod, let Deployment    │
         │                     │ controller recreate it)                    │
         │ high_error_rate     │ Rolling restart of the Deployment          │
         │                     │ (patch annotation to trigger rollout)      │
         │ high_latency        │ Scale up replicas (HPA-like: patch        │
         │                     │ Deployment replicas from 2 → 4)           │
         │ resource_exhaustion │ Delete offending pod + scale up            │
         └─────────────────────┴────────────────────────────────────────────┘

Step 13: healer-service executes via kubernetes Python client:
           from kubernetes import client, config
           config.load_incluster_config()
           v1 = client.AppsV1Api()
           # Example: rolling restart
           v1.patch_namespaced_deployment(
               name="order-service",
               namespace="app",
               body={"spec":{"template":{"metadata":{"annotations":{
                   "kubectl.kubernetes.io/restartedAt": datetime.now().isoformat()
               }}}}}
           )

Step 14: healer-service logs healing action to its own /metrics endpoint:
           healing_actions_total{service="order-service", action="rolling_restart"} 1
         This is scraped by Prometheus → visible in Grafana.
```

### Phase E — Recovery Verification

```
Step 15: anomaly-detector continues monitoring.
         Within 60–90s, metrics normalize → anomaly score returns above threshold.
         System is self-healed.

Step 16: If anomaly persists after 2 healing attempts for the same service
         within 5 minutes → healer-service stops retrying (circuit breaker)
         and logs a CRITICAL alert. Manual intervention needed.
```

---

## 4. Technologies Chosen and Why

| Technology                | Purpose                 | Why This Choice                                                                                              |
|---------------------------|-------------------------|--------------------------------------------------------------------------------------------------------------|
| **Minikube**              | Local K8s cluster       | Single-node, runs on any laptop, built-in addons (metrics-server, ingress). No cloud costs.                  |
| **Python (Flask)**        | All microservices       | Fastest to prototype. Everyone knows it. `prometheus_client` library makes metric exposition trivial.         |
| **PostgreSQL**            | Database                | Production-grade RDBMS. Runs easily as a single pod with a PVC. Realistic workload.                          |
| **Prometheus**            | Metrics collection      | Industry standard for K8s monitoring. Helm chart deploys in 1 command. Native PromQL for anomaly-detector.   |
| **scikit-learn (Isolation Forest)** | Anomaly detection | No GPU needed. Trains in seconds on small data. Isolation Forest is purpose-built for anomaly detection. Unsupervised — no labeled data required. |
| **kubernetes Python client** | Chaos + Healing      | Official K8s client. Full API access for pod deletion, scaling, patching deployments. In-cluster auth built-in. |
| **Grafana** (optional)    | Dashboarding            | Free, pairs perfectly with Prometheus. Pre-built K8s dashboards. Good for demos.                              |
| **Docker**                | Container images        | Standard. Minikube has built-in Docker daemon (`eval $(minikube docker-env)`).                                |

### Why NOT These Alternatives

| Avoided                    | Reason                                                                                       |
|----------------------------|----------------------------------------------------------------------------------------------|
| Litmus Chaos / Chaos Mesh  | Too heavy for a hackathon. Custom chaos-injector is ~100 lines of Python and teaches more.   |
| TensorFlow / PyTorch       | Overkill for tabular time-series anomaly detection. scikit-learn Isolation Forest is ideal.   |
| Istio / Linkerd            | Service mesh adds massive complexity. Not needed when you control the app code directly.     |
| Kafka / RabbitMQ           | Async messaging adds infra overhead. Simple HTTP between 3 services is sufficient.           |
| Argo / Tekton              | CI/CD pipelines are out of scope. `kubectl apply` is enough for a hackathon.                 |
| ELK Stack                  | Log aggregation is nice-to-have but heavy. Prometheus metrics alone prove the concept.       |

---

## 5. ML Model Details (Isolation Forest)

```python
# anomaly_detector/model.py — Core logic (~50 lines)

from sklearn.ensemble import IsolationForest
import numpy as np

class AnomalyDetector:
    def __init__(self, contamination=0.1):
        self.model = IsolationForest(
            n_estimators=100,
            contamination=contamination,  # expect ~10% anomalies
            random_state=42
        )
        self.is_trained = False
        self.baseline_data = []

    def collect_baseline(self, metric_vector):
        """Collect normal-state metrics for training. Call during first 10 min."""
        self.baseline_data.append(metric_vector)

    def train(self):
        """Train on collected baseline data."""
        X = np.array(self.baseline_data)
        self.model.fit(X)
        self.is_trained = True

    def predict(self, metric_vector):
        """
        Returns: (is_anomaly: bool, score: float)
        Score < 0 means more anomalous. Typical threshold: -0.3
        """
        X = np.array([metric_vector])
        score = self.model.decision_function(X)[0]
        prediction = self.model.predict(X)[0]  # -1 = anomaly, 1 = normal
        return prediction == -1, float(score)

# metric_vector format (per service, per 30s window):
# [error_rate, p95_latency, request_rate, pod_up_count]
# Example normal:  [0.01, 0.15, 50.0, 2.0]
# Example anomaly: [0.35, 2.80, 12.0, 1.0]
```

---

## 6. Kubernetes Resource Summary

```yaml
# What you'll deploy (all manifests in k8s/ directory):

Namespace: app
  - Deployment: frontend          (1 replica, port 5000)
  - Deployment: order-service     (2 replicas, port 5001)
  - Deployment: inventory-service (2 replicas, port 5002)
  - StatefulSet: postgres         (1 replica, port 5432, 1Gi PVC)
  - Service: frontend-svc         (ClusterIP)
  - Service: order-svc            (ClusterIP)
  - Service: inventory-svc        (ClusterIP)
  - Service: postgres-svc         (ClusterIP)

Namespace: monitoring
  - Deployment: prometheus        (1 replica, via Helm or manual)
  - Deployment: anomaly-detector  (1 replica, port 8080)
  - ConfigMap: prometheus-config  (scrape targets)
  - Deployment: grafana           (1 replica, port 3000, optional)

Namespace: chaos
  - Deployment: chaos-injector    (1 replica, port 8081)
  - Deployment: healer-service    (1 replica, port 8082)
  - ServiceAccount: chaos-sa      (with RBAC to delete pods, scale deployments)
  - ClusterRole: chaos-role       (verbs: get, list, delete, patch on pods/deployments)
  - ClusterRoleBinding: chaos-binding
```

---

## 7. RBAC Configuration (Critical for Chaos & Healing)

```yaml
# k8s/rbac.yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: chaos-healer-role
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "delete"]
  - apiGroups: ["apps"]
    resources: ["deployments", "deployments/scale"]
    verbs: ["get", "list", "patch", "update"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: chaos-healer-binding
subjects:
  - kind: ServiceAccount
    name: chaos-sa
    namespace: chaos
roleRef:
  kind: ClusterRole
  name: chaos-healer-role
  apiGroup: rbac.authorization.k8s.io
```

---

## 8. Directory Structure

```
Microserver/
├── ARCHITECTURE.md              ← this file
├── docker-compose.yml           ← for local dev without K8s (optional)
├── services/
│   ├── frontend/
│   │   ├── app.py
│   │   ├── requirements.txt
│   │   ├── Dockerfile
│   │   └── templates/
│   ├── order-service/
│   │   ├── app.py
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   ├── inventory-service/
│   │   ├── app.py
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   └── postgres/
│       └── init.sql
├── platform/
│   ├── anomaly-detector/
│   │   ├── detector.py
│   │   ├── model.py
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   ├── chaos-injector/
│   │   ├── injector.py
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   └── healer-service/
│       ├── healer.py
│       ├── requirements.txt
│       └── Dockerfile
├── k8s/
│   ├── namespaces.yaml
│   ├── app/
│   │   ├── frontend.yaml
│   │   ├── order-service.yaml
│   │   ├── inventory-service.yaml
│   │   └── postgres.yaml
│   ├── monitoring/
│   │   ├── prometheus-config.yaml
│   │   ├── prometheus.yaml
│   │   ├── anomaly-detector.yaml
│   │   └── grafana.yaml
│   └── chaos/
│       ├── rbac.yaml
│       ├── chaos-injector.yaml
│       └── healer-service.yaml
└── scripts/
    ├── deploy.sh                ← one-command full deploy
    ├── teardown.sh
    └── demo.sh                  ← trigger chaos + watch healing
```

---

## 9. Quick Start (Hackathon Day)

```bash
# 1. Start minikube
minikube start --cpus=4 --memory=8192 --driver=docker

# 2. Point Docker to minikube's daemon (so images build inside the cluster)
eval $(minikube docker-env)

# 3. Build all images
docker build -t frontend:latest services/frontend/
docker build -t order-service:latest services/order-service/
docker build -t inventory-service:latest services/inventory-service/
docker build -t anomaly-detector:latest platform/anomaly-detector/
docker build -t chaos-injector:latest platform/chaos-injector/
docker build -t healer-service:latest platform/healer-service/

# 4. Deploy everything
kubectl apply -f k8s/namespaces.yaml
kubectl apply -f k8s/app/
kubectl apply -f k8s/monitoring/
kubectl apply -f k8s/chaos/

# 5. Wait for pods
kubectl get pods --all-namespaces -w

# 6. Access frontend
minikube service frontend-svc -n app

# 7. Trigger chaos manually (optional — it also runs on CronJob)
curl http://$(minikube service chaos-injector-svc -n chaos --url)/inject

# 8. Watch anomaly detection + healing in logs
kubectl logs -f deployment/anomaly-detector -n monitoring
kubectl logs -f deployment/healer-service -n chaos
```

---

## 10. Demo Script (What to Show in a Presentation)

```
1. Show the running app — place a few orders through the frontend UI
2. Show Prometheus dashboards — healthy metrics, low latency, no errors
3. Trigger chaos — hit the chaos-injector API or wait for CronJob
4. Show metrics spiking — error rate goes up, latency increases, pods go down
5. Show anomaly-detector logs — "ANOMALY DETECTED: order-service, score: -0.47"
6. Show healer-service logs — "HEALING: rolling restart order-service"
7. Show metrics recovering — within 60-90s, everything normalizes
8. Show healing metrics in Grafana — healing_actions_total counter incremented
```
