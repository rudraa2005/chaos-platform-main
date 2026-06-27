#!/bin/bash
# teardown.sh — Remove everything from Minikube
# Usage: bash scripts/teardown.sh

set -euo pipefail

echo "Tearing down chaos-demo namespace..."
kubectl delete namespace chaos-demo --ignore-not-found=true
echo "Done. All resources in 'chaos-demo' have been removed."
