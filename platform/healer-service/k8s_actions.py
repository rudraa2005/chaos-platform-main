"""
Kubernetes Actions Executor
============================
Translates HealingAction decisions into real Kubernetes API calls.
Each action type maps to one or more K8s API operations.
"""

import logging
from datetime import datetime

from kubernetes import client, config

logger = logging.getLogger("healer.k8s-actions")

# Load K8s config
try:
    config.load_incluster_config()
    logger.info("Loaded in-cluster K8s config")
except config.ConfigException:
    config.load_kube_config()
    logger.info("Loaded local kubeconfig")

v1 = client.CoreV1Api()
apps_v1 = client.AppsV1Api()

NAMESPACE = "chaos-demo"


class K8sActionExecutor:
    """Executes healing actions via the Kubernetes API."""

    def __init__(self, namespace: str = NAMESPACE):
        self.namespace = namespace
        self.execution_log: list[dict] = []

    def execute(self, action_type: str, target_service: str,
                parameters: dict = None) -> dict:
        """
        Dispatch an action to the appropriate K8s operation.
        Returns an execution result dict.
        """
        parameters = parameters or {}

        executors = {
            "rolling_restart": self._rolling_restart,
            "scale_up": self._scale_up,
            "scale_down": self._scale_down,
            "restart_and_scale": self._restart_and_scale,
            "check_dependencies": self._check_dependencies,
            "observe": self._observe,
        }

        executor = executors.get(action_type)
        if not executor:
            result = {
                "action": action_type,
                "target": target_service,
                "status": "unknown_action",
                "message": f"No executor registered for action: {action_type}",
            }
        else:
            try:
                result = executor(target_service, parameters)
            except Exception as e:
                logger.error("Action execution failed: %s — %s", action_type, e)
                result = {
                    "action": action_type,
                    "target": target_service,
                    "status": "error",
                    "message": str(e),
                }

        result["timestamp"] = datetime.utcnow().isoformat()
        self.execution_log.insert(0, result)
        if len(self.execution_log) > 50:
            self.execution_log.pop()

        return result

    # ------------------------------------------------------------------
    # Action: Rolling Restart
    # ------------------------------------------------------------------
    def _rolling_restart(self, service: str, params: dict) -> dict:
        """
        Trigger a rolling restart by patching the Deployment with a
        restart annotation. This is the same mechanism as `kubectl rollout restart`.
        """
        restart_time = datetime.utcnow().isoformat()

        body = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {
                            "kubectl.kubernetes.io/restartedAt": restart_time,
                            "healer.microserver/reason": "auto-healing",
                        }
                    }
                }
            }
        }

        apps_v1.patch_namespaced_deployment(
            name=service,
            namespace=self.namespace,
            body=body,
        )

        logger.info("Rolling restart triggered: %s", service)
        return {
            "action": "rolling_restart",
            "target": service,
            "status": "executed",
            "message": f"Rolling restart triggered at {restart_time}",
        }

    # ------------------------------------------------------------------
    # Action: Scale Up
    # ------------------------------------------------------------------
    def _scale_up(self, service: str, params: dict) -> dict:
        """
        Increase the replica count of a Deployment.
        Default: scale to 4 replicas (from 2).
        """
        target_replicas = params.get("scale_to", 4)

        # Read current replica count
        deployment = apps_v1.read_namespaced_deployment(
            name=service, namespace=self.namespace
        )
        current = deployment.spec.replicas or 2

        if current >= target_replicas:
            return {
                "action": "scale_up",
                "target": service,
                "status": "skipped",
                "message": f"Already at {current} replicas (target={target_replicas})",
            }

        body = {"spec": {"replicas": target_replicas}}
        apps_v1.patch_namespaced_deployment(
            name=service, namespace=self.namespace, body=body
        )

        logger.info("Scaled up %s: %d → %d replicas", service, current, target_replicas)
        return {
            "action": "scale_up",
            "target": service,
            "status": "executed",
            "message": f"Scaled from {current} to {target_replicas} replicas",
            "previous_replicas": current,
            "new_replicas": target_replicas,
        }

    # ------------------------------------------------------------------
    # Action: Scale Down (recovery)
    # ------------------------------------------------------------------
    def _scale_down(self, service: str, params: dict) -> dict:
        """Scale back down to normal replica count after recovery."""
        target_replicas = params.get("scale_to", 2)

        deployment = apps_v1.read_namespaced_deployment(
            name=service, namespace=self.namespace
        )
        current = deployment.spec.replicas or 2

        if current <= target_replicas:
            return {
                "action": "scale_down",
                "target": service,
                "status": "skipped",
                "message": f"Already at {current} replicas",
            }

        body = {"spec": {"replicas": target_replicas}}
        apps_v1.patch_namespaced_deployment(
            name=service, namespace=self.namespace, body=body
        )

        logger.info("Scaled down %s: %d → %d replicas", service, current, target_replicas)
        return {
            "action": "scale_down",
            "target": service,
            "status": "executed",
            "message": f"Scaled from {current} to {target_replicas} replicas",
        }

    # ------------------------------------------------------------------
    # Action: Restart + Scale (two-phase)
    # ------------------------------------------------------------------
    def _restart_and_scale(self, service: str, params: dict) -> dict:
        """Execute a rolling restart, then scale up."""
        restart_result = self._rolling_restart(service, params)
        scale_to = params.get("then_scale_to", 3)
        scale_result = self._scale_up(service, {"scale_to": scale_to})

        return {
            "action": "restart_and_scale",
            "target": service,
            "status": "executed",
            "message": f"Restarted and scaled to {scale_to} replicas",
            "sub_actions": [restart_result, scale_result],
        }

    # ------------------------------------------------------------------
    # Action: Check Dependencies
    # ------------------------------------------------------------------
    def _check_dependencies(self, service: str, params: dict) -> dict:
        """
        Check if dependent services (postgres, other services) are healthy.
        If a dependency is down, attempt to restart it.
        """
        dependencies = {
            "backend": ["postgres"],
            "frontend": ["backend"],
        }

        deps = dependencies.get(service, [])
        dep_status = {}

        for dep in deps:
            try:
                pods = v1.list_namespaced_pod(
                    namespace=self.namespace,
                    label_selector=f"app={dep}",
                    field_selector="status.phase=Running",
                )
                running = len(pods.items)
                dep_status[dep] = {
                    "running_pods": running,
                    "healthy": running > 0,
                }

                # If dependency is down, restart it
                if running == 0:
                    logger.warning("Dependency %s is DOWN, triggering restart", dep)
                    self._rolling_restart(dep, {})
                    dep_status[dep]["action_taken"] = "rolling_restart"

            except Exception as e:
                dep_status[dep] = {"error": str(e)}

        return {
            "action": "check_dependencies",
            "target": service,
            "status": "executed",
            "message": f"Checked {len(deps)} dependencies",
            "dependencies": dep_status,
        }

    # ------------------------------------------------------------------
    # Action: Observe (no-op)
    # ------------------------------------------------------------------
    def _observe(self, service: str, params: dict) -> dict:
        """No action — just log that we're monitoring."""
        return {
            "action": "observe",
            "target": service,
            "status": "observed",
            "message": "No action taken. Continuing to monitor.",
        }

    def get_execution_log(self, limit: int = 20) -> list[dict]:
        return self.execution_log[:limit]
