"""
ARC++ Execution Engine
======================
Handles the actual execution of healing actions on the K8s cluster.
"""

import logging
from typing import Dict, Any

logger = logging.getLogger("platform.execution_engine")

class ExecutionResult:
    """Standardized output of the Execution layer."""
    def __init__(self, success: bool, status: str, message: str, data: Dict[str, Any] = None):
        self.success = success
        self.status = status
        self.message = message
        self.data = data or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "status": self.status,
            "message": self.message,
            "data": self.data
        }

class ExecutionEngine:
    """
    Modular wrapper for K8s healing actions.
    """
    def __init__(self, k8s_healer):
        self.healer = k8s_healer

    def execute(self, action: str, target: str, incident_id: str, **kwargs) -> ExecutionResult:
        """
        Executes a specific recovery action.
        """
        if self.healer is None:
            return ExecutionResult(False, "no_client", "K8s healer client not initialized")

        logger.info("[EXECUTE] ⚡ Running '%s' on '%s' (Incident: %s)", 
                    action, target, incident_id)

        try:
            if action == "rolling_restart":
                res = self.healer.rolling_restart(target)
            elif action == "scale_up":
                res = self.healer.scale(target, kwargs.get("replicas", 4))
            elif action == "restart_pod":
                res = self.healer.restart_pod(target)
            elif action == "do_nothing" or action == "observe":
                return ExecutionResult(True, "observed", "No action taken as requested")
            else:
                return ExecutionResult(False, "unknown_action", f"Action {action} not supported")

            success = res.get("status") in ("success", "executed")
            return ExecutionResult(
                success=success,
                status=res.get("status", "unknown"),
                message=res.get("message", ""),
                data=res
            )
        except Exception as e:
            logger.error("[EXECUTE] Critical error: %s", e)
            return ExecutionResult(False, "error", str(e))
