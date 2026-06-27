# Kubernetes Self-Healing Automation — Setup & Usage Guide

## Overview

`k8s_healer.py` is a standalone Python module for performing self-healing actions via the Kubernetes API. It works both:
- **In-cluster**: as a pod with a ServiceAccount (production)
- **Locally**: using your `~/.kube/config` (development)

---

## Setup

### 1. Install Dependencies

```bash
pip install kubernetes
```

### 2. RBAC Configuration (for in-cluster use)

The healer needs permissions to manage pods and deployments. This RBAC is already included in `k8s/chaos-injector.yaml`, but here's the standalone version:

```yaml
# rbac.yaml — Apply with: kubectl apply -f rbac.yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: chaos-sa
  namespace: chaos-demo
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: chaos-injector-role
rules:
  # Pod operations
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "delete", "watch"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create"]
  # Deployment operations
  - apiGroups: ["apps"]
    resources: ["deployments", "deployments/scale", "replicasets"]
    verbs: ["get", "list", "patch", "update"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: chaos-injector-binding
subjects:
  - kind: ServiceAccount
    name: chaos-sa
    namespace: chaos-demo
roleRef:
  kind: ClusterRole
  name: chaos-injector-role
  apiGroup: rbac.authorization.k8s.io
```

### 3. Local Setup (Minikube / kind)

```bash
# Ensure kubectl is configured
kubectl cluster-info

# The module auto-detects local kubeconfig — no extra setup needed
python k8s_healer.py status -n chaos-demo
```

---

## CLI Usage

```bash
# Rolling restart (zero-downtime restart of all pods)
python k8s_healer.py rolling-restart backend -n chaos-demo

# Scale deployment up or down
python k8s_healer.py scale backend 4 -n chaos-demo   # scale to 4
python k8s_healer.py scale backend 2 -n chaos-demo   # scale back to 2

# Restart a random pod from a deployment
python k8s_healer.py restart-pod backend -n chaos-demo

# Restart a specific pod
python k8s_healer.py restart-pod backend backend-abc123 -n chaos-demo

# Rollback to previous version
python k8s_healer.py rollback backend -n chaos-demo

# View deployment status
python k8s_healer.py status -n chaos-demo             # all deployments
python k8s_healer.py status backend -n chaos-demo      # specific deployment

# List pods
python k8s_healer.py pods -n chaos-demo                # all pods
python k8s_healer.py pods backend -n chaos-demo         # specific app

# Wait for rollout to complete
python k8s_healer.py wait backend -n chaos-demo
python k8s_healer.py wait backend 180 -n chaos-demo    # custom timeout (180s)
```

---

## Library Usage (Import in Python)

```python
from k8s_healer import K8sHealer

healer = K8sHealer(namespace="chaos-demo")

# 1. Rolling restart
result = healer.rolling_restart("backend")
print(result)
# {"action": "rolling_restart", "target": "backend", "status": "success", ...}

# 2. Scale up
result = healer.scale("backend", replicas=4)

# 3. Scale down (after recovery)
result = healer.scale("backend", replicas=2)

# 4. Restart a random pod
result = healer.restart_pod("backend")

# 5. Restart a specific pod
result = healer.restart_pod("backend", pod_name="backend-abc123")

# 6. Rollback
result = healer.rollback("backend")

# 7. Check status
status = healer.get_status("backend")
print(status["replicas"])
# {"desired": 2, "ready": 2, "available": 2, "unavailable": 0}

# 8. List pods
pods = healer.list_pods("backend")
for pod in pods:
    print(f"{pod['name']} — {pod['phase']} — restarts: {pod['restarts']}")

# 9. Wait for rollout
healer.rolling_restart("backend")
result = healer.wait_for_rollout("backend", timeout=120)

# 10. Action history
print(healer.history)  # last 100 actions
```

---

## Action Reference

| Action | K8s API Call | Effect | Use When |
|--------|-------------|--------|----------|
| `rolling_restart` | `PATCH deployment` (annotation) | Replaces all pods one-by-one | Bad state, memory leak, stale cache |
| `scale` | `PATCH deployment` (replicas) | Changes pod count | High load (up) or recovery (down) |
| `restart_pod` | `DELETE pod` | Kills one pod, auto-recreated | Single pod issue |
| `rollback` | `PATCH deployment` (template) | Reverts to previous ReplicaSet | Bad deployment |
| `wait` | `GET deployment` (poll) | Blocks until rollout completes | After any change |

---

## How It Works Inside the Platform

```
anomaly-detector ──alert──▶ healer-service ──▶ decision_engine.py
                                                      │
                                              (maps anomaly → action)
                                                      │
                                                      ▼
                                               k8s_healer.py
                                                      │
                                              (executes via K8s API)
                                                      │
                                         ┌────────────┼────────────┐
                                         ▼            ▼            ▼
                                   rolling_restart  scale_up  restart_pod
                                         │            │            │
                                         ▼            ▼            ▼
                                   K8s Deployment  K8s Pods   K8s Pods
                                   Controller      Scheduler
```
