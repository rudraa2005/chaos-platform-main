#!/bin/bash
# deploy.sh — Build images and deploy everything to Minikube
# Usage: bash scripts/deploy.sh

set -euo pipefail

echo "============================================"
echo "  Microserver — Minikube Deploy Script"
echo "============================================"

# ---- 1. Check prerequisites ----
echo ""
echo "[1/6] Checking prerequisites..."
command -v minikube >/dev/null 2>&1 || { echo "ERROR: minikube not found. Install it first."; exit 1; }
command -v kubectl  >/dev/null 2>&1 || { echo "ERROR: kubectl not found. Install it first."; exit 1; }
command -v docker   >/dev/null 2>&1 || { echo "ERROR: docker not found. Install it first."; exit 1; }

# ---- 2. Start Minikube (if not running) ----
echo "[2/6] Ensuring Minikube is running..."
if ! minikube status | grep -q "Running"; then
    echo "  Starting Minikube..."
    minikube start --cpus=4 --memory=4096 --driver=docker
else
    echo "  Minikube already running."
fi

# ---- 3. Point Docker to Minikube's daemon ----
echo "[3/6] Configuring Docker to use Minikube's daemon..."
eval $(minikube docker-env)

# ---- 4. Build images ----
echo "[4/6] Building Docker images inside Minikube..."

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

echo "  Building backend..."
docker build -t backend:latest "$PROJECT_ROOT/services/backend/"

echo "  Building frontend..."
docker build -t frontend:latest "$PROJECT_ROOT/services/frontend/"

echo "  Building chaos-injector..."
docker build -t chaos-injector:latest "$PROJECT_ROOT/platform/chaos-injector/"

echo "  Building anomaly-detector..."
docker build -t anomaly-detector:latest -f "$PROJECT_ROOT/platform/anomaly-detector/Dockerfile" "$PROJECT_ROOT/platform/"

echo "  Building healer-service..."
docker build -t healer-service:latest "$PROJECT_ROOT/platform/healer-service/"

echo "  Building orchestrator..."
docker build -t orchestrator:latest -f "$PROJECT_ROOT/platform/orchestrator/Dockerfile" "$PROJECT_ROOT/platform/"

echo "  Building dashboard..."
docker build -t dashboard:latest "$PROJECT_ROOT/platform/dashboard/"

echo "  (PostgreSQL uses the official postgres:15-alpine image — no build needed)"

# ---- 5. Apply K8s manifests ----
echo "[5/6] Applying Kubernetes manifests..."

kubectl apply -f "$PROJECT_ROOT/k8s/namespace.yaml"
echo "  Namespace created."

kubectl apply -f "$PROJECT_ROOT/k8s/postgres.yaml"
echo "  PostgreSQL deployed."

echo "  Waiting for PostgreSQL to be ready..."
kubectl wait --for=condition=ready pod -l app=postgres -n chaos-demo --timeout=120s

kubectl apply -f "$PROJECT_ROOT/k8s/backend.yaml"
echo "  Backend deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/frontend.yaml"
echo "  Frontend deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/chaos-injector.yaml"
echo "  Chaos injector deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/prometheus.yaml"
echo "  Prometheus deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/grafana.yaml"
echo "  Grafana deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/anomaly-detector.yaml"
echo "  Anomaly detector deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/healer.yaml"
echo "  Healer service deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/orchestrator.yaml"
echo "  Orchestrator deployed."

kubectl apply -f "$PROJECT_ROOT/k8s/dashboard.yaml"
echo "  Dashboard deployed."

echo "  Waiting for all pods to be ready..."
kubectl wait --for=condition=ready pod -l app=backend -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=frontend -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=prometheus -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=grafana -n chaos-demo --timeout=120s
kubectl wait --for=condition=ready pod -l app=anomaly-detector -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=healer -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=orchestrator -n chaos-demo --timeout=90s
kubectl wait --for=condition=ready pod -l app=dashboard -n chaos-demo --timeout=60s

# ---- 6. Print status ----
echo ""
echo "[6/6] Deployment complete!"
echo ""
echo "Pod Status:"
kubectl get pods -n chaos-demo -o wide
echo ""
echo "Services:"
kubectl get svc -n chaos-demo
echo ""

FRONTEND_URL=$(minikube service frontend-svc -n chaos-demo --url 2>/dev/null || echo "http://$(minikube ip):30080")
PROMETHEUS_URL=$(minikube service prometheus-svc -n chaos-demo --url 2>/dev/null || echo "http://$(minikube ip):30090")
GRAFANA_URL=$(minikube service grafana-svc -n chaos-demo --url 2>/dev/null || echo "http://$(minikube ip):30030")
ORCHESTRATOR_URL=$(minikube service orchestrator-svc -n chaos-demo --url 2>/dev/null || echo "http://$(minikube ip):30091")
DASHBOARD_URL=$(minikube service dashboard-svc -n chaos-demo --url 2>/dev/null || echo "http://$(minikube ip):30085")

echo "============================================"
echo "  ██ Dashboard:     $DASHBOARD_URL"
echo ""
echo "  Frontend:      $FRONTEND_URL"
echo "  Prometheus:    $PROMETHEUS_URL"
echo "  Grafana:       $GRAFANA_URL  (admin/admin)"
echo "  Orchestrator:  $ORCHESTRATOR_URL"
echo "  Backend API:   kubectl port-forward svc/backend-svc 5001:5001 -n chaos-demo"
echo "============================================"

