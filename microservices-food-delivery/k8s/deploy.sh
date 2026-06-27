#!/bin/bash
set -e

# ============================================================
# Food Delivery Microservices - Kubernetes Deploy Script
# ============================================================
# Usage:
#   ./deploy.sh              # Build images + deploy to k8s
#   ./deploy.sh --build-only # Only build Docker images
#   ./deploy.sh --apply-only # Only apply k8s manifests
#   ./deploy.sh --delete     # Tear down everything
# ============================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
K8S_DIR="$SCRIPT_DIR"

IMAGE_PREFIX="food-delivery"
SERVICES="api-gateway user-service restaurant-service order-service payment-service delivery-service"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

log()  { echo -e "${GREEN}[✓]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
err()  { echo -e "${RED}[✗]${NC} $1"; }

# ---- Check if using minikube and set docker env ----
setup_docker_env() {
    if command -v minikube &> /dev/null && minikube status &> /dev/null; then
        warn "Minikube detected — using minikube's Docker daemon"
        eval $(minikube docker-env)
    fi
}

# ---- Build all Docker images ----
build_images() {
    log "Building Docker images..."
    cd "$PROJECT_DIR"
    for svc in $SERVICES; do
        log "  Building $IMAGE_PREFIX/$svc:latest"
        docker build -t "$IMAGE_PREFIX/$svc:latest" -f "$svc/Dockerfile" .
    done
    log "All images built!"
}

# ---- Apply all K8s manifests in order ----
apply_manifests() {
    log "Applying Kubernetes manifests..."

    kubectl apply -f "$K8S_DIR/namespace.yaml"
    log "  Namespace created"

    kubectl apply -f "$K8S_DIR/configmap.yaml"
    log "  ConfigMaps created"

    kubectl apply -f "$K8S_DIR/postgres.yaml"
    kubectl apply -f "$K8S_DIR/redis.yaml"
    log "  Infrastructure (Postgres + Redis) deployed"

    # Wait for postgres to be ready
    warn "  Waiting for Postgres to be ready..."
    kubectl wait --for=condition=ready pod -l app=postgres -n food-delivery --timeout=120s

    warn "  Waiting for Redis to be ready..."
    kubectl wait --for=condition=ready pod -l app=redis -n food-delivery --timeout=60s

    # Deploy services
    kubectl apply -f "$K8S_DIR/user-service.yaml"
    kubectl apply -f "$K8S_DIR/restaurant-service.yaml"
    kubectl apply -f "$K8S_DIR/payment-service.yaml"
    kubectl apply -f "$K8S_DIR/delivery-service.yaml"
    log "  Core services deployed"

    kubectl apply -f "$K8S_DIR/order-service.yaml"
    log "  Order service deployed"

    kubectl apply -f "$K8S_DIR/api-gateway.yaml"
    log "  API Gateway deployed"

    echo ""
    log "All resources deployed to namespace 'food-delivery'!"
    echo ""
    log "Check status:  kubectl get pods -n food-delivery"
    log "Check services: kubectl get svc -n food-delivery"

    # Show access info
    if command -v minikube &> /dev/null && minikube status &> /dev/null; then
        GATEWAY_URL=$(minikube service api-gateway -n food-delivery --url 2>/dev/null || echo "")
        if [ -n "$GATEWAY_URL" ]; then
            log "API Gateway URL: $GATEWAY_URL"
        else
            log "Access via: minikube service api-gateway -n food-delivery"
        fi
    else
        log "API Gateway available at NodePort: http://<node-ip>:30080"
    fi
}

# ---- Delete everything ----
delete_all() {
    warn "Deleting all food-delivery resources..."
    kubectl delete namespace food-delivery --ignore-not-found
    log "Namespace 'food-delivery' deleted"
}

# ---- Main ----
case "${1:-}" in
    --build-only)
        setup_docker_env
        build_images
        ;;
    --apply-only)
        apply_manifests
        ;;
    --delete)
        delete_all
        ;;
    *)
        setup_docker_env
        build_images
        apply_manifests
        ;;
esac
