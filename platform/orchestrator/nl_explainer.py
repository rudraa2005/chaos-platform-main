"""
Natural Language Explainer
===========================
Generates human-readable, narrative-style explanations for every
stage of the self-healing pipeline. Designed for dashboards, logs,
and stakeholder communication.

Example output:
  "🚨 The system detected a HIGH ERROR RATE anomaly on the backend
   service. The error rate spiked to 42%, far above the normal
   baseline of 0.1%. Root cause analysis indicates this is likely
   caused by chaos error injection (90% confidence). The system
   decided to perform a rolling restart with 85% confidence, based
   on the rule 'high_error_rate_rule'. The action was executed
   successfully — all pods were restarted within 15 seconds."
"""

import logging
from typing import Optional

logger = logging.getLogger("orchestrator.explainer")


class NLExplainer:
    """Generates natural language explanations for pipeline events."""

    # Severity emoji mapping
    SEVERITY_EMOJI = {
        "critical": "🔴",
        "warning": "🟡",
        "info": "🔵",
    }

    # Action descriptions (human-readable)
    ACTION_DESCRIPTIONS = {
        "rolling_restart": "perform a rolling restart (replacing all pods one-by-one with fresh instances)",
        "scale_up": "scale up the deployment (adding more pod replicas to handle the load)",
        "scale_down": "scale down the deployment (reducing replicas back to normal)",
        "restart_pod": "restart a single pod (deleting it so Kubernetes recreates it)",
        "restart_and_scale": "restart all pods AND scale up (clearing bad state + adding capacity)",
        "rollback": "rollback to the previous deployment version",
        "check_dependencies": "check downstream dependencies (database, external services)",
        "observe": "continue monitoring without taking action",
    }

    def explain_anomaly(self, metrics: dict, score: float, anomaly_type: str,
                        reasons: list[str]) -> str:
        """Generate a natural language explanation of the detected anomaly."""
        severity = self._get_severity(anomaly_type, metrics)
        emoji = self.SEVERITY_EMOJI.get(severity, "⚠️")

        # Build metric summary
        metric_parts = []
        er = metrics.get("error_rate", 0)
        p95 = metrics.get("p95_latency", 0)
        rps = metrics.get("request_rate", 0)
        pods = metrics.get("pod_count", 0)

        if er > 0.05:
            metric_parts.append(f"error rate spiked to {er:.1%}")
        if p95 > 1.0:
            metric_parts.append(f"p95 latency reached {p95:.2f}s")
        if pods < 2:
            metric_parts.append(f"only {int(pods)} pod(s) are running (expected 2)")
        if rps < 1.0:
            metric_parts.append(f"request throughput dropped to {rps:.1f} req/s")

        metric_summary = ", ".join(metric_parts) if metric_parts else "unusual metric pattern detected"

        type_name = anomaly_type.replace("_", " ").upper()

        return (
            f"{emoji} The system detected a {type_name} anomaly on the backend service. "
            f"Specifically, {metric_summary}. "
            f"The anomaly score is {score:.4f} (more negative = more anomalous)."
        )

    def explain_rca(self, cause: str, confidence: float, category: str,
                    causal_chain: list[str], evidence: list[str]) -> str:
        """Generate a natural language explanation of the root cause analysis."""
        conf_word = self._confidence_word(confidence)

        chain_text = " → ".join(causal_chain[:4])  # limit chain display

        return (
            f"🔍 Root cause analysis indicates this is {conf_word} caused by: "
            f"\"{cause}\" ({confidence:.0%} confidence, category: {category}). "
            f"Causal chain: {chain_text}."
        )

    def explain_decision(self, action: str, target: str, confidence: float,
                         rule_name: str, reason: str,
                         memory_boost: float = 0.0) -> str:
        """Generate a natural language explanation of the healing decision."""
        action_desc = self.ACTION_DESCRIPTIONS.get(action, action)
        conf_word = self._confidence_word(confidence)

        explanation = (
            f"🧠 The decision engine decided to {action_desc} on '{target}' "
            f"with {conf_word} confidence ({confidence:.0%}). "
            f"This decision was made by the '{rule_name}' rule: {reason}"
        )

        if memory_boost > 0:
            explanation += (
                f" Historical data supports this action "
                f"(confidence boosted by +{memory_boost:.0%} based on past success)."
            )
        elif memory_boost < 0:
            explanation += (
                f" Note: historical data suggests caution "
                f"(confidence adjusted by {memory_boost:.0%} due to past failures)."
            )

        return explanation

    def explain_execution(self, action: str, result_status: str,
                          result_message: str) -> str:
        """Generate a natural language explanation of the action execution."""
        if result_status in ("success", "executed"):
            return (
                f"✅ The healing action was executed successfully. "
                f"{result_message}"
            )
        elif result_status == "skipped":
            return f"⏭ The action was skipped: {result_message}"
        elif result_status == "error":
            return f"❌ The healing action failed: {result_message}"
        else:
            return f"ℹ️ Action result: {result_message}"

    def explain_recovery(self, anomaly_duration_cycles: int,
                         recovery_time: float = 0) -> str:
        """Generate a natural language explanation of recovery."""
        duration_text = f"{anomaly_duration_cycles} monitoring cycles"
        if recovery_time > 0:
            duration_text += f" (~{recovery_time:.0f} seconds)"

        return (
            f"✅ The system has RECOVERED and returned to normal operation. "
            f"The anomaly lasted {duration_text}. "
            f"All metrics are back within normal baseline ranges."
        )

    def full_incident_summary(self, anomaly_explanation: str,
                               rca_explanation: str,
                               decision_explanation: str,
                               execution_explanation: str) -> str:
        """Combine all explanations into a complete incident narrative."""
        return (
            f"{anomaly_explanation}\n\n"
            f"{rca_explanation}\n\n"
            f"{decision_explanation}\n\n"
            f"{execution_explanation}"
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _get_severity(self, anomaly_type: str, metrics: dict) -> str:
        if metrics.get("pod_count", 2) < 1:
            return "critical"
        if anomaly_type in ("pod_down", "dependency_failure"):
            return "critical"
        if anomaly_type in ("high_error_rate", "high_latency"):
            return "warning"
        return "info"

    def _confidence_word(self, confidence: float) -> str:
        if confidence >= 0.9:
            return "very high"
        elif confidence >= 0.75:
            return "high"
        elif confidence >= 0.6:
            return "moderate"
        elif confidence >= 0.4:
            return "low"
        else:
            return "very low"
