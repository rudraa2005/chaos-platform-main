"""
Control Panel Dashboard
========================
Flask backend that proxies API calls to the orchestrator and
chaos-injector services. Serves a single-page dashboard.
"""

import os
import logging
import requests
from flask import Flask, jsonify, request, render_template

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("dashboard")

# Service URLs (in-cluster)
ORCHESTRATOR_URL = os.getenv("ORCHESTRATOR_URL", "http://orchestrator-svc:8090")
CHAOS_URL = os.getenv("CHAOS_URL", "http://chaos-injector-svc:8081")
BACKEND_URL = os.getenv("BACKEND_URL", "http://backend-svc:5001")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus-svc:9090")

TIMEOUT = 5  # seconds


def _proxy_get(url):
    try:
        r = requests.get(url, timeout=TIMEOUT)
        return r.json(), r.status_code
    except Exception as e:
        return {"error": str(e)}, 503


def _proxy_post(url, data=None):
    try:
        r = requests.post(url, json=data or {}, timeout=TIMEOUT)
        return r.json(), r.status_code
    except Exception as e:
        return {"error": str(e)}, 503


def _normalize_status(data):
    model = data.get("model") or {}
    readiness = data.get("readiness_flags") or {}
    features = data.get("features") or {
        "controlled_execution": True,
        "robust_detection": True,
        "smart_decision": True,
    }

    if "phase" not in model:
        if model.get("is_trained"):
            model["phase"] = "monitoring"
        elif model.get("baseline_samples"):
            model["phase"] = "baseline"
        else:
            model["phase"] = "ready" if readiness.get("ml_ready") else "warming_up"

    return {
        **data,
        "status": data.get("status", "running"),
        "mode": data.get("mode", "unknown"),
        "model": model,
        "prometheus_reachable": data.get("prometheus_reachable", readiness.get("prometheus_reachable", False)),
        "k8s_connected": data.get("k8s_connected", readiness.get("k8s_available", False)),
        "failsafe": data.get("failsafe", {
            "circuit_open": False,
            "consecutive_failures": 0,
            "actions_this_hour": 0,
        }),
        "learning_memory": data.get("learning_memory", {"total_incidents": 0, "action_effectiveness": {}}),
        "features": features,
    }


def _normalize_pipeline(data):
    events = data.get("events", [])
    normalized_events = []
    for event in events:
        phase = event.get("phase") or event.get("stage") or "event"
        normalized_events.append({
            **event,
            "phase": phase.upper() if phase.islower() else phase,
        })

    total = data.get("total")
    if total is None:
        total = data.get("totals", {}).get("events", len(normalized_events))

    return {
        **data,
        "events": normalized_events,
        "total": total,
    }


def _normalize_simulation(data):
    if "prediction" in data and "decision" in data:
        return data

    trace = data.get("trace") or {}
    ml = trace.get("ml") or {}
    failure = trace.get("failure") or {}
    decision_explanation = data.get("decision_explanation", "")

    return {
        **data,
        "prediction": {
            "is_anomaly": data.get("anomaly", False),
            "score": ml.get("score", 0.0),
            "severity": data.get("severity", "unknown"),
        },
        "root_causes": [{
            "cause": data.get("root_cause", failure.get("root_cause_service", "unknown")),
            "confidence": failure.get("confidence", 0.0),
            "category": data.get("failure_type", "unknown"),
        }],
        "decision": {
            "action": data.get("best_action", "observe"),
            "confidence": data.get("confidence", 0.0),
        },
        "nl_explanation": {
            "anomaly": decision_explanation,
            "rca": decision_explanation,
            "decision": decision_explanation,
        },
    }


# ── Pages ────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("dashboard.html")


# ── Orchestrator proxies ─────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    data, code = _proxy_get(f"{ORCHESTRATOR_URL}/status")
    return jsonify(_normalize_status(data)), code


@app.route("/api/pipeline")
def api_pipeline():
    data, code = _proxy_get(f"{ORCHESTRATOR_URL}/pipeline")
    return jsonify(_normalize_pipeline(data)), code


@app.route("/api/incidents")
def api_incidents():
    data, code = _proxy_get(f"{ORCHESTRATOR_URL}/incidents")
    return jsonify(data), code


@app.route("/api/rca", methods=["POST"])
def api_rca():
    data, code = _proxy_post(f"{ORCHESTRATOR_URL}/rca", request.get_json(silent=True))
    return jsonify(data), code


@app.route("/api/simulate", methods=["POST"])
def api_simulate():
    data, code = _proxy_post(f"{ORCHESTRATOR_URL}/simulate", request.get_json(silent=True))
    return jsonify(_normalize_simulation(data)), code


# ── Chaos proxies ────────────────────────────────────────────────────

@app.route("/api/chaos/pod-kill", methods=["POST"])
def chaos_pod_kill():
    data, code = _proxy_post(f"{CHAOS_URL}/inject/pod-kill", {"target_app": "backend"})
    return jsonify(data), code


@app.route("/api/chaos/latency", methods=["POST"])
def chaos_latency():
    data, code = _proxy_post(f"{BACKEND_URL}/chaos/config", {"latency_ms": 3000})
    return jsonify(data), code


@app.route("/api/chaos/errors", methods=["POST"])
def chaos_errors():
    data, code = _proxy_post(f"{BACKEND_URL}/chaos/config", {"error_rate": 0.5})
    return jsonify(data), code


@app.route("/api/chaos/stop", methods=["POST"])
def chaos_stop():
    data, code = _proxy_post(f"{BACKEND_URL}/chaos/config", {"latency_ms": 0, "error_rate": 0.0})
    return jsonify(data), code


# ── Prometheus proxies ───────────────────────────────────────────────

@app.route("/api/metrics/live")
def live_metrics():
    """Fetch latest metrics from Prometheus for the dashboard."""
    queries = {
        "error_rate": (
            'sum(rate(http_requests_total{job="kubernetes-pods",app="backend",'
            'endpoint!~"/metrics|/health|/chaos/config",status=~"5.."}[1m])) '
            '/ clamp_min(sum(rate(http_requests_total{job="kubernetes-pods",app="backend",'
            'endpoint!~"/metrics|/health|/chaos/config"}[1m])), 0.001)'
        ),
        "p95_latency": (
            'histogram_quantile(0.95, sum(rate(request_latency_seconds_bucket{'
            'job="kubernetes-pods",app="backend",endpoint!~"/metrics|/health|/chaos/config"}[1m])) by (le))'
        ),
        "request_rate": (
            'sum(rate(http_requests_total{job="kubernetes-pods",app="backend",'
            'endpoint!~"/metrics|/health|/chaos/config"}[1m]))'
        ),
    }
    results = {}
    for name, query in queries.items():
        try:
            r = requests.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": query}, timeout=3)
            data = r.json()
            if data.get("data", {}).get("result"):
                results[name] = float(data["data"]["result"][0]["value"][1])
            else:
                results[name] = 0.0
        except Exception:
            results[name] = None

    return jsonify(results)


@app.route("/health")
def health():
    return jsonify({"status": "healthy", "service": "dashboard"})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8085"))
    logger.info("Dashboard on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False)
