"""
Kubernetes Self-Healing Automation Module
==========================================
Standalone module for performing healing actions via the Kubernetes API.
Works both in-cluster (ServiceAccount) and locally (kubeconfig).

Usage:
  # As CLI
  python k8s_healer.py restart-pod backend chaos-demo
  python k8s_healer.py rolling-restart backend chaos-demo
  python k8s_healer.py scale backend 4 chaos-demo
  python k8s_healer.py status chaos-demo
  python k8s_healer.py drain-pod <pod-name> chaos-demo

  # As library
  from k8s_healer import K8sHealer
  healer = K8sHealer(namespace="chaos-demo")
  healer.rolling_restart("backend")
"""

import sys
import time
import logging
import argparse
from datetime import datetime
from typing import Optional

from kubernetes import client, config
from kubernetes.client.rest import ApiException

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("k8s-healer")


# ═══════════════════════════════════════════════════════════════════════════
# Config Loader — works in-cluster AND locally
# ═══════════════════════════════════════════════════════════════════════════

def load_k8s_config():
    """
    Load Kubernetes configuration.
    Tries in-cluster config first (for pods), falls back to kubeconfig (for local dev).
    """
    try:
        config.load_incluster_config()
        logger.info("Loaded in-cluster Kubernetes config (ServiceAccount)")
        return "in-cluster"
    except config.ConfigException:
        try:
            config.load_kube_config()
            logger.info("Loaded local kubeconfig (~/.kube/config)")
            return "kubeconfig"
        except config.ConfigException as e:
            logger.error("Cannot load K8s config: %s", e)
            raise RuntimeError(
                "No Kubernetes config found. "
                "Run inside a cluster or set KUBECONFIG env var."
            ) from e


# ═══════════════════════════════════════════════════════════════════════════
# K8sHealer — Main Class
# ═══════════════════════════════════════════════════════════════════════════

class K8sHealer:
    """
    Performs self-healing actions on Kubernetes deployments and pods.

    All methods return a result dict with:
      - action: str — what was done
      - target: str — deployment or pod name
      - status: "success" | "skipped" | "error"
      - message: str — human-readable description
      - timestamp: str — ISO 8601
    """

    def __init__(self, namespace: str = "chaos-demo"):
        self.namespace = namespace
        self.config_source = load_k8s_config()
        self.v1 = client.CoreV1Api()
        self.apps_v1 = client.AppsV1Api()
        self.history: list[dict] = []

    def _record(self, result: dict) -> dict:
        """Add timestamp and store in history."""
        result["timestamp"] = datetime.utcnow().isoformat()
        self.history.insert(0, result)
        if len(self.history) > 100:
            self.history.pop()
        return result

    # ------------------------------------------------------------------
    # 1. Rolling Restart (= kubectl rollout restart)
    # ------------------------------------------------------------------
    def rolling_restart(self, deployment_name: str) -> dict:
        """
        Trigger a rolling restart by patching the Deployment with
        a restart annotation. Kubernetes replaces pods one-by-one.

        How it works:
          - Patches spec.template.metadata.annotations with a timestamp
          - This changes the pod template, triggering a rollout
          - K8s creates new pods before terminating old ones (zero downtime)

        When to use:
          - Application is in a bad state (memory leak, corrupted cache)
          - After deploying a config change
          - To recover from crash loops
        """
        try:
            restart_time = datetime.utcnow().isoformat()
            body = {
                "spec": {
                    "template": {
                        "metadata": {
                            "annotations": {
                                "kubectl.kubernetes.io/restartedAt": restart_time,
                                "healer/trigger": "self-healing-automation",
                            }
                        }
                    }
                }
            }

            self.apps_v1.patch_namespaced_deployment(
                name=deployment_name,
                namespace=self.namespace,
                body=body,
            )

            logger.info("✅ Rolling restart: %s (at %s)", deployment_name, restart_time)
            return self._record({
                "action": "rolling_restart",
                "target": deployment_name,
                "status": "success",
                "message": f"Rolling restart triggered at {restart_time}",
            })

        except ApiException as e:
            logger.error("❌ Rolling restart failed: %s — %s", deployment_name, e.reason)
            return self._record({
                "action": "rolling_restart",
                "target": deployment_name,
                "status": "error",
                "message": f"API error {e.status}: {e.reason}",
            })

    # ------------------------------------------------------------------
    # 2. Scale Deployment
    # ------------------------------------------------------------------
    def scale(self, deployment_name: str, replicas: int) -> dict:
        """
        Scale a deployment to the specified replica count.

        How it works:
          - Patches spec.replicas on the Deployment
          - K8s scheduler creates/terminates pods to match

        When to use:
          - Scale UP: high latency caused by load (more pods = more capacity)
          - Scale DOWN: after recovery, return to baseline replica count
        """
        try:
            # Read current state
            deployment = self.apps_v1.read_namespaced_deployment(
                name=deployment_name, namespace=self.namespace
            )
            current = deployment.spec.replicas or 1

            if current == replicas:
                logger.info("⏭ Scale skipped: %s already at %d replicas",
                           deployment_name, replicas)
                return self._record({
                    "action": "scale",
                    "target": deployment_name,
                    "status": "skipped",
                    "message": f"Already at {replicas} replicas",
                    "current_replicas": current,
                })

            body = {"spec": {"replicas": replicas}}
            self.apps_v1.patch_namespaced_deployment(
                name=deployment_name, namespace=self.namespace, body=body
            )

            direction = "up" if replicas > current else "down"
            logger.info("✅ Scaled %s %s: %d → %d replicas",
                       deployment_name, direction, current, replicas)
            return self._record({
                "action": f"scale_{direction}",
                "target": deployment_name,
                "status": "success",
                "message": f"Scaled from {current} to {replicas} replicas",
                "previous_replicas": current,
                "new_replicas": replicas,
            })

        except ApiException as e:
            logger.error("❌ Scale failed: %s — %s", deployment_name, e.reason)
            return self._record({
                "action": "scale",
                "target": deployment_name,
                "status": "error",
                "message": f"API error {e.status}: {e.reason}",
            })

    # ------------------------------------------------------------------
    # 3. Restart Specific Pod (delete → Deployment recreates)
    # ------------------------------------------------------------------
    def restart_pod(self, deployment_name: str, pod_name: Optional[str] = None) -> dict:
        """
        Delete a specific pod (or a random one from the deployment).
        The Deployment controller automatically recreates it.

        How it works:
          - If pod_name is given, deletes that pod
          - Otherwise, picks a random running pod from the deployment
          - The Deployment's replicaset detects the missing pod and creates a new one

        When to use:
          - Single pod is in a bad state but others are fine
          - Targeted recovery (vs rolling restart which cycles ALL pods)
        """
        try:
            if not pod_name:
                # Find a running pod from this deployment
                pods = self.v1.list_namespaced_pod(
                    namespace=self.namespace,
                    label_selector=f"app={deployment_name}",
                    field_selector="status.phase=Running",
                )
                if not pods.items:
                    return self._record({
                        "action": "restart_pod",
                        "target": deployment_name,
                        "status": "skipped",
                        "message": "No running pods found",
                    })
                import random
                pod_name = random.choice(pods.items).metadata.name

            self.v1.delete_namespaced_pod(
                name=pod_name,
                namespace=self.namespace,
                grace_period_seconds=10,
            )

            logger.info("✅ Pod restarted: %s (deployment: %s)", pod_name, deployment_name)
            return self._record({
                "action": "restart_pod",
                "target": f"{deployment_name}/{pod_name}",
                "status": "success",
                "message": f"Pod {pod_name} deleted (will be recreated)",
            })

        except ApiException as e:
            logger.error("❌ Pod restart failed: %s — %s", pod_name, e.reason)
            return self._record({
                "action": "restart_pod",
                "target": pod_name or deployment_name,
                "status": "error",
                "message": f"API error {e.status}: {e.reason}",
            })

    # ------------------------------------------------------------------
    # 4. Rollback Deployment (undo last rollout)
    # ------------------------------------------------------------------
    def rollback(self, deployment_name: str) -> dict:
        """
        Rollback a deployment to its previous revision.

        How it works:
          - The K8s Python client doesn't have a direct rollback method
          - We read the deployment's rollout history and patch to the previous revision
          - Equivalent to: kubectl rollout undo deployment/<name>

        When to use:
          - A bad deployment was pushed and is causing errors
          - Need to revert to the last known-good state
        """
        try:
            # Get current deployment
            deployment = self.apps_v1.read_namespaced_deployment(
                name=deployment_name, namespace=self.namespace
            )

            # Read ReplicaSets to find the previous revision
            rs_list = self.apps_v1.list_namespaced_replica_set(
                namespace=self.namespace,
                label_selector=f"app={deployment_name}",
            )

            if len(rs_list.items) < 2:
                return self._record({
                    "action": "rollback",
                    "target": deployment_name,
                    "status": "skipped",
                    "message": "No previous revision to rollback to",
                })

            # Sort by revision number (in annotations)
            revisions = []
            for rs in rs_list.items:
                rev = rs.metadata.annotations.get(
                    "deployment.kubernetes.io/revision", "0"
                )
                revisions.append((int(rev), rs))
            revisions.sort(key=lambda x: x[0], reverse=True)

            # Patch deployment with previous ReplicaSet's pod template
            previous_rs = revisions[1][1]  # second-newest = previous
            previous_template = previous_rs.spec.template

            body = {"spec": {"template": previous_template}}
            self.apps_v1.patch_namespaced_deployment(
                name=deployment_name, namespace=self.namespace, body=body
            )

            logger.info("✅ Rollback: %s → revision %d", deployment_name, revisions[1][0])
            return self._record({
                "action": "rollback",
                "target": deployment_name,
                "status": "success",
                "message": f"Rolled back to revision {revisions[1][0]}",
            })

        except ApiException as e:
            logger.error("❌ Rollback failed: %s — %s", deployment_name, e.reason)
            return self._record({
                "action": "rollback",
                "target": deployment_name,
                "status": "error",
                "message": f"API error {e.status}: {e.reason}",
            })

    # ------------------------------------------------------------------
    # 5. Get Deployment Status
    # ------------------------------------------------------------------
    def get_status(self, deployment_name: Optional[str] = None) -> dict:
        """
        Get current status of a deployment or all deployments in the namespace.
        """
        try:
            if deployment_name:
                dep = self.apps_v1.read_namespaced_deployment(
                    name=deployment_name, namespace=self.namespace
                )
                return self._format_deployment(dep)
            else:
                deps = self.apps_v1.list_namespaced_deployment(
                    namespace=self.namespace
                )
                return {
                    "namespace": self.namespace,
                    "deployments": [self._format_deployment(d) for d in deps.items],
                    "total": len(deps.items),
                }

        except ApiException as e:
            return {"error": f"API error {e.status}: {e.reason}"}

    def _format_deployment(self, dep) -> dict:
        spec = dep.spec
        status = dep.status
        return {
            "name": dep.metadata.name,
            "replicas": {
                "desired": spec.replicas,
                "ready": status.ready_replicas or 0,
                "available": status.available_replicas or 0,
                "unavailable": status.unavailable_replicas or 0,
            },
            "strategy": spec.strategy.type if spec.strategy else "unknown",
            "image": spec.template.spec.containers[0].image if spec.template.spec.containers else "unknown",
            "conditions": [
                {"type": c.type, "status": c.status, "reason": c.reason or ""}
                for c in (status.conditions or [])
            ],
        }

    # ------------------------------------------------------------------
    # 6. List Pods
    # ------------------------------------------------------------------
    def list_pods(self, app_label: Optional[str] = None) -> list[dict]:
        """List pods, optionally filtered by app label."""
        try:
            kwargs = {"namespace": self.namespace}
            if app_label:
                kwargs["label_selector"] = f"app={app_label}"

            pods = self.v1.list_namespaced_pod(**kwargs)
            return [
                {
                    "name": p.metadata.name,
                    "app": p.metadata.labels.get("app", "?"),
                    "phase": p.status.phase,
                    "ready": bool(p.status.container_statuses)
                    and all(cs.ready for cs in (p.status.container_statuses or [])),
                    "ip": p.status.pod_ip,
                    "node": p.spec.node_name,
                    "restarts": sum(
                        cs.restart_count for cs in (p.status.container_statuses or [])
                    ),
                    "age": (
                        datetime.utcnow() - p.metadata.creation_timestamp.replace(tzinfo=None)
                    ).total_seconds(),
                }
                for p in pods.items
            ]
        except ApiException as e:
            return [{"error": f"API error {e.status}: {e.reason}"}]

    # ------------------------------------------------------------------
    # 7. Wait for Rollout
    # ------------------------------------------------------------------
    def wait_for_rollout(self, deployment_name: str, timeout: int = 120) -> dict:
        """
        Wait until a deployment rollout is complete.
        Polls every 5s until all replicas are ready or timeout is hit.
        """
        start = time.time()
        while time.time() - start < timeout:
            dep = self.apps_v1.read_namespaced_deployment(
                name=deployment_name, namespace=self.namespace
            )
            desired = dep.spec.replicas or 1
            ready = dep.status.ready_replicas or 0
            updated = dep.status.updated_replicas or 0

            if ready >= desired and updated >= desired:
                elapsed = time.time() - start
                logger.info("✅ Rollout complete: %s (%d/%d ready in %.0fs)",
                           deployment_name, ready, desired, elapsed)
                return self._record({
                    "action": "wait_for_rollout",
                    "target": deployment_name,
                    "status": "success",
                    "message": f"Rollout complete: {ready}/{desired} ready in {elapsed:.0f}s",
                })

            logger.info("⏳ Waiting: %s (%d/%d ready)", deployment_name, ready, desired)
            time.sleep(5)

        return self._record({
            "action": "wait_for_rollout",
            "target": deployment_name,
            "status": "timeout",
            "message": f"Rollout did not complete within {timeout}s",
        })


# ═══════════════════════════════════════════════════════════════════════════
# CLI Interface
# ═══════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Kubernetes Self-Healing Automation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python k8s_healer.py rolling-restart backend -n chaos-demo
  python k8s_healer.py scale backend 4 -n chaos-demo
  python k8s_healer.py restart-pod backend -n chaos-demo
  python k8s_healer.py rollback backend -n chaos-demo
  python k8s_healer.py status -n chaos-demo
  python k8s_healer.py status backend -n chaos-demo
  python k8s_healer.py pods -n chaos-demo
  python k8s_healer.py pods backend -n chaos-demo
        """,
    )

    parser.add_argument("action", choices=[
        "rolling-restart", "scale", "restart-pod", "rollback",
        "status", "pods", "wait",
    ], help="Healing action to perform")

    parser.add_argument("target", nargs="?", default=None,
                       help="Deployment or pod name")
    parser.add_argument("value", nargs="?", default=None,
                       help="Value (e.g., replica count for scale)")
    parser.add_argument("-n", "--namespace", default="chaos-demo",
                       help="Kubernetes namespace (default: chaos-demo)")

    args = parser.parse_args()
    healer = K8sHealer(namespace=args.namespace)

    if args.action == "rolling-restart":
        if not args.target:
            parser.error("rolling-restart requires a deployment name")
        result = healer.rolling_restart(args.target)

    elif args.action == "scale":
        if not args.target or not args.value:
            parser.error("scale requires: <deployment> <replica-count>")
        result = healer.scale(args.target, int(args.value))

    elif args.action == "restart-pod":
        if not args.target:
            parser.error("restart-pod requires a deployment name")
        result = healer.restart_pod(args.target, pod_name=args.value)

    elif args.action == "rollback":
        if not args.target:
            parser.error("rollback requires a deployment name")
        result = healer.rollback(args.target)

    elif args.action == "status":
        result = healer.get_status(args.target)

    elif args.action == "pods":
        result = healer.list_pods(args.target)

    elif args.action == "wait":
        if not args.target:
            parser.error("wait requires a deployment name")
        timeout = int(args.value) if args.value else 120
        result = healer.wait_for_rollout(args.target, timeout)

    else:
        parser.print_help()
        return

    # Pretty-print result
    import json
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
