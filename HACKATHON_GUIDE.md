# 🧠 What This Project Actually Does — In Plain English

## The One-Liner (Elevator Pitch)
> "We built a system that **breaks itself on purpose**, **detects something went wrong using AI**, 
> and **fixes itself automatically** — all without a human touching anything."

---

## The "Explain It Like I'm 5" Version

Imagine you have a website running on 10 computers (pods).

1. **Something breaks** — a computer crashes, the app gets slow, errors start happening
2. **Our AI notices** — "Hey, the error rate just jumped from 0% to 50%. That's not normal."
3. **It figures out WHY** — "The errors are fast (no latency). This looks like someone injected error chaos."
4. **It decides what to do** — "I should restart the app to clear the bad state."
5. **It does it** — Actually restarts the pods via Kubernetes API
6. **It learns** — "Last time I restarted for this, it worked 85% of the time. I'll be more confident next time."

**The cool part:** Steps 1–6 happen automatically, every 30 seconds, with zero human intervention.

---

## Technical Breakdown (For Judges)

### What is Chaos Engineering?
Netflix invented this. The idea: **deliberately break your system to see if it can handle it.**
Instead of waiting for 3am production crashes, you inject failures on purpose:
- Kill a server
- Add 3-second delay to every request
- Make 50% of requests return errors

### What is Self-Healing?
Instead of a human waking up at 3am to fix things, the system **detects the problem and fixes it automatically**.

### What We Built (The Architecture)

```
┌─────────────────────────────────────────────────────────┐
│                    OUR PLATFORM                          │
│                                                          │
│  ┌──────────┐    ┌──────────┐    ┌──────────┐           │
│  │ Backend  │    │ Frontend │    │ Postgres │  ← The App │
│  └────┬─────┘    └──────────┘    └──────────┘           │
│       │                                                  │
│  ┌────▼─────┐                                           │
│  │Prometheus│ ← Collects metrics (error rate, latency)  │
│  └────┬─────┘                                           │
│       │                                                  │
│  ┌────▼──────────────────────────────────────────┐      │
│  │              ORCHESTRATOR (The Brain)          │      │
│  │                                                │      │
│  │  1. FETCH   → Get latest metrics               │      │
│  │  2. DETECT  → ML model: is this normal? (AI)   │      │
│  │  3. RCA     → WHY is it broken? (root cause)   │      │
│  │  4. DECIDE  → WHAT should I do? (rule engine)   │      │
│  │  5. EXPLAIN → Human-readable summary (NLP)     │      │
│  │  6. HEAL    → Execute fix via Kubernetes API    │      │
│  │  7. LEARN   → Store outcome for next time       │      │
│  └───────────────────────────────────────────────┘      │
│                                                          │
│  ┌──────────────┐                                       │
│  │Chaos Injector│ ← Breaks things on purpose            │
│  └──────────────┘                                       │
│                                                          │
│  ┌──────────────┐                                       │
│  │  Dashboard   │ ← Visual control panel                │
│  └──────────────┘                                       │
└─────────────────────────────────────────────────────────┘
```

### Key Technologies & Why

| Tech | What it Does | Why We Chose It |
|------|-------------|-----------------|
| **Kubernetes (Minikube)** | Runs everything in containers | Industry standard for microservices |
| **Flask (Python)** | All our services are Flask APIs | Simple, hackathon-fast |
| **Prometheus** | Scrapes metrics every 15s | The standard for K8s monitoring |
| **Isolation Forest (scikit-learn)** | ML model that detects anomalies | No labels needed, works on unseen data |
| **Kubernetes Python Client** | Restarts pods, scales deployments | Direct K8s API access |
| **Grafana** | Pretty dashboards for metrics | Visual proof for judges |

### The 5 Standout Features (What Makes This Special)

1. **Root Cause Analysis** — Doesn't just say "anomaly detected," says "error injection is active on the backend because error rate is high but latency is normal"
2. **Learning Memory** — Records every incident + outcome. "Rolling restart worked 85% of the time for high error rate problems"
3. **Natural Language Explanations** — Logs that read like English: "The system detected a HIGH ERROR RATE anomaly. Root cause: chaos injection active (90% confidence). Action: rolling restart."
4. **Confidence Scoring** — Combines rule confidence + historical success rate into a final confidence %
5. **Simulation Mode** — Can run the full pipeline without actually executing K8s actions (safe demo mode)

---

## How to Present to Judges (Script)

### Opening (30 seconds)
> "We built an autonomous self-healing Kubernetes platform. It uses ML to detect when 
> something goes wrong, figures out the root cause, and automatically fixes it — 
> without any human intervention. Let me show you."

### Demo (3–4 minutes)

**Step 1: Show the dashboard** (30s)
> "Here's our control panel. You can see live metrics — error rate is 0%, latency 
> is 15ms, everything is healthy. All 10 pods are running."

**Step 2: Inject chaos** (30s)
> "Now I'm going to deliberately break the system. I'll click 'Inject 50% Errors' — 
> this simulates a real production failure where half of all requests start failing."

**Step 3: Watch the AI work** (60s)
> "Watch the orchestrator logs. Within 30 seconds..."
> - "It DETECTED the anomaly — error rate jumped to 50%"
> - "It analyzed the ROOT CAUSE — error injection active, 90% confidence"
> - "It DECIDED to do a rolling restart — 85% confidence"
> - "It EXECUTED the restart automatically"
> - "And it LEARNED from this incident for next time"

**Step 4: Show recovery** (30s)
> "And now look — error rate is back to 0%. The system healed itself. No human 
> touched anything."

**Step 5: Show the learning** (30s)
> "If I check the incident history, you can see it recorded the whole thing — 
> what happened, what it did, whether it worked. Next time the same thing happens, 
> it'll be even more confident in its decision."

### Closing (15 seconds)
> "This is what autonomous operations looks like. No 3am pager alerts. The system 
> breaks, the AI detects it, and it heals itself."

---

## Step-by-Step: How to Start, Demo, and Stop

### Prerequisites (Already Installed)
- ✅ Docker Desktop (running)
- ✅ Minikube (v1.38.1)
- ✅ kubectl

---

### Starting Everything

**Step 1: Open PowerShell as Administrator**

**Step 2: Refresh PATH** (needed after fresh install)
```powershell
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
```

**Step 3: Start Minikube** (skip if already running)
```powershell
minikube status
# If it says "Running" → skip to Step 4
# If it says "Stopped" or errors:
minikube start --cpus=4 --memory=4096 --driver=docker
```

**Step 4: Point Docker to Minikube**
```powershell
& minikube -p minikube docker-env --shell powershell | Invoke-Expression
```

**Step 5: Check if images exist**
```powershell
docker images | Select-String "backend|frontend|chaos|anomaly|healer|orchestrator|dashboard"
```
If you see all 7 images → skip to Step 7.
If not → do Step 6.

**Step 6: Build images** (only needed first time)
```powershell
docker build -t backend:latest ./services/backend/
docker build -t frontend:latest ./services/frontend/
docker build -t chaos-injector:latest ./platform/chaos-injector/
docker build -t anomaly-detector:latest ./platform/anomaly-detector/
docker build -t healer-service:latest ./platform/healer-service/
docker build -t orchestrator:latest -f ./platform/orchestrator/Dockerfile ./platform/
docker build -t dashboard:latest ./platform/dashboard/
```

**Step 7: Deploy to Kubernetes**
```powershell
kubectl apply -f ./k8s/namespace.yaml
kubectl apply -f ./k8s/postgres.yaml
# Wait 30 seconds for postgres
kubectl wait --for=condition=ready pod -l app=postgres -n chaos-demo --timeout=120s
kubectl apply -f ./k8s/backend.yaml
kubectl apply -f ./k8s/frontend.yaml
kubectl apply -f ./k8s/chaos-injector.yaml
kubectl apply -f ./k8s/prometheus.yaml
kubectl apply -f ./k8s/grafana.yaml
kubectl apply -f ./k8s/anomaly-detector.yaml
kubectl apply -f ./k8s/healer.yaml
kubectl apply -f ./k8s/orchestrator.yaml
kubectl apply -f ./k8s/dashboard.yaml
```

**Step 8: Wait for everything**
```powershell
kubectl get pods -n chaos-demo -w
# Wait until ALL pods show "Running" and "1/1" — takes 2-3 minutes
# Press Ctrl+C when all are ready
```

**Step 9: Open the dashboard**
```powershell
minikube service dashboard-svc -n chaos-demo
# This opens your browser to the dashboard
```

---

### Running the Demo

**Terminal 1: Watch the orchestrator brain (KEEP THIS VISIBLE)**
```powershell
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
kubectl logs -f deploy/orchestrator -n chaos-demo
```
You'll see lines like:
```
[1·FETCH] error_rate=0.0000 | p95_latency=0.0150 | request_rate=2.34 | pod_count=3
[2·DETECT] ✅ Normal (score=0.0745)
```

**Terminal 2: Inject chaos**

Option A — Kill a pod:
```powershell
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
kubectl delete pod -l app=backend -n chaos-demo --wait=false
```

Option B — Inject 50% errors:
```powershell
kubectl exec deploy/backend -n chaos-demo -- curl -s -X POST http://localhost:5001/chaos/config -H "Content-Type: application/json" -d "{\"error_rate\": 0.5}"
```

Option C — Inject 3s latency:
```powershell
kubectl exec deploy/backend -n chaos-demo -- curl -s -X POST http://localhost:5001/chaos/config -H "Content-Type: application/json" -d "{\"latency_ms\": 3000}"
```

**Terminal 1: Watch the magic happen**
Within 30-60 seconds you'll see:
```
[2·DETECT] 🚨 ANOMALY — error_rate spiked to 50%
[3·RCA   ] 🔍 Root cause: chaos error injection active (90% confidence)
[4·DECIDE] 🧠 Rolling restart with 85% confidence
[6·HEAL  ] ✅ Action executed successfully
```

**Stop the chaos (reset to normal):**
```powershell
kubectl exec deploy/backend -n chaos-demo -- curl -s -X POST http://localhost:5001/chaos/config -H "Content-Type: application/json" -d "{\"error_rate\": 0.0, \"latency_ms\": 0}"
```

---

### Stopping Everything

**Option 1: Just stop Minikube (keeps everything saved)**
```powershell
minikube stop
```
Next time: `minikube start` and everything comes back.

**Option 2: Delete everything (clean slate)**
```powershell
kubectl delete namespace chaos-demo
minikube stop
# Or fully destroy: minikube delete
```

---

### Quick Access URLs (after minikube start)

```powershell
minikube service dashboard-svc -n chaos-demo     # Main Dashboard
minikube service grafana-svc -n chaos-demo       # Grafana (admin/admin)
minikube service frontend-svc -n chaos-demo      # App Frontend
minikube service prometheus-svc -n chaos-demo    # Prometheus
```

---

### Troubleshooting

**"Pods stuck in ImagePullBackOff"**
```powershell
# You forgot to point Docker to Minikube:
& minikube -p minikube docker-env --shell powershell | Invoke-Expression
# Then rebuild the failing image
```

**"Orchestrator says 'Waiting for Prometheus'"**
```powershell
# Prometheus isn't ready yet, just wait 1-2 minutes
kubectl logs -f deploy/orchestrator -n chaos-demo
```

**"ML model still in BASELINE phase"**
```powershell
# It needs 20 samples (5 min). Just wait. Or restart it:
kubectl rollout restart deploy/orchestrator -n chaos-demo
```

**"Can't access dashboard from browser"**
```powershell
# Always use this command — it handles the networking for you:
minikube service dashboard-svc -n chaos-demo
```
