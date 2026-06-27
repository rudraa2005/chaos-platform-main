"""
Frontend Service — Web UI for the Microserver platform.
Calls the backend API and renders HTML pages.
"""

import os
import time
import logging
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, render_template, jsonify, request, redirect, url_for, Response
import requests
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from gemini_service import summarize_system_status, explain_incident, explain_learning

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("frontend")

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:5001")
ORCHESTRATOR_URL = os.getenv("ORCHESTRATOR_URL", "http://orchestrator-svc:8090")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus-svc:9090")
ANOMALY_DETECTOR_URL = os.getenv("ANOMALY_DETECTOR_URL", "http://anomaly-detector-svc:8080")
HEALER_URL = os.getenv("HEALER_URL", "http://healer-svc:8082")
CHAOS_INJECTOR_URL = os.getenv("CHAOS_INJECTOR_URL", "http://chaos-injector-svc:8081")
FRONTEND_UPSTREAM_URL = os.getenv("FRONTEND_UPSTREAM_URL", "").rstrip("/")
DEFAULT_UI = os.getenv("DEFAULT_UI", "new2").strip().lower()
LOCAL_ARC_FALLBACK = os.getenv("LOCAL_ARC_FALLBACK", "false").strip().lower() == "true"
NEW2_HTML_PATH = Path(__file__).with_name("new2.html")
PROM_NAMESPACE = os.getenv("NAMESPACE", "chaos-demo")
BACKEND_MEMORY_LIMIT_MB = float(os.getenv("BACKEND_MEMORY_LIMIT_MB", "256"))
BACKEND_CPU_LIMIT_CORES = max(float(os.getenv("BACKEND_CPU_LIMIT_CORES", "0.3")), 0.01)
PROM_QUERY_WINDOW = os.getenv("PROM_QUERY_WINDOW", "12s")
PROM_CPU_WINDOW = os.getenv("PROM_CPU_WINDOW", PROM_QUERY_WINDOW)
PROM_HISTORY_STEP = os.getenv("PROM_HISTORY_STEP", "3s")
PROM_HISTORY_RANGE_SECONDS = int(os.getenv("PROM_HISTORY_RANGE_SECONDS", "180"))

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
REQUEST_COUNT = Counter(
    "frontend_http_requests_total",
    "Total frontend HTTP requests",
    ["method", "endpoint", "status"]
)
REQUEST_LATENCY = Histogram(
    "frontend_request_latency_seconds",
    "Frontend request latency",
    ["endpoint"]
)
BACKEND_CALL_COUNT = Counter(
    "frontend_backend_calls_total",
    "Total calls from frontend to backend",
    ["endpoint", "status"]
)

SERVICE_AVAILABILITY_CACHE: dict[str, tuple[float, bool]] = {}
SERVICE_AVAILABILITY_TTL_SECONDS = 5.0
LOCAL_METRIC_HISTORY: deque[dict] = deque(maxlen=120)
LOCAL_CHAOS_HISTORY: deque[dict] = deque(maxlen=40)
LOCAL_INCIDENTS: deque[dict] = deque(maxlen=40)
LOCAL_ACTIVE_FAULT: dict | None = None

LOCAL_ENSEMBLE_WEIGHTS = {
    "isolation_forest": 0.42,
    "lstm": 0.33,
    "zscore": 0.25,
}
LOCAL_OPTIMIZER_WEIGHTS = {
    "time": 0.38,
    "cost": 0.16,
    "risk": 0.28,
    "sla": 0.18,
}
LOCAL_FAULT_PROFILES = {
    "cpu": {
        "duration_seconds": 12,
        "error_rate": 0.010,
        "p95_latency_ms": 260.0,
        "avg_latency_ms": 145.0,
        "request_rate": 2.4,
        "pod_count": 1.0,
        "raw_pod_count": 1.0,
        "cpu_pct": 86.0,
        "memory_mb": 152.0,
        "backend_status": "healthy",
    },
    "latency": {
        "duration_seconds": 12,
        "error_rate": 0.006,
        "p95_latency_ms": 780.0,
        "avg_latency_ms": 520.0,
        "request_rate": 1.8,
        "pod_count": 1.0,
        "raw_pod_count": 1.0,
        "cpu_pct": 42.0,
        "memory_mb": 118.0,
        "backend_status": "healthy",
    },
    "kill-pod": {
        "duration_seconds": 14,
        "error_rate": 0.46,
        "p95_latency_ms": 1800.0,
        "avg_latency_ms": 920.0,
        "request_rate": 0.25,
        "pod_count": 0.0,
        "raw_pod_count": 0.0,
        "cpu_pct": 4.0,
        "memory_mb": 18.0,
        "backend_status": "unhealthy",
    },
    "cascade": {
        "duration_seconds": 14,
        "error_rate": 0.33,
        "p95_latency_ms": 980.0,
        "avg_latency_ms": 640.0,
        "request_rate": 1.1,
        "pod_count": 1.0,
        "raw_pod_count": 1.0,
        "cpu_pct": 72.0,
        "memory_mb": 166.0,
        "backend_status": "degraded",
    },
}
LOCAL_ACTION_LIBRARY = {
    "cpu": [
        ("scale_up", 0.128, 12.0, 2.0, 0.22, "LOW"),
        ("rolling_restart", 0.196, 16.0, 3.0, 0.35, "LOW"),
        ("throttle", 0.244, 8.0, 1.0, 0.48, "HIGH"),
    ],
    "latency": [
        ("rolling_restart", 0.114, 9.0, 2.0, 0.18, "LOW"),
        ("reroute_traffic", 0.162, 7.0, 3.0, 0.24, "LOW"),
        ("observe", 0.337, 25.0, 0.0, 0.62, "HIGH"),
    ],
    "kill-pod": [
        ("restart_service", 0.102, 11.0, 2.0, 0.14, "LOW"),
        ("scale_up", 0.151, 14.0, 3.0, 0.22, "LOW"),
        ("observe", 0.412, 40.0, 0.0, 0.88, "HIGH"),
    ],
    "cascade": [
        ("rolling_restart", 0.097, 12.0, 4.0, 0.32, "HIGH"),
        ("restart_dependency", 0.141, 15.0, 4.0, 0.35, "HIGH"),
        ("scale_up", 0.208, 18.0, 3.0, 0.29, "LOW"),
    ],
    "normal": [
        ("observe", 0.020, 0.0, 0.0, 0.05, "LOW"),
        ("do_nothing", 0.025, 0.0, 0.0, 0.05, "LOW"),
    ],
}

# ---------------------------------------------------------------------------
# Helper — call backend with error handling
# ---------------------------------------------------------------------------
def call_backend(method, path, json_body=None, timeout=10):
    """Make an HTTP request to the backend service."""
    url = f"{BACKEND_URL}{path}"
    try:
        if method == "GET":
            resp = requests.get(url, timeout=timeout)
        elif method == "POST":
            resp = requests.post(url, json=json_body, timeout=timeout)
        else:
            return None, "unsupported method"

        BACKEND_CALL_COUNT.labels(endpoint=path, status=str(resp.status_code)).inc()
        return resp, None
    except requests.exceptions.Timeout:
        BACKEND_CALL_COUNT.labels(endpoint=path, status="timeout").inc()
        return None, "Backend request timed out"
    except requests.exceptions.ConnectionError:
        BACKEND_CALL_COUNT.labels(endpoint=path, status="connection_error").inc()
        return None, "Cannot connect to backend"
    except Exception as e:
        BACKEND_CALL_COUNT.labels(endpoint=path, status="error").inc()
        return None, str(e)


def call_orchestrator(method, path, json_body=None, timeout=15):
    """Proxy requests to the ARC++ orchestrator API."""
    url = f"{ORCHESTRATOR_URL}{path}"
    try:
        if method == "GET":
            resp = requests.get(url, timeout=timeout)
        elif method == "POST":
            resp = requests.post(url, json=json_body, timeout=timeout)
        else:
            return None, "unsupported method"
        return resp, None
    except Exception as e:
        return None, str(e)


def call_chaos_injector(method, path, json_body=None, timeout=20):
    """Proxy requests to the chaos injector service."""
    url = f"{CHAOS_INJECTOR_URL}{path}"
    try:
        if method == "GET":
            resp = requests.get(url, timeout=timeout)
        elif method == "POST":
            resp = requests.post(url, json=json_body, timeout=timeout)
        else:
            return None, "unsupported method"
        return resp, None
    except Exception as e:
        return None, str(e)


def call_frontend_upstream(method, path, json_body=None, timeout=20):
    """Reuse the running cluster frontend as an upstream data source for demos."""
    if not FRONTEND_UPSTREAM_URL:
        return None, "frontend upstream not configured"
    url = f"{FRONTEND_UPSTREAM_URL}{path}"
    try:
        if method == "GET":
            resp = requests.get(url, timeout=timeout)
        elif method == "POST":
            resp = requests.post(url, json=json_body, timeout=timeout)
        else:
            return None, "unsupported method"
        return resp, None
    except Exception as e:
        return None, str(e)


def _cached_service_available(cache_key: str, checker) -> bool:
    now = time.time()
    cached = SERVICE_AVAILABILITY_CACHE.get(cache_key)
    if cached and now - cached[0] < SERVICE_AVAILABILITY_TTL_SECONDS:
        return cached[1]
    try:
        available = bool(checker())
    except Exception:
        available = False
    SERVICE_AVAILABILITY_CACHE[cache_key] = (now, available)
    return available


def orchestrator_available() -> bool:
    if FRONTEND_UPSTREAM_URL or LOCAL_ARC_FALLBACK:
        return False
    return _cached_service_available(
        "orchestrator",
        lambda: bool((resp := call_orchestrator("GET", "/health", timeout=1.2)[0]) is not None and resp.ok),
    )


def chaos_injector_available() -> bool:
    if FRONTEND_UPSTREAM_URL or LOCAL_ARC_FALLBACK:
        return False
    return _cached_service_available(
        "chaos_injector",
        lambda: bool((resp := call_chaos_injector("GET", "/health", timeout=1.2)[0]) is not None and resp.ok),
    )


def prometheus_available() -> bool:
    if FRONTEND_UPSTREAM_URL or LOCAL_ARC_FALLBACK:
        return False

    def _checker() -> bool:
        resp = requests.get(f"{PROMETHEUS_URL}/-/healthy", timeout=1.2)
        return resp.ok

    return _cached_service_available("prometheus", _checker)


def _utc_iso() -> str:
    return datetime.utcnow().isoformat()


def _backend_health_payload() -> dict:
    resp, _err = call_backend("GET", "/health", timeout=3)
    return resp.json() if resp is not None and resp.ok else {}


def _backend_chaos_payload() -> dict:
    resp, _err = call_backend("GET", "/chaos/config", timeout=3)
    return resp.json() if resp is not None and resp.ok else {}


def _reset_backend_chaos() -> None:
    call_backend(
        "POST",
        "/chaos/config",
        {
            "simulate_latency": False,
            "simulate_errors": False,
            "error_rate": 0.0,
            "latency_ms": 0,
        },
        timeout=5,
    )


def _fault_to_failure_type(kind: str) -> str:
    return {
        "cpu": "resource_issue",
        "latency": "network_issue",
        "kill-pod": "deployment_failure",
        "cascade": "cascading_failure",
    }.get(kind, "unknown")


def _fault_to_best_action(kind: str) -> str:
    return {
        "cpu": "scale_up",
        "latency": "rolling_restart",
        "kill-pod": "restart_service",
        "cascade": "rolling_restart",
    }.get(kind, "observe")


def _current_active_fault() -> dict | None:
    global LOCAL_ACTIVE_FAULT
    if LOCAL_ACTIVE_FAULT and time.time() >= LOCAL_ACTIVE_FAULT["expires_at"]:
        _clear_local_fault(mark_recovered=True, reason="expired")
    return LOCAL_ACTIVE_FAULT


def _clear_local_fault(mark_recovered: bool = True, reason: str = "cleared") -> None:
    global LOCAL_ACTIVE_FAULT
    fault = LOCAL_ACTIVE_FAULT
    if not fault:
        _reset_backend_chaos()
        return

    _reset_backend_chaos()
    duration_ms = int(max(0.0, (time.time() - fault["started_at"]) * 1000.0))
    for incident in LOCAL_INCIDENTS:
        if incident.get("id") != fault.get("incident_id"):
            continue
        incident["pending"] = False
        incident["success"] = bool(mark_recovered)
        incident["recovery_time"] = duration_ms
        incident["recovery_time_seconds"] = round(duration_ms / 1000.0, 2)
        incident["resolved_at"] = _utc_iso()
        incident["resolution_reason"] = reason
        break

    LOCAL_CHAOS_HISTORY.appendleft(
        {
            "kind": fault["kind"],
            "status": "recovered" if mark_recovered else "stopped",
            "started_at": datetime.utcfromtimestamp(fault["started_at"]).isoformat(),
            "resolved_at": _utc_iso(),
            "duration_seconds": round(duration_ms / 1000.0, 2),
            "mode": "local-compose",
        }
    )
    LOCAL_ACTIVE_FAULT = None


def _start_local_fault(kind: str, duration_seconds: int | None = None) -> tuple[list[dict], dict]:
    global LOCAL_ACTIVE_FAULT
    _clear_local_fault(mark_recovered=False, reason="replaced")
    profile = LOCAL_FAULT_PROFILES[kind]
    duration_seconds = duration_seconds or int(profile["duration_seconds"])
    now = time.time()
    incident_id = int(now * 1000)
    LOCAL_ACTIVE_FAULT = {
        "id": incident_id,
        "incident_id": incident_id,
        "kind": kind,
        "started_at": now,
        "expires_at": now + duration_seconds,
    }
    LOCAL_INCIDENTS.appendleft(
        {
            "id": incident_id,
            "timestamp": _utc_iso(),
            "started_at": now,
            "anomaly_type": _fault_to_failure_type(kind),
            "failure_type": _fault_to_failure_type(kind),
            "action_taken": _fault_to_best_action(kind),
            "success": False,
            "pending": True,
            "recovery_time": 0,
            "recovery_time_seconds": 0.0,
            "root_cause": "backend",
            "mode": "local-compose",
        }
    )

    if kind == "latency":
        call_backend("POST", "/chaos/config", {"latency_ms": 700}, timeout=5)
    elif kind == "cascade":
        call_backend("POST", "/chaos/config", {"latency_ms": 450, "error_rate": 0.35}, timeout=5)

    LOCAL_CHAOS_HISTORY.appendleft(
        {
            "kind": kind,
            "status": "active",
            "started_at": _utc_iso(),
            "duration_seconds": duration_seconds,
            "mode": "local-compose",
        }
    )

    trigger_results = [
        {
            "name": kind,
            "endpoint": f"/local-chaos/{kind}",
            "http_status": 200,
            "result": {
                "status": "success",
                "target": "backend",
                "detail": "local compose fallback engaged",
                "duration_seconds": duration_seconds,
            },
        }
    ]
    return trigger_results, dict(LOCAL_ACTIVE_FAULT)


def _record_local_metrics(metrics: dict) -> None:
    snapshot = {
        "ts": time.time(),
        "error_rate_pct": float(metrics.get("error_rate", 0.0)) * 100.0,
        "latency_ms": float(metrics.get("p95_latency_ms", 0.0)),
        "cpu_pct": float(metrics.get("cpu_pct", 0.0)),
        "memory_pct": float(metrics.get("memory_pct", 0.0)),
    }
    if LOCAL_METRIC_HISTORY and snapshot["ts"] - LOCAL_METRIC_HISTORY[0]["ts"] < 1.5:
        LOCAL_METRIC_HISTORY[0] = snapshot
    else:
        LOCAL_METRIC_HISTORY.appendleft(snapshot)


def _local_learning_stats() -> dict:
    total_incidents = len(LOCAL_INCIDENTS)
    successful_recoveries = 0
    failed_recoveries = 0
    action_effectiveness: dict[str, dict[str, int]] = {}

    for incident in LOCAL_INCIDENTS:
        action = str(incident.get("action_taken") or "observe")
        bucket = action_effectiveness.setdefault(action, {"success": 0, "total": 0})
        if incident.get("pending"):
            continue
        bucket["total"] += 1
        if incident.get("success"):
            bucket["success"] += 1
            successful_recoveries += 1
        else:
            failed_recoveries += 1

    return {
        "total_incidents": total_incidents,
        "successful_recoveries": successful_recoveries,
        "failed_recoveries": failed_recoveries,
        "action_effectiveness": action_effectiveness,
    }


def _local_adaptation_snapshot() -> dict:
    stats = _local_learning_stats()
    completed = max(1, stats["successful_recoveries"] + stats["failed_recoveries"])
    success_rate = stats["successful_recoveries"] / completed if completed else 0.0
    return {
        "reward_signal": round(min(0.95, 0.35 + success_rate * 0.4), 3) if stats["successful_recoveries"] else 0.0,
        "penalty_signal": round(min(0.75, stats["failed_recoveries"] * 0.18), 3),
        "success_rate": round(success_rate, 3),
        "sim_refinement": round(min(0.9, stats["total_incidents"] * 0.08), 3),
        "weight_delta": {
            "time": -0.03 if stats["successful_recoveries"] else 0.0,
            "risk": 0.02 if stats["failed_recoveries"] else -0.01,
            "sla": 0.01,
        },
        "optimizer_weights": dict(LOCAL_OPTIMIZER_WEIGHTS),
    }


def _local_status_payload() -> dict:
    active_fault = _current_active_fault()
    model_phase = "local-chaos-active" if active_fault else "local-compose-ready"
    stats = _local_learning_stats()
    adaptation = _local_adaptation_snapshot()
    return {
        "status": "running",
        "mode": "local-compose",
        "dry_run": True,
        "demo_mode": True,
        "demo_ml_mode": True,
        "demo_execution_mode": True,
        "model": {
            "phase": model_phase,
            "is_trained": True,
            "baseline_samples": max(20, len(LOCAL_METRIC_HISTORY)),
            "ensemble_weights": dict(LOCAL_ENSEMBLE_WEIGHTS),
        },
        "ml_ready": True,
        "learning_memory": stats,
        "learning_feedback": {
            "confidence_signal": round(0.72 + (0.05 if active_fault else 0.12), 3),
            "optimizer_weights": dict(LOCAL_OPTIMIZER_WEIGHTS),
            "simulation_corrections": {"latency_bias": 0.08, "cpu_bias": 0.05},
            "action_biases": {"rolling_restart": 0.14, "scale_up": 0.11},
            "adaptation": adaptation,
        },
        "decision_rules": 4,
        "k8s_connected": False,
        "failsafe": {
            "circuit_open": False,
            "consecutive_failures": 0,
            "actions_this_hour": stats["total_incidents"],
        },
        "features": {
            "controlled_execution": True,
            "robust_detection": True,
            "smart_decision": True,
            "learning_memory": True,
            "dry_run": True,
        },
        "constraints": {
            "max_replicas": 3,
            "latency_sla_ms": 400,
            "error_rate_sla": 0.05,
        },
        "prometheus_reachable": prometheus_available(),
        "pipeline_events": len(LOCAL_CHAOS_HISTORY),
    }


def _local_incidents_payload(limit: int = 20) -> dict:
    stats = _local_learning_stats()
    incidents = []
    recent_actions = []
    for incident in list(LOCAL_INCIDENTS)[:limit]:
        incidents.append(
            {
                "timestamp": incident.get("timestamp", _utc_iso()),
                "anomaly_type": incident.get("anomaly_type", "unknown"),
                "action_taken": incident.get("action_taken", "observe"),
                "success": incident.get("success", False),
                "recovery_time_seconds": incident.get("recovery_time_seconds", 0.0),
                "root_cause": incident.get("root_cause", "backend"),
                "pending": incident.get("pending", False),
            }
        )
        recent_actions.append(
            {
                "action_taken": incident.get("action_taken", "observe"),
                "success": incident.get("success", False),
                "pending_recovery": incident.get("pending", False),
                "recovery_time": incident.get("recovery_time", 0),
                "failure_type": incident.get("failure_type", "unknown"),
            }
        )
    return {
        "incidents": incidents,
        "recent_actions": recent_actions,
        "stats": stats,
    }


def render_new2_html() -> str:
    """Serve the standalone ARC++ frontend with same-origin API wiring."""
    html = NEW2_HTML_PATH.read_text(encoding="utf-8", errors="replace")
    injected = (
        "<script>"
        "window.ARC_API_BASE = window.location.origin;"
        "localStorage.setItem('arc_api_base', window.location.origin);"
        "</script>"
    )
    if "</head>" in html:
        html = html.replace("</head>", injected + "\n</head>", 1)
    else:
        html = injected + html
    return html


def query_prometheus(query: str, default=0.0):
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": query},
            timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("data", {}).get("result", [])
        if not results:
            return default
        return float(results[0]["value"][1])
    except Exception:
        return default


def query_prometheus_range(query: str, step: str = "30s", default=None):
    if default is None:
        default = []
    try:
        resp = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query_range",
            params={
                "query": query,
                "start": int(datetime.utcnow().timestamp()) - PROM_HISTORY_RANGE_SECONDS,
                "end": int(datetime.utcnow().timestamp()),
                "step": step,
            },
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        results = data.get("data", {}).get("result", [])
        if not results:
            return default
        return [float(point[1]) for point in results[0].get("values", [])]
    except Exception:
        return default


def cpu_percent_from_cores(cpu_cores: float) -> float:
    """Normalize raw CPU cores against the backend CPU limit."""
    if BACKEND_CPU_LIMIT_CORES <= 0:
        return 0.0
    return max(0.0, min(100.0, (cpu_cores / BACKEND_CPU_LIMIT_CORES) * 100.0))


def _local_base_metrics(include_health: bool = True) -> dict:
    active_fault = _current_active_fault()
    health = _backend_health_payload() if include_health else {}
    database_status = ((health.get("checks") or {}).get("database")) or "up"
    backend_status = health.get("status", "healthy")
    metrics = {
        "error_rate": 0.002,
        "p95_latency_ms": 42.0,
        "avg_latency_ms": 21.0,
        "request_rate": 3.4,
        "raw_pod_count": 1.0,
        "pod_count": 1.0,
        "cpu_pct": 27.0,
        "memory_mb": 96.0,
        "backend_status": backend_status,
        "database_status": database_status,
    }

    if backend_status != "healthy":
        metrics.update(
            {
                "error_rate": 0.45,
                "p95_latency_ms": 1750.0,
                "avg_latency_ms": 880.0,
                "request_rate": 0.2,
                "raw_pod_count": 0.0,
                "pod_count": 0.0,
                "cpu_pct": 6.0,
                "memory_mb": 22.0,
                "backend_status": "unhealthy",
            }
        )

    chaos = _backend_chaos_payload() if include_health else {}
    if not active_fault:
        if chaos.get("simulate_errors"):
            metrics.update({"error_rate": max(metrics["error_rate"], float(chaos.get("error_rate", 0.35) or 0.35))})
        if chaos.get("simulate_latency"):
            metrics.update({"p95_latency_ms": max(metrics["p95_latency_ms"], 700.0), "avg_latency_ms": max(metrics["avg_latency_ms"], 420.0)})

    if active_fault:
        profile = LOCAL_FAULT_PROFILES.get(active_fault["kind"], {})
        metrics.update({key: value for key, value in profile.items() if key != "duration_seconds"})

    metrics["memory_pct"] = min(100.0, (float(metrics["memory_mb"]) / BACKEND_MEMORY_LIMIT_MB) * 100.0) if BACKEND_MEMORY_LIMIT_MB else 0.0
    metrics["cpu_cores"] = round(BACKEND_CPU_LIMIT_CORES * (float(metrics["cpu_pct"]) / 100.0), 4)
    _record_local_metrics(metrics)
    return metrics


def _local_metric_history_payload() -> dict:
    if not LOCAL_METRIC_HISTORY:
        _record_local_metrics(_local_base_metrics(include_health=False))
    samples = list(reversed(LOCAL_METRIC_HISTORY))
    if len(samples) < 6 and samples:
        samples = [samples[0]] * (6 - len(samples)) + samples
    return {
        "error_rate_pct": [float(sample.get("error_rate_pct", 0.0)) for sample in samples],
        "latency_ms": [float(sample.get("latency_ms", 0.0)) for sample in samples],
        "cpu_pct": [float(sample.get("cpu_pct", 0.0)) for sample in samples],
        "memory_pct": [float(sample.get("memory_pct", 0.0)) for sample in samples],
    }


def _local_component_cards() -> list[dict]:
    metrics = _local_base_metrics(include_health=True)
    active_fault = _current_active_fault()
    backend_running = metrics["pod_count"] >= 1 and str(metrics["backend_status"]).lower() != "unhealthy"
    return [
        {"name": "Frontend", "app": "frontend", "status": "Running", "pods": 1, "cpu_pct": 14.0, "memory_mb": 82.0},
        {
            "name": "Backend",
            "app": "backend",
            "status": "Running" if backend_running else "Unavailable",
            "pods": int(metrics["pod_count"]),
            "cpu_pct": metrics["cpu_pct"],
            "memory_mb": metrics["memory_mb"],
        },
        {
            "name": "Orchestrator",
            "app": "orchestrator",
            "status": "Running",
            "pods": 1,
            "cpu_pct": 18.0 if active_fault else 10.0,
            "memory_mb": 126.0,
        },
        {
            "name": "Anomaly Detector",
            "app": "anomaly-detector",
            "status": "Running",
            "pods": 1,
            "cpu_pct": 11.0 if active_fault else 6.0,
            "memory_mb": 94.0,
        },
        {
            "name": "Healer",
            "app": "healer",
            "status": "Running",
            "pods": 1,
            "cpu_pct": 12.0 if active_fault else 5.0,
            "memory_mb": 88.0,
        },
        {
            "name": "Chaos Injector",
            "app": "chaos-injector",
            "status": "Running",
            "pods": 1,
            "cpu_pct": 22.0 if active_fault else 4.0,
            "memory_mb": 74.0,
        },
    ]


def _metrics_from_predict_request(body: dict) -> dict | None:
    payload = body.get("metrics")
    if isinstance(payload, list) and len(payload) >= 7:
        memory_mb = float(payload[5])
        pod_count = float(payload[3])
        metrics = {
            "error_rate": float(payload[0]),
            "p95_latency_ms": float(payload[1]) * 1000.0,
            "request_rate": float(payload[2]),
            "pod_count": pod_count,
            "raw_pod_count": pod_count,
            "cpu_pct": float(payload[4]) * 100.0,
            "memory_mb": memory_mb,
            "memory_pct": min(100.0, (memory_mb / BACKEND_MEMORY_LIMIT_MB) * 100.0) if BACKEND_MEMORY_LIMIT_MB else 0.0,
            "avg_latency_ms": float(payload[6]) * 1000.0,
            "backend_status": "healthy" if pod_count >= 1 else "unhealthy",
            "database_status": "up",
        }
        metrics["cpu_cores"] = round(BACKEND_CPU_LIMIT_CORES * (metrics["cpu_pct"] / 100.0), 4)
        return metrics
    if isinstance(payload, dict):
        return payload
    return None


def _infer_fault_kind(metrics: dict) -> str:
    active_fault = _current_active_fault()
    if active_fault:
        return active_fault["kind"]
    if float(metrics.get("pod_count", 1.0)) < 1.0 or str(metrics.get("backend_status", "")).lower() == "unhealthy":
        return "kill-pod"
    if float(metrics.get("error_rate", 0.0)) >= 0.12 and float(metrics.get("p95_latency_ms", 0.0)) >= 500.0:
        return "cascade"
    if float(metrics.get("cpu_pct", 0.0)) >= 70.0:
        return "cpu"
    if float(metrics.get("p95_latency_ms", 0.0)) >= 350.0:
        return "latency"
    return "normal"


def _local_prediction_payload(metrics: dict) -> dict:
    kind = _infer_fault_kind(metrics)
    anomaly = kind != "normal" or float(metrics.get("error_rate", 0.0)) >= 0.02
    severity = "normal"
    if anomaly:
        severity = "critical" if kind in {"kill-pod", "cascade"} or float(metrics.get("error_rate", 0.0)) >= 0.2 else "warning"
    failure_type = _fault_to_failure_type(kind) if anomaly else "none"
    best_action = _fault_to_best_action(kind) if anomaly else "observe"
    ranked = LOCAL_ACTION_LIBRARY.get(kind, LOCAL_ACTION_LIBRARY["normal"])
    ml_pressure = max(
        float(metrics.get("error_rate", 0.0)) * 4.0,
        float(metrics.get("p95_latency_ms", 0.0)) / 1200.0,
        float(metrics.get("cpu_pct", 0.0)) / 100.0,
        1.0 - min(1.0, float(metrics.get("pod_count", 1.0))),
    )
    score = round(-(0.35 + min(0.55, ml_pressure / 2.0)), 3) if anomaly else round(0.18 + min(0.2, ml_pressure / 4.0), 3)
    confidence = round(0.88 if severity == "critical" else (0.76 if anomaly else 0.21), 3)
    sub_score = round(min(0.98, max(0.08, abs(score) + 0.07)), 3)
    recover_ms = int((LOCAL_FAULT_PROFILES.get(kind, {}).get("duration_seconds", 0) or 0) * 1000)

    payload = {
        "anomaly": anomaly,
        "severity": severity,
        "failure_type": failure_type,
        "root_cause": "backend",
        "best_action": best_action,
        "confidence": confidence,
        "actions": [name for name, *_rest in ranked],
        "timing": {
            "time_to_detect_ms": 180.0 if anomaly else 95.0,
            "time_to_decide_ms": 410.0 if anomaly else 140.0,
            "time_to_recover_ms": recover_ms,
        },
        "trace": {
            "ml": {
                "score": score,
                "model_used": "local-ensemble",
                "sub_scores": {
                    "isolation_forest": sub_score,
                    "lstm": round(max(0.05, sub_score - 0.08), 3),
                    "zscore": round(max(0.05, sub_score - 0.04), 3),
                },
                "reasons": [
                    "local compose telemetry exceeded thresholds" if anomaly else "local compose telemetry is within thresholds",
                ],
            },
            "failure": {
                "failure_type": failure_type,
                "root_cause_service": "backend",
                "affected_services": ["backend"] if anomaly else [],
                "explanation": (
                    f"Detected {_fault_to_failure_type(kind).replace('_', ' ')} in local compose mode."
                    if anomaly
                    else "No active failure detected in local compose mode."
                ),
            },
            "optimizer": {
                "best_action": best_action,
                "weights": dict(LOCAL_OPTIMIZER_WEIGHTS),
                "ranked_actions": [{"action": name, "score": score_value} for name, score_value, *_rest in ranked],
            },
            "simulation": [
                {
                    "action": {"action_type": name},
                    "predicted_recovery_time": recovery_seconds,
                    "predicted_cost": predicted_cost,
                    "predicted_risk": predicted_risk,
                    "sla_impact": sla_impact,
                }
                for name, _score_value, recovery_seconds, predicted_cost, predicted_risk, sla_impact in ranked
            ],
            "learning": {
                "adaptation": _local_adaptation_snapshot(),
            },
        },
    }

    if anomaly:
        payload["execution"] = {
            "status": "executed",
            "executor": best_action,
            "type": "local-compose",
        }

    active_fault = _current_active_fault()
    if active_fault:
        for incident in LOCAL_INCIDENTS:
            if incident.get("id") != active_fault.get("incident_id"):
                continue
            incident["action_taken"] = best_action
            incident["anomaly_type"] = failure_type
            incident["failure_type"] = failure_type
            incident["root_cause"] = payload["root_cause"]
            break

    return payload


def get_live_backend_metrics(include_health: bool = True) -> dict:
    app_filter = 'job="kubernetes-pods",namespace="%s",app="backend",endpoint!~"/metrics|/health|/chaos/config"' % PROM_NAMESPACE
    if not prometheus_available():
        return _local_base_metrics(include_health=include_health)

    error_rate = query_prometheus(
        f'sum(rate(http_errors_total{{{app_filter}}}[{PROM_QUERY_WINDOW}])) / clamp_min(sum(rate(http_requests_total{{{app_filter}}}[{PROM_QUERY_WINDOW}])), 0.001)',
        0.0,
    )
    p95_latency = query_prometheus(
        f'histogram_quantile(0.95, sum(rate(request_latency_seconds_bucket{{{app_filter}}}[{PROM_QUERY_WINDOW}])) by (le))',
        0.0,
    )
    avg_latency = query_prometheus(
        f'sum(rate(request_latency_seconds_sum{{{app_filter}}}[{PROM_QUERY_WINDOW}])) / clamp_min(sum(rate(request_latency_seconds_count{{{app_filter}}}[{PROM_QUERY_WINDOW}])), 0.001)',
        0.0,
    )
    request_rate = query_prometheus(f'sum(rate(http_requests_total{{{app_filter}}}[{PROM_QUERY_WINDOW}]))', 0.0)
    pod_count = query_prometheus(f'count(up{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}} == 1)', 0.0)
    cpu_rate = query_prometheus(
        f'sum(container_cpu_usage_cores{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) '
        f'or sum(rate(process_cpu_seconds_total{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}[{PROM_CPU_WINDOW}]))',
        0.0,
    )
    memory_mb = query_prometheus(
        f'sum(container_memory_usage_mb{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) '
        f'or (sum(process_resident_memory_bytes{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) / 1024 / 1024)',
        0.0,
    )
    memory_pct = min(100.0, (memory_mb / BACKEND_MEMORY_LIMIT_MB) * 100.0) if BACKEND_MEMORY_LIMIT_MB else 0.0
    cpu_pct = cpu_percent_from_cores(cpu_rate)
    backend_health = {}
    database_status = "unknown"
    if include_health:
        backend_health_resp, _ = call_backend("GET", "/health", timeout=5)
        backend_health = backend_health_resp.json() if backend_health_resp and backend_health_resp.ok else {}
        database_status = ((backend_health.get("checks") or {}).get("database")) or "unknown"
    backend_status = backend_health.get("status", "unknown" if include_health else "healthy")
    if include_health and backend_status != "healthy" and request_rate <= 0.1:
        pod_count = 0.0

    return {
        "error_rate": error_rate,
        "p95_latency_ms": p95_latency * 1000.0,
        "avg_latency_ms": avg_latency * 1000.0,
        "request_rate": request_rate,
        "raw_pod_count": query_prometheus(f'count(up{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}} == 1)', 0.0),
        "pod_count": pod_count,
        "cpu_cores": cpu_rate,
        "cpu_pct": cpu_pct,
        "memory_mb": memory_mb,
        "memory_pct": memory_pct,
        "backend_status": backend_status,
        "database_status": database_status,
    }


def get_component_cards() -> list[dict]:
    components = [
        ("frontend", "Frontend", "http://127.0.0.1:5000/health"),
        ("backend", "Backend", f"{BACKEND_URL}/health"),
        ("orchestrator", "Orchestrator", f"{ORCHESTRATOR_URL}/health"),
        ("anomaly-detector", "Anomaly Detector", f"{ANOMALY_DETECTOR_URL}/health"),
        ("healer", "Healer", f"{HEALER_URL}/health"),
        ("chaos-injector", "Chaos Injector", f"{CHAOS_INJECTOR_URL}/health"),
    ]
    cards = []
    for app_name, label, health_url in components:
        try:
            if app_name == "frontend":
                reachable = True
            else:
                health_resp = requests.get(health_url, timeout=3)
                reachable = health_resp.ok
        except Exception:
            reachable = False
        cpu_rate = query_prometheus(
            f'sum(rate(process_cpu_seconds_total{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="{app_name}"}}[{PROM_CPU_WINDOW}]))',
            0.0,
        )
        memory_mb = query_prometheus(
            f'sum(process_resident_memory_bytes{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="{app_name}"}}) / 1024 / 1024',
            0.0,
        )
        pod_count = query_prometheus(
            f'count(up{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="{app_name}"}} == 1)',
            0.0,
        )
        cpu_pct = cpu_percent_from_cores(cpu_rate) if app_name == "backend" else max(0.0, min(100.0, cpu_rate * 100.0))
        cards.append(
            {
                "name": label,
                "app": app_name,
                "status": "Running" if reachable else "Unavailable",
                "pods": int(pod_count),
                "cpu_pct": cpu_pct,
                "memory_mb": memory_mb,
            }
        )
    return cards


def get_metric_history() -> dict:
    if not prometheus_available():
        return _local_metric_history_payload()

    app_filter = 'job="kubernetes-pods",namespace="%s",app="backend",endpoint!~"/metrics|/health|/chaos/config"' % PROM_NAMESPACE
    error_rate = query_prometheus_range(
        f'sum(rate(http_errors_total{{{app_filter}}}[{PROM_QUERY_WINDOW}])) / clamp_min(sum(rate(http_requests_total{{{app_filter}}}[{PROM_QUERY_WINDOW}])), 0.001)',
        step=PROM_HISTORY_STEP,
    )
    latency_ms = [value * 1000.0 for value in query_prometheus_range(
        f'histogram_quantile(0.95, sum(rate(request_latency_seconds_bucket{{{app_filter}}}[{PROM_QUERY_WINDOW}])) by (le))',
        step=PROM_HISTORY_STEP,
    )]
    cpu_pct = [cpu_percent_from_cores(value) for value in query_prometheus_range(
        f'sum(container_cpu_usage_cores{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) '
        f'or sum(rate(process_cpu_seconds_total{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}[{PROM_CPU_WINDOW}]))',
        step=PROM_HISTORY_STEP,
    )]
    memory_pct = [
        min(100.0, (value / BACKEND_MEMORY_LIMIT_MB) * 100.0) if BACKEND_MEMORY_LIMIT_MB else 0.0
        for value in query_prometheus_range(
            f'sum(container_memory_usage_mb{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) '
            f'or (sum(process_resident_memory_bytes{{job="kubernetes-pods",namespace="{PROM_NAMESPACE}",app="backend"}}) / 1024 / 1024)',
            step=PROM_HISTORY_STEP,
        )
    ]
    return {
        "error_rate_pct": [value * 100.0 for value in error_rate],
        "latency_ms": latency_ms,
        "cpu_pct": cpu_pct,
        "memory_pct": memory_pct,
    }


def build_predict_payload(metrics: dict) -> dict:
    """Convert frontend live metrics into the orchestrator's 7-feature vector."""
    return {
        "metrics": [
            float(metrics.get("error_rate", 0.0)),
            float(metrics.get("p95_latency_ms", 0.0)) / 1000.0,
            float(metrics.get("request_rate", 0.0)),
            float(metrics.get("pod_count", 0.0)),
            float(metrics.get("cpu_pct", 0.0)) / 100.0,
            float(metrics.get("memory_mb", 0.0)),
            float(metrics.get("avg_latency_ms", 0.0)) / 1000.0,
        ]
    }


def warm_backend_traffic(request_count: int = 8, timeout: float = 4.0) -> dict:
    """
    Send a small burst of real backend traffic after chaos injection so
    Prometheus has request/error/latency samples to scrape.
    """
    summary = {"ok": 0, "errors": 0, "timeouts": 0}
    for _ in range(request_count):
        resp, err = call_backend("GET", "/data", timeout=timeout)
        if resp is not None and resp.ok:
            summary["ok"] += 1
        elif err and "timed out" in err.lower():
            summary["timeouts"] += 1
        else:
            summary["errors"] += 1
    return summary


def chaos_plan(kind: str) -> list[tuple[str, dict, int]]:
    """Return the real chaos injector calls for a given frontend button."""
    # Demo-friendly defaults: shorter bursts so judges see the full pipeline quickly
    plans = {
        "cpu": [
            ("/inject/cpu-stress", {"target_app": "backend", "duration_seconds": 10, "cpu_workers": 2}, 25),
        ],
        "latency": [
            (
                "/inject/network-latency",
                {"enable": True, "latency_ms_min": 350, "latency_ms_max": 800, "duration_seconds": 10},
                18,
            ),
        ],
        "kill-pod": [
            ("/inject/pod-kill", {"target_app": "backend"}, 20),
        ],
        "cascade": [
            (
                "/inject/network-latency",
                {"enable": True, "latency_ms_min": 300, "latency_ms_max": 700, "duration_seconds": 10},
                18,
            ),
            ("/inject/error-injection", {"enable": True, "error_rate": 0.45, "duration_seconds": 10}, 18),
        ],
    }
    return plans.get(kind, plans["latency"])

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    """Serve the configured default UI for this deployment."""
    if DEFAULT_UI in {"legacy", "classic", "inventory"}:
        return legacy()
    return Response(render_new2_html(), mimetype="text/html")


@app.route("/legacy")
def legacy():
    """Main dashboard page."""
    # Fetch backend health
    health_resp, health_err = call_backend("GET", "/health")
    health = health_resp.json() if health_resp and health_resp.ok else {"status": "unreachable", "error": health_err}

    # Fetch inventory data
    data_resp, data_err = call_backend("GET", "/data")
    items = data_resp.json().get("items", []) if data_resp and data_resp.ok else []
    data_error = data_err if data_err else (None if data_resp and data_resp.ok else "Backend returned error")

    # Fetch recent orders
    orders_resp, orders_err = call_backend("GET", "/orders")
    orders = orders_resp.json().get("orders", []) if orders_resp and orders_resp.ok else []

    # Fetch chaos config
    chaos_resp, _ = call_backend("GET", "/chaos/config")
    chaos = chaos_resp.json() if chaos_resp and chaos_resp.ok else {}

    REQUEST_COUNT.labels(method="GET", endpoint="/", status="200").inc()
    return render_template("index.html",
        health=health,
        items=items,
        orders=orders,
        chaos=chaos,
        data_error=data_error,
        backend_url=BACKEND_URL
    )


@app.route("/new2")
def new2():
    return Response(render_new2_html(), mimetype="text/html")


@app.route("/order", methods=["POST"])
def place_order():
    """Place an order via the backend."""
    item_name = request.form.get("item_name")
    quantity = int(request.form.get("quantity", 1))

    resp, err = call_backend("POST", "/orders", {"item_name": item_name, "quantity": quantity})
    # Redirect back to dashboard
    return redirect(url_for("index"))


@app.route("/chaos/toggle", methods=["POST"])
def toggle_chaos():
    """Toggle chaos settings on the backend."""
    action = request.form.get("action")
    if action == "latency_on":
        call_backend("POST", "/chaos/config", {"simulate_latency": True})
    elif action == "latency_off":
        call_backend("POST", "/chaos/config", {"simulate_latency": False})
    elif action == "errors_on":
        call_backend("POST", "/chaos/config", {"simulate_errors": True})
    elif action == "errors_off":
        call_backend("POST", "/chaos/config", {"simulate_errors": False})
    return redirect(url_for("index"))


@app.route("/health")
def health():
    """Frontend health check."""
    return jsonify({
        "status": "healthy",
        "service": "frontend",
        "timestamp": datetime.utcnow().isoformat()
    })


@app.route("/status", methods=["GET"])
def orchestrator_status():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", "/status", timeout=10)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    if not orchestrator_available():
        return jsonify(_local_status_payload())
    resp, err = call_orchestrator("GET", "/status", timeout=4)
    if resp is None:
        return jsonify(_local_status_payload())
    return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))


@app.route("/incidents", methods=["GET"])
def orchestrator_incidents():
    limit = request.args.get("limit")
    path = "/incidents"
    if limit:
        path = f"{path}?limit={limit}"
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", path, timeout=10)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    if not orchestrator_available():
        return jsonify(_local_incidents_payload(limit=int(limit or 20)))
    resp, err = call_orchestrator("GET", path, timeout=4)
    if resp is None:
        return jsonify(_local_incidents_payload(limit=int(limit or 20)))
    return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))


@app.route("/simulate", methods=["POST"])
def orchestrator_simulate():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("POST", "/simulate", request.get_json(silent=True) or {}, timeout=20)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    body = request.get_json(silent=True) or {}
    if not orchestrator_available():
        scenario = str(body.get("scenario", "high_latency")).strip().lower()
        scenario_metrics = {
            "high_latency": dict(_local_base_metrics(include_health=False), **LOCAL_FAULT_PROFILES["latency"]),
            "cpu_spike": dict(_local_base_metrics(include_health=False), **LOCAL_FAULT_PROFILES["cpu"]),
            "pod_failure": dict(_local_base_metrics(include_health=False), **LOCAL_FAULT_PROFILES["kill-pod"]),
            "normal": _local_base_metrics(include_health=False),
        }.get(scenario, dict(_local_base_metrics(include_health=False), **LOCAL_FAULT_PROFILES["latency"]))
        return jsonify({
            "scenario": scenario,
            "input_metrics": build_predict_payload(scenario_metrics)["metrics"],
            **_local_prediction_payload(scenario_metrics),
        })
    resp, err = call_orchestrator("POST", "/simulate", body, timeout=6)
    if resp is None:
        return jsonify({
            "scenario": str(body.get("scenario", "high_latency")).strip().lower(),
            **_local_prediction_payload(_local_base_metrics(include_health=False)),
        })
    return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))


@app.route("/predict", methods=["POST"])
def orchestrator_predict():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("POST", "/predict", request.get_json(silent=True) or {}, timeout=20)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    body = request.get_json(silent=True) or {}
    if not orchestrator_available():
        metrics = _metrics_from_predict_request(body) or _local_base_metrics(include_health=False)
        return jsonify(_local_prediction_payload(metrics))
    resp, err = call_orchestrator("POST", "/predict", body, timeout=6)
    if resp is None:
        metrics = _metrics_from_predict_request(body) or _local_base_metrics(include_health=False)
        return jsonify(_local_prediction_payload(metrics))
    return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))


@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


@app.route("/api/live-metrics", methods=["GET"])
def api_live_metrics():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", "/api/live-metrics", timeout=10)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    return jsonify(get_live_backend_metrics())


@app.route("/api/history", methods=["GET"])
def api_history():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", "/api/history", timeout=10)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    return jsonify(get_metric_history())


@app.route("/api/components", methods=["GET"])
def api_components():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", "/api/components", timeout=10)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    if not orchestrator_available():
        return jsonify({"components": _local_component_cards()})
    return jsonify({"components": get_component_cards()})


@app.route("/api/chaos/history", methods=["GET"])
def api_chaos_history():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("GET", "/api/chaos/history", timeout=15)
        if resp is None:
            return jsonify({"error": err, "events": []}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    if not chaos_injector_available():
        return jsonify({"events": list(LOCAL_CHAOS_HISTORY)})
    resp, err = call_chaos_injector("GET", "/history", timeout=4)
    if resp is None:
        return jsonify({"events": list(LOCAL_CHAOS_HISTORY)})
    return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))


@app.route("/api/chaos/stop", methods=["POST"])
def api_chaos_stop():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("POST", "/api/chaos/stop", {}, timeout=20)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    if not chaos_injector_available():
        _clear_local_fault(mark_recovered=True, reason="manual_stop")
        return jsonify({
            "stop_result": {"status": "success", "detail": "local chaos stopped"},
            "backend_chaos": _backend_chaos_payload(),
            "live_metrics": get_live_backend_metrics(),
        })
    resp, err = call_chaos_injector("POST", "/inject/stop-all", {}, timeout=5)
    if resp is None:
        _clear_local_fault(mark_recovered=True, reason="manual_stop")
        return jsonify({
            "stop_result": {"status": "success", "detail": "local chaos stopped"},
            "backend_chaos": _backend_chaos_payload(),
            "live_metrics": get_live_backend_metrics(),
        })
    backend_chaos_resp, _ = call_backend("GET", "/chaos/config", timeout=5)
    backend_chaos = backend_chaos_resp.json() if backend_chaos_resp and backend_chaos_resp.ok else {}
    return jsonify({
        "stop_result": resp.json() if resp.content else {},
        "backend_chaos": backend_chaos,
        "live_metrics": get_live_backend_metrics(),
    }), resp.status_code


@app.route("/api/chaos/trigger", methods=["POST"])
def api_chaos_trigger():
    if FRONTEND_UPSTREAM_URL:
        resp, err = call_frontend_upstream("POST", "/api/chaos/trigger", request.get_json(silent=True) or {}, timeout=30)
        if resp is None:
            return jsonify({"error": err}), 503
        return Response(resp.content, status=resp.status_code, content_type=resp.headers.get("Content-Type", "application/json"))
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind", "latency")).strip().lower()
    if kind not in {"cpu", "latency", "kill-pod", "cascade"}:
        return jsonify({"error": "kind must be cpu|latency|kill-pod|cascade"}), 400

    baseline_metrics = get_live_backend_metrics(include_health=False)
    if not chaos_injector_available():
        trigger_results, _fault = _start_local_fault(kind)
        time.sleep(0.4)
        backend_load = (
            {"ok": 0, "errors": 4, "timeouts": 2}
            if kind == "kill-pod"
            else warm_backend_traffic(
                request_count=2 if kind in {"latency", "cascade"} else (8 if kind == "cpu" else 6),
                timeout=8.0 if kind in {"latency", "cascade"} else 1.5,
            )
        )
        return jsonify({
            "kind": kind,
            "baseline_metrics": baseline_metrics,
            "live_metrics": get_live_backend_metrics(include_health=False),
            "backend_load": backend_load,
            "backend_chaos": _backend_chaos_payload(),
            "trigger_results": trigger_results,
            "chaos_history": list(LOCAL_CHAOS_HISTORY),
        })

    cleanup_resp, cleanup_err = call_chaos_injector("POST", "/inject/stop-all", {}, timeout=15)
    trigger_results = []
    if cleanup_resp is not None and cleanup_resp.content:
        trigger_results.append({
            "name": "stop-all",
            "endpoint": "/inject/stop-all",
            "http_status": cleanup_resp.status_code,
            "result": cleanup_resp.json(),
        })
    elif cleanup_err:
        trigger_results.append({
            "name": "stop-all",
            "endpoint": "/inject/stop-all",
            "http_status": 503,
            "result": {"status": "error", "detail": cleanup_err},
        })

    for endpoint, payload, timeout in chaos_plan(kind):
        resp, err = call_chaos_injector("POST", endpoint, payload, timeout=timeout)
        if resp is None:
            trigger_results.append({
                "name": kind,
                "endpoint": endpoint,
                "http_status": 503,
                "result": {"status": "error", "detail": err, "payload": payload},
            })
            continue

        try:
            result_payload = resp.json()
        except ValueError:
            result_payload = {"status": "error", "detail": resp.text}

        trigger_results.append({
            "name": kind,
            "endpoint": endpoint,
            "http_status": resp.status_code,
            "result": result_payload,
        })

    # Give the injected fault a moment to affect live requests, then generate
    # a small amount of real traffic so Prometheus has something meaningful.
    time.sleep(2.0 if kind in {"latency", "cascade"} else 1.0)
    backend_load = warm_backend_traffic(
        request_count=2 if kind in {"latency", "cascade"} else (8 if kind == "cpu" else 6),
        timeout=8.0 if kind in {"latency", "cascade"} else 1.5,
    )

    backend_chaos_resp, _ = call_backend("GET", "/chaos/config", timeout=5)
    backend_chaos = backend_chaos_resp.json() if backend_chaos_resp and backend_chaos_resp.ok else {}
    history_resp, history_err = call_chaos_injector("GET", "/history", timeout=10)
    history_payload = history_resp.json() if history_resp and history_resp.ok else {"events": [], "error": history_err}

    return jsonify({
        "kind": kind,
        "baseline_metrics": baseline_metrics,
        "live_metrics": get_live_backend_metrics(include_health=False),
        "backend_load": backend_load,
        "backend_chaos": backend_chaos,
        "trigger_results": trigger_results,
        "chaos_history": history_payload.get("events", []),
    })

# ---------------------------------------------------------------------------
# Grok AI Summary Endpoints
# ---------------------------------------------------------------------------
@app.route("/api/ai-summary", methods=["GET"])
def api_ai_summary():
    """Return a Grok-generated plain-English summary of current system state."""
    try:
        metrics = get_live_backend_metrics(include_health=True)
        status = None
        if FRONTEND_UPSTREAM_URL:
            status_resp, _ = call_frontend_upstream("GET", "/status", timeout=10)
            status = status_resp.json() if status_resp and status_resp.ok else None
            metrics_resp, _ = call_frontend_upstream("GET", "/api/live-metrics", timeout=10)
            if metrics_resp and metrics_resp.ok:
                metrics = metrics_resp.json()
        else:
            if orchestrator_available():
                status_resp, _ = call_orchestrator("GET", "/status", timeout=4)
                status = status_resp.json() if status_resp and status_resp.ok else None
            else:
                status = _local_status_payload()
        result = summarize_system_status(metrics, status)
        return jsonify(result)
    except Exception as e:
        logger.error("AI summary error: %s", e)
        return jsonify({"summary": "AI summary temporarily unavailable.", "error": str(e)}), 503


@app.route("/api/ai-explain", methods=["POST"])
def api_ai_explain():
    """Return a Grok-generated narrative for a specific incident/prediction."""
    try:
        body = request.get_json(silent=True) or {}
        prediction = body.get("prediction", {})
        metrics = body.get("metrics", None)
        chaos_kind = body.get("chaos_kind", None)
        if FRONTEND_UPSTREAM_URL and not metrics:
            metrics_resp, _ = call_frontend_upstream("GET", "/api/live-metrics", timeout=10)
            if metrics_resp and metrics_resp.ok:
                metrics = metrics_resp.json()
        if not FRONTEND_UPSTREAM_URL and not metrics:
            metrics = get_live_backend_metrics(include_health=True)
        result = explain_incident(prediction, metrics, chaos_kind)
        return jsonify(result)
    except Exception as e:
        logger.error("AI explain error: %s", e)
        return jsonify({"narrative": "AI explanation temporarily unavailable.", "error": str(e)}), 503


@app.route("/api/ai-learning", methods=["GET"])
def api_ai_learning():
    """Return a Grok-generated insight about what the feedback loop has learned."""
    try:
        status = None
        incidents = None
        if FRONTEND_UPSTREAM_URL:
            status_resp, _ = call_frontend_upstream("GET", "/status", timeout=10)
            status = status_resp.json() if status_resp and status_resp.ok else None
            incidents_resp, _ = call_frontend_upstream("GET", "/incidents?limit=8", timeout=10)
            incidents = incidents_resp.json() if incidents_resp and incidents_resp.ok else None
        else:
            if orchestrator_available():
                status_resp, _ = call_orchestrator("GET", "/status", timeout=4)
                status = status_resp.json() if status_resp and status_resp.ok else None
                incidents_resp, _ = call_orchestrator("GET", "/incidents?limit=8", timeout=4)
                incidents = incidents_resp.json() if incidents_resp and incidents_resp.ok else None
            else:
                status = _local_status_payload()
                incidents = _local_incidents_payload(limit=8)
        learning_data = None
        if status:
            learning_data = status.get("learning_feedback", status.get("learning_memory", {}))
        result = explain_learning(learning_data, incidents, status)
        return jsonify(result)
    except Exception as e:
        logger.error("AI learning error: %s", e)
        return jsonify({"insight": "AI learning insight temporarily unavailable.", "error": str(e)}), 503


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    logger.info("Frontend starting on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False)
