"""
Healer Service — Self-Healing Controller
==========================================
Receives anomaly alerts from the anomaly-detector, runs them through
the decision engine, and executes healing actions via the K8s API.
"""

import os
import logging
from datetime import datetime

from flask import Flask, jsonify, request
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST

from decision_engine import DecisionEngine, AnomalyAlert, create_default_engine
from k8s_actions import K8sActionExecutor

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s"
)
logger = logging.getLogger("healer")

import requests as http_requests

NAMESPACE = os.getenv("NAMESPACE", "chaos-demo")
DETECTOR_URL = os.getenv("DETECTOR_URL", "http://anomaly-detector-svc:8080")

# ---------------------------------------------------------------------------
# Initialize decision engine + K8s executor
# ---------------------------------------------------------------------------
engine: DecisionEngine = create_default_engine()
executor: K8sActionExecutor = K8sActionExecutor(namespace=NAMESPACE)

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
HEALING_ACTIONS = Counter(
    "healing_actions_total",
    "Total healing actions performed",
    ["service", "action", "status"]
)
ALERTS_RECEIVED = Counter(
    "healer_alerts_received_total",
    "Total anomaly alerts received"
)
LAST_ACTION_TIME = Gauge(
    "healer_last_action_timestamp",
    "Timestamp of the last healing action"
)


# ===========================================================================
# API Routes
# ===========================================================================

@app.route("/health")
def health():
    return jsonify({
        "status": "healthy",
        "service": "healer",
        "timestamp": datetime.utcnow().isoformat(),
        "rules_loaded": len(engine.rules),
    })


@app.route("/heal", methods=["POST"])
def heal():
    """
    Main endpoint — receive an anomaly alert and execute healing.

    Expected body from anomaly-detector:
    {
        "timestamp": "...",
        "service": "backend",
        "is_anomaly": true,
        "score": -0.47,
        "reasons": ["error_rate=0.35 (high, ...)"],
        "metrics": {"error_rate": 0.35, "p95_latency": 2.8, ...},
        "anomaly_type": "high_error_rate"
    }
    """
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"error": "no JSON body"}), 400

    ALERTS_RECEIVED.inc()

    # Parse alert
    alert = AnomalyAlert(
        timestamp=body.get("timestamp", datetime.utcnow().isoformat()),
        service=body.get("service", "unknown"),
        is_anomaly=body.get("is_anomaly", True),
        score=body.get("score", 0.0),
        reasons=body.get("reasons", []),
        metrics=body.get("metrics", {}),
        anomaly_type=body.get("anomaly_type", "general_anomaly"),
    )

    logger.info(
        "Alert received: service=%s type=%s score=%.4f",
        alert.service, alert.anomaly_type, alert.score
    )

    # Decision engine computes the action
    action = engine.decide(alert)
    logger.info(
        "Decision: action=%s target=%s confidence=%.0f%% rule=%s",
        action.action, action.target_service,
        action.confidence * 100, action.rule_name
    )

    # Execute the action via K8s API
    if action.action != "observe":
        result = executor.execute(
            action_type=action.action,
            target_service=action.target_service,
            parameters=action.parameters,
        )
        HEALING_ACTIONS.labels(
            service=action.target_service,
            action=action.action,
            status=result.get("status", "unknown")
        ).inc()
        LAST_ACTION_TIME.set_to_current_time()
        
        # --- ML FEEDBACK LOOP ---
        # Notify the anomaly detector that healing occurred, so it can enter a cooldown
        # and ignore the metric spikes caused by the healing itself (like pod restarts).
        try:
            http_requests.post(
                f"{DETECTOR_URL}/feedback",
                json={"action": action.action, "target": action.target_service},
                timeout=2
            )
            logger.info("Sent healing feedback to ML detector.")
        except Exception as e:
            logger.warning("Failed to send feedback to ML detector: %s", e)
            
    else:
        result = {"action": "observe", "status": "no_action", "message": action.reason}
        HEALING_ACTIONS.labels(
            service=action.target_service,
            action="observe",
            status="skipped"
        ).inc()

    response = {
        "alert": {
            "service": alert.service,
            "anomaly_type": alert.anomaly_type,
            "score": alert.score,
        },
        "decision": action.to_dict(),
        "execution": result,
    }

    logger.info("Healing complete: %s → %s → %s",
                alert.anomaly_type, action.action, result.get("status"))

    return jsonify(response), 200


@app.route("/rules", methods=["GET"])
def list_rules():
    """List all registered healing rules."""
    return jsonify({
        "rules": engine.get_rules_info(),
        "cooldown_seconds": engine.cooldown_seconds,
    })


@app.route("/history", methods=["GET"])
def history():
    """Recent decisions and executions."""
    limit = request.args.get("limit", 20, type=int)
    return jsonify({
        "decisions": engine.get_recent_actions(limit),
        "executions": executor.get_execution_log(limit),
    })


@app.route("/simulate", methods=["POST"])
def simulate():
    """
    Dry-run: evaluate an alert through the decision engine WITHOUT executing.
    Useful for testing rule logic.
    """
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"error": "no JSON body"}), 400

    alert = AnomalyAlert(
        timestamp=body.get("timestamp", datetime.utcnow().isoformat()),
        service=body.get("service", "backend"),
        is_anomaly=body.get("is_anomaly", True),
        score=body.get("score", -0.5),
        reasons=body.get("reasons", []),
        metrics=body.get("metrics", {}),
        anomaly_type=body.get("anomaly_type", "general_anomaly"),
    )

    action = engine.decide(alert)

    return jsonify({
        "mode": "simulation (dry-run)",
        "alert": {"service": alert.service, "type": alert.anomaly_type},
        "decision": action.to_dict(),
        "note": "No K8s action was executed.",
    })


@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.getenv("PORT", "8082"))
    logger.info("Healer service starting on port %d", port)
    logger.info("Rules loaded: %s", [r.name for r in engine.rules])
    app.run(host="0.0.0.0", port=port, debug=False)
