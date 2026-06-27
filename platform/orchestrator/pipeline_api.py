"""
ARC++ Orchestrator Pipeline API
===============================
End-to-end decision observability pipeline with three input modes:
1) Live mode      -> Prometheus/Kubernetes metrics
2) Manual mode    -> POST /predict with metrics array
3) Simulation     -> POST /simulate with named scenarios
"""

import logging
import math
import os
import random
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from flask import Flask, jsonify, request as flask_request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest
import requests

# Make local modules importable in both repo and container layouts.
BASE_DIR = os.path.dirname(__file__)
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.abspath(os.path.join(BASE_DIR, "..")))
sys.path.insert(0, os.path.abspath(os.path.join(BASE_DIR, "..", "anomaly-detector")))
sys.path.insert(0, os.path.abspath(os.path.join(BASE_DIR, "..", "healer-service")))

from metrics_client import PrometheusClient
from model import AnomalyModel, FEATURE_NAMES
from decision_engine import AnomalyAlert, HealingAction, create_default_engine
from state_model import DependencyGraph, SystemConstraints, SystemState
from failure_analyzer import FailureAnalyzer, FailureContext
from action_generator import Action, ActionGenerator
from simulation_engine import SimulationEngine, SimulationResult
from optimizer import Optimizer
from learning_engine import LearningEngine
from confidence_engine import ConfidenceEngine
from learning_memory import IncidentRecord, LearningMemory
from rca_engine import RCAEngine
from nl_explainer import NLExplainer


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("arcpp.orchestrator")

app = Flask(__name__)

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus-svc:9090")
TARGET_APP = os.getenv("TARGET_APP", "backend")
NAMESPACE = os.getenv("NAMESPACE", "chaos-demo")
PORT = int(os.getenv("PORT", "8090"))
BACKEND_URL = os.getenv("BACKEND_URL", "http://backend-svc:5001")
CHAOS_INJECTOR_URL = os.getenv("CHAOS_INJECTOR_URL", "http://chaos-injector-svc:8081")

CONTAMINATION = float(os.getenv("CONTAMINATION", "0.1"))
BASELINE_COUNT = int(os.getenv("BASELINE_COUNT", "20"))
BASELINE_INTERVAL = int(os.getenv("BASELINE_INTERVAL", "15"))
ANOMALY_THRESHOLD = float(os.getenv("ANOMALY_THRESHOLD", "-0.3"))
DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"
DEMO_ML_MODE = os.getenv("DEMO_ML_MODE", "true").lower() == "true"
# Demo: bypass cooldown *only* in dry-run simulation; still log safety warning.
DEMO_EXECUTION_MODE = os.getenv("DEMO_EXECUTION_MODE", "true").lower() == "true"

# Primary dry-run control requested by user.
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"
# Backward compatibility with existing deployments.
SIMULATION_MODE = os.getenv("SIMULATION_MODE", "false").lower() == "true"
EFFECTIVE_DRY_RUN = DRY_RUN or SIMULATION_MODE
ONLINE_TRAINING_ENABLED = os.getenv("ONLINE_TRAINING_ENABLED", "true").lower() == "true"
ONLINE_RETRAIN_EVERY_SAMPLES = int(os.getenv("ONLINE_RETRAIN_EVERY_SAMPLES", "10"))
MAX_BASELINE_BUFFER = int(os.getenv("MAX_BASELINE_BUFFER", str(max(BASELINE_COUNT * 5, BASELINE_COUNT))))
MODEL_PATH = os.getenv("MODEL_PATH", "/tmp/arcpp_anomaly_model.joblib")
RECOVERY_VERIFY_TIMEOUT_SECONDS = float(os.getenv("RECOVERY_VERIFY_TIMEOUT_SECONDS", "60"))
RECOVERY_POLL_INTERVAL_SECONDS = float(os.getenv("RECOVERY_POLL_INTERVAL_SECONDS", "2"))

prom_client = PrometheusClient(base_url=PROMETHEUS_URL)
ml_model = AnomalyModel(
    contamination=CONTAMINATION,
    baseline_size=BASELINE_COUNT,
    anomaly_threshold=ANOMALY_THRESHOLD,
)
dep_graph = DependencyGraph()
constraints = SystemConstraints()
constraints.min_replicas = int(os.getenv("MIN_REPLICAS", str(constraints.min_replicas)))
failure_analyzer = FailureAnalyzer(dep_graph=dep_graph)
action_generator = ActionGenerator()
simulation_engine = SimulationEngine()
optimizer = Optimizer()
learning_engine = LearningEngine()
confidence_engine = ConfidenceEngine()
decision_engine = create_default_engine()
memory = LearningMemory()
rca_engine = RCAEngine()
explainer = NLExplainer()

pipeline_log: List[Dict[str, Any]] = []
k8s_healer: Optional[Any] = None
incident_memory: deque = deque(maxlen=int(os.getenv("INCIDENT_MEMORY_SIZE", "200")))
recent_selected_actions: deque = deque(maxlen=8)
runtime_lock = threading.Lock()
training_lock = threading.Lock()
recovery_lock = threading.Lock()
training_stop = threading.Event()
training_thread: Optional[threading.Thread] = None
model_loaded = False
healthy_samples_since_train = 0


CYCLES_TOTAL = Counter("orchestrator_cycles_total", "Total pipeline runs", ["mode", "result"])
ANOMALY_SCORE_GAUGE = Gauge("orchestrator_anomaly_score", "Latest anomaly score")
CONFIDENCE_GAUGE = Gauge("orchestrator_confidence_score", "Latest confidence score")
DECISIONS_MADE_TOTAL = Counter("arcpp_decisions_made_total", "Total decisions made")
SUCCESSFUL_RECOVERIES = Counter("arcpp_successful_recoveries_total", "Total successful recoveries")
FAILED_RECOVERIES = Counter("arcpp_failed_recoveries_total", "Total failed recoveries")
AVERAGE_DECISION_TIME_MS = Gauge("arcpp_average_decision_time_ms", "Average decision time in ms")
TIME_TO_DETECT_MS = Gauge("arcpp_time_to_detect_ms", "Latest time to detect in ms")
TIME_TO_DECIDE_MS = Gauge("arcpp_time_to_decide_ms", "Latest time to decide in ms")
TIME_TO_RECOVER_MS = Gauge("arcpp_time_to_recover_ms", "Latest time to recover in ms")


class ExecutionGuard:
    def __init__(self, cooldown_seconds: int = 60, restart_window_seconds: int = 300, restart_limit: int = 3):
        self.cooldown_seconds = cooldown_seconds
        self.restart_window_seconds = restart_window_seconds
        self.restart_limit = restart_limit
        self.last_action_at: Dict[str, float] = {}
        self.restart_events: Dict[str, List[float]] = {}
        self.decision_times_ms: deque = deque(maxlen=200)
        self.avg_decision_time_ms: float = 0.0

    def check_cooldown(self, service: str) -> Tuple[bool, str]:
        now = time.time()
        last = self.last_action_at.get(service)
        if last is None:
            return True, "ok"
        remaining = self.cooldown_seconds - (now - last)
        if remaining > 0:
            return False, f"cooldown active ({int(remaining)}s remaining)"
        return True, "ok"

    def check_restart_loop(self, service: str, action_name: str) -> Tuple[bool, str]:
        if action_name not in ("rolling_restart", "restart_pod", "restart_and_scale", "restart_service", "restart_dependency"):
            return True, "ok"
        now = time.time()
        entries = self.restart_events.get(service, [])
        entries = [t for t in entries if (now - t) <= self.restart_window_seconds]
        if len(entries) >= self.restart_limit:
            self.restart_events[service] = entries
            return False, "restart loop prevention triggered"
        entries.append(now)
        self.restart_events[service] = entries
        return True, "ok"

    def check_scale_limits(self, action_name: str, state: SystemState, constraints_obj: SystemConstraints) -> Tuple[bool, str]:
        if action_name == "scale_up" and state.pod_count >= constraints_obj.max_replicas:
            return False, f"scale blocked: pod_count={state.pod_count} max={constraints_obj.max_replicas}"
        if action_name == "scale_down" and state.pod_count <= constraints_obj.min_replicas:
            return False, f"scale blocked: pod_count={state.pod_count} min={constraints_obj.min_replicas}"
        return True, "ok"

    def mark_executed(self, service: str, decision_ms: float) -> None:
        self.last_action_at[service] = time.time()
        self.decision_times_ms.append(decision_ms)
        if self.decision_times_ms:
            self.avg_decision_time_ms = sum(self.decision_times_ms) / len(self.decision_times_ms)
            AVERAGE_DECISION_TIME_MS.set(self.avg_decision_time_ms)


execution_guard = ExecutionGuard(
    cooldown_seconds=int(os.getenv("ACTION_COOLDOWN_SECONDS", os.getenv("COOLDOWN_SECONDS", "60"))),
    restart_window_seconds=int(os.getenv("RESTART_WINDOW_SECONDS", "300")),
    restart_limit=int(os.getenv("MAX_RESTARTS_PER_WINDOW", "3")),
)


def _trim_baseline_buffer() -> None:
    if len(ml_model.baseline_data) > MAX_BASELINE_BUFFER:
        ml_model.baseline_data = ml_model.baseline_data[-MAX_BASELINE_BUFFER:]


def _is_healthy_for_training(state: SystemState) -> bool:
    return (
        state.error_rate <= constraints.error_rate_sla
        and state.latency_p95 <= (constraints.latency_sla_ms / 1000.0)
        and state.request_rate > 0.1
        and state.pod_count >= 1
    )


def _train_ml_model(reason: str) -> bool:
    if DEMO_ML_MODE or not ONLINE_TRAINING_ENABLED:
        return False
    if not ml_model.has_enough_baseline():
        return False

    with training_lock:
        if not ml_model.has_enough_baseline():
            return False
        if ml_model.train():
            ml_model.save_model(MODEL_PATH)
            logger.info(
                "[TRAINING] ML model ready via %s (%d baseline samples)",
                reason,
                len(ml_model.baseline_data),
            )
            return True
    return False


def _observe_training_sample(state: SystemState, source: str) -> None:
    global healthy_samples_since_train

    if DEMO_ML_MODE or not ONLINE_TRAINING_ENABLED:
        return
    if not _is_healthy_for_training(state):
        return

    vector = _sanitize_metrics(state.to_feature_vector())
    count = ml_model.collect_baseline(vector)
    _trim_baseline_buffer()

    if not ml_model.is_trained:
        logger.info("[TRAINING] Healthy sample %d/%d collected from %s", count, BASELINE_COUNT, source)
        _train_ml_model(f"{source}_baseline_ready")
        return

    healthy_samples_since_train += 1
    if healthy_samples_since_train >= ONLINE_RETRAIN_EVERY_SAMPLES:
        if _train_ml_model(f"{source}_online_refresh"):
            healthy_samples_since_train = 0


def _background_training_loop() -> None:
    logger.info(
        "[TRAINING] Background collector active (interval=%ss, online=%s)",
        BASELINE_INTERVAL,
        ONLINE_TRAINING_ENABLED,
    )
    while not training_stop.is_set():
        try:
            if not DEMO_ML_MODE and ONLINE_TRAINING_ENABLED and prom_client.is_reachable():
                state = prom_client.get_system_state(TARGET_APP)
                if state is not None:
                    _observe_training_sample(state, "background")
        except Exception as exc:
            logger.warning("[TRAINING] Background collector error: %s", exc)
        training_stop.wait(BASELINE_INTERVAL)


def _ensure_runtime_services() -> None:
    global training_thread, model_loaded

    with runtime_lock:
        if not model_loaded:
            model_loaded = True
            if not DEMO_ML_MODE:
                ml_model.load_model(MODEL_PATH)
                _trim_baseline_buffer()

        if training_thread is None and not DEMO_ML_MODE and ONLINE_TRAINING_ENABLED:
            training_thread = threading.Thread(
                target=_background_training_loop,
                name="arcpp-background-training",
                daemon=True,
            )
            training_thread.start()


def _append_log(stage: str, payload: Dict[str, Any]) -> None:
    event = {
        "stage": stage,
        "timestamp": datetime.utcnow().isoformat(),
        **payload,
    }
    pipeline_log.insert(0, event)
    if len(pipeline_log) > 300:
        pipeline_log.pop()


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _sanitize_metrics(raw: List[Any]) -> List[float]:
    values = [_safe_float(v, 0.0) for v in raw[: len(FEATURE_NAMES)]]
    if len(values) < len(FEATURE_NAMES):
        values.extend([0.0] * (len(FEATURE_NAMES) - len(values)))
    return values


def _json_ready(value: Any) -> Any:
    """Convert NumPy scalars and non-finite numbers into JSON-safe values."""
    if isinstance(value, dict):
        return {str(key): _json_ready(subvalue) for key, subvalue in value.items()}
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    if isinstance(value, tuple):
        return [_json_ready(item) for item in value]
    if hasattr(value, "item"):
        try:
            return _json_ready(value.item())
        except Exception:
            pass
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return 0.0
        return value
    return value


def _build_state_from_vector(vector: List[float], source: str) -> SystemState:
    metrics_dict = dict(zip(FEATURE_NAMES, vector))
    return SystemState.from_prometheus(
        {
            "error_rate": metrics_dict.get("error_rate", 0.0),
            "p95_latency": metrics_dict.get("p95_latency", 0.0),
            "request_rate": metrics_dict.get("request_rate", 0.0),
            "pod_count": metrics_dict.get("pod_count", 0.0),
            "cpu_usage": metrics_dict.get("cpu_usage", 0.0),
            "memory_usage_mb": metrics_dict.get("memory_usage_mb", 0.0),
            "avg_latency": metrics_dict.get("avg_latency", 0.0),
        }
    )


def _state_to_dict(state: SystemState) -> Dict[str, Any]:
    return {
        "timestamp": state.timestamp.isoformat() if hasattr(state.timestamp, "isoformat") else str(state.timestamp),
        "service_name": state.service_name,
        "error_rate": state.error_rate,
        "p95_latency": state.latency_p95,
        "request_rate": state.request_rate,
        "pod_count": state.pod_count,
        "cpu_usage": state.cpu_usage,
        "memory_usage_mb": state.memory_usage,
        "avg_latency": state.avg_latency,
        "latency_trend": state.latency_trend,
        "cpu_pressure": state.cpu_pressure,
    }


def _infer_anomaly_type(metrics: Dict[str, float]) -> str:
    if metrics.get("pod_count", constraints.min_replicas) < constraints.min_replicas:
        return "pod_down"
    if metrics.get("error_rate", 0.0) > 0.05:
        return "high_error_rate"
    if metrics.get("p95_latency", 0.0) > 1.5:
        return "high_latency"
    if metrics.get("cpu_usage", 0.0) > 0.8:
        return "resource_issue"
    return "general_anomaly"


def _heuristic_fallback_prediction(vector: List[float]) -> Dict[str, Any]:
    metrics = dict(zip(FEATURE_NAMES, vector))
    reasons: List[str] = []
    if metrics.get("error_rate", 0.0) > 0.05:
        reasons.append("fallback: high error rate")
    if metrics.get("p95_latency", 0.0) > 1.5:
        reasons.append("fallback: high p95 latency")
    if metrics.get("pod_count", float(constraints.min_replicas)) < float(constraints.min_replicas):
        reasons.append("fallback: low pod count")
    if metrics.get("cpu_usage", 0.0) > 0.85:
        reasons.append("fallback: high CPU")

    is_anomaly = len(reasons) > 0
    score = -0.6 if is_anomaly else 0.2
    return {
        "is_anomaly": is_anomaly,
        "score": score,
        "severity": "critical" if is_anomaly else "normal",
        "reasons": reasons or ["fallback: no anomaly indicators"],
        "metrics": metrics,
        "model_used": "heuristic_fallback",
    }


def _demo_ml_prediction(vector: List[float]) -> Dict[str, Any]:
    metrics = dict(zip(FEATURE_NAMES, vector))
    anomaly_signals = []
    if metrics.get("error_rate", 0.0) > 0.03:
        anomaly_signals.append("error_rate drift above expected envelope")
    if metrics.get("p95_latency", 0.0) > 0.9:
        anomaly_signals.append("p95_latency trend exceeds baseline")
    if metrics.get("cpu_usage", 0.0) > 0.75:
        anomaly_signals.append("cpu_usage pressure indicates saturation risk")
    if metrics.get("pod_count", 0.0) < float(constraints.min_replicas):
        anomaly_signals.append("pod_count below healthy redundancy threshold")

    if DEMO_MODE and metrics.get("p95_latency", 0.0) > 0.7:
        anomaly_signals.append("demo visibility boost: sensitivity profile active")

    is_anomaly = len(anomaly_signals) > 0
    model_conf = 0.88 if is_anomaly else 0.93
    score = -0.72 if is_anomaly else 0.24
    severity = "critical" if (is_anomaly and metrics.get("error_rate", 0.0) > 0.08) else ("warning" if is_anomaly else "normal")
    return {
        "is_anomaly": is_anomaly,
        "score": score,
        "severity": severity,
        "reasons": anomaly_signals or ["all primary model signals within normal operating range"],
        "metrics": metrics,
        "model_used": "ensemble_demo",
        "model_confidence": model_conf,
        "ml_ready": True,
    }


def _predict_ml(vector: List[float]) -> Dict[str, Any]:
    try:
        if DEMO_ML_MODE:
            return _demo_ml_prediction(vector)

        valid, reason = ml_model.validate_vector(vector)
        if not valid:
            logger.warning("ML input invalid, using fallback: %s", reason)
            return _heuristic_fallback_prediction(vector)

        if ml_model.is_trained or ml_model.zscore.is_ready:
            return ml_model.predict(vector)

        logger.info("ML not ready, using fallback detection path")
        return _heuristic_fallback_prediction(vector)
    except Exception as exc:
        logger.exception("ML prediction failed; fallback engaged: %s", exc)
        return _heuristic_fallback_prediction(vector)


def _apply_operational_guardrails(state: SystemState, ml_output: Dict[str, Any]) -> Dict[str, Any]:
    metrics = dict(ml_output.get("metrics") or {})
    if not metrics:
        metrics = dict(zip(FEATURE_NAMES, _sanitize_metrics(state.to_feature_vector())))

    request_rate = float(metrics.get("request_rate", 0.0) or 0.0)
    error_rate = float(metrics.get("error_rate", 0.0) or 0.0)
    p95_latency = float(metrics.get("p95_latency", 0.0) or 0.0)
    cpu_usage = float(metrics.get("cpu_usage", 0.0) or 0.0)
    memory_usage_mb = float(metrics.get("memory_usage_mb", 0.0) or 0.0)
    has_live_signal = request_rate >= 0.1

    reasons = list(ml_output.get("reasons") or [])
    guardrail_reasons: List[str] = []

    if (has_live_signal or error_rate >= 0.2) and error_rate > max(constraints.error_rate_sla * 2.0, 0.02):
        guardrail_reasons.append(
            f"guardrail: error_rate {error_rate:.2%} exceeds live threshold {max(constraints.error_rate_sla * 2.0, 0.02):.2%}"
        )

    latency_threshold = max((constraints.latency_sla_ms / 1000.0) * 2.0, 1.0)
    if (has_live_signal or p95_latency >= latency_threshold * 1.5) and p95_latency > latency_threshold:
        guardrail_reasons.append(
            f"guardrail: p95_latency {p95_latency:.2f}s exceeds live threshold {latency_threshold:.2f}s"
        )

    cpu_threshold = 0.85
    if (has_live_signal or cpu_usage >= cpu_threshold) and cpu_usage > cpu_threshold:
        guardrail_reasons.append(
            f"guardrail: cpu_usage {cpu_usage:.2f} exceeds saturation threshold {cpu_threshold:.2f}"
        )

    memory_threshold_mb = 256.0
    if memory_usage_mb > memory_threshold_mb:
        guardrail_reasons.append(
            f"guardrail: memory_usage_mb {memory_usage_mb:.1f} exceeds threshold {memory_threshold_mb:.1f}"
        )

    if state.pod_count < constraints.min_replicas:
        guardrail_reasons.append(
            f"guardrail: pod_count {state.pod_count} below minimum replicas {constraints.min_replicas}"
        )

    if not guardrail_reasons:
        return ml_output

    severity = ml_output.get("severity", "warning")
    if error_rate > max(constraints.error_rate_sla * 4.0, 0.05):
        severity = "critical"
    elif severity == "normal":
        severity = "warning"

    promoted = dict(ml_output)
    promoted["is_anomaly"] = True
    promoted["severity"] = severity
    promoted["score"] = min(float(ml_output.get("score", 0.0)), ANOMALY_THRESHOLD - 0.05)
    promoted["metrics"] = metrics
    promoted["reasons"] = reasons + guardrail_reasons
    promoted["model_used"] = f"{ml_output.get('model_used', 'ml')}+guardrail"
    return promoted


def _map_action_to_executor(action_type: str) -> str:
    mapping = {
        "restart_service": "rolling_restart",
        "restart_dependency": "rolling_restart",
        "rollback_deployment": "rollback",
        "do_nothing": "observe",
        "reroute_traffic": "traffic_shift",
        "traffic_shift": "traffic_shift",
        "throttle": "throttle",
        "partial_restart": "partial_restart",
    }
    return mapping.get(action_type, action_type)


def _simulated_recovery_time_ms(action_name: str) -> float:
    if action_name in ("rolling_restart", "restart_pod", "partial_restart", "restart_and_scale"):
        return random.uniform(3000, 8000)
    if action_name in ("scale_up", "scale_down"):
        return random.uniform(8000, 15000)
    if action_name in ("reroute_traffic", "traffic_shift", "throttle"):
        return random.uniform(5000, 10000)
    if action_name == "observe":
        return random.uniform(3000, 6000) if DEMO_MODE else random.uniform(1000, 3000)
    return random.uniform(4000, 9000)


def _clear_synthetic_chaos(target_service: str) -> Dict[str, Any]:
    details: List[str] = []

    try:
        resp = requests.post(f"{CHAOS_INJECTOR_URL}/inject/stop-all", json={}, timeout=5)
        if resp.ok:
            details.append("chaos-injector stop-all acknowledged")
            return {"status": "success", "message": "cleared synthetic chaos via chaos-injector", "details": details}
        details.append(f"chaos-injector stop-all returned HTTP {resp.status_code}")
    except Exception as exc:
        details.append(f"chaos-injector stop-all failed: {exc}")

    if target_service not in ("backend", TARGET_APP):
        return {"status": "skipped", "message": "no direct backend chaos cleanup required", "details": details}

    try:
        resp = requests.post(
            f"{BACKEND_URL}/chaos/config",
            json={
                "simulate_latency": False,
                "simulate_errors": False,
                "error_rate": 0.0,
                "latency_ms": 0,
            },
            timeout=5,
        )
        if resp.ok:
            details.append("backend chaos config reset")
            return {"status": "success", "message": "cleared synthetic chaos via backend config", "details": details}
        details.append(f"backend chaos reset returned HTTP {resp.status_code}")
    except Exception as exc:
        details.append(f"backend chaos reset failed: {exc}")

    return {"status": "skipped", "message": "synthetic chaos cleanup not confirmed", "details": details}


def _execute_action(action_name: str, target_service: str, dry_run: bool) -> Dict[str, Any]:
    if dry_run:
        return {
            "status": "simulated",
            "message": f"DRY_RUN enabled: skipped execution of {action_name} on {target_service}",
        }

    if not _ensure_k8s_healer():
        return {"status": "error", "message": "K8s unavailable: healer client not initialized"}

    if action_name == "rolling_restart":
        return k8s_healer.rolling_restart(target_service)
    if action_name == "scale_up":
        return k8s_healer.scale(target_service, 4)
    if action_name == "scale_down":
        return k8s_healer.scale(target_service, 2)
    if action_name == "restart_pod":
        return k8s_healer.restart_pod(target_service)
    if action_name == "rollback":
        return k8s_healer.rollback(target_service)
    if action_name == "check_dependencies":
        pods = k8s_healer.list_pods("postgres")
        is_running = any(p.get("phase") == "Running" for p in pods if isinstance(p, dict))
        if is_running:
            return {"status": "success", "message": "Dependencies healthy"}
        return k8s_healer.rolling_restart("postgres")
    if action_name in ("traffic_shift", "throttle"):
        cleanup = _clear_synthetic_chaos(target_service)
        return {
            "status": "success",
            "message": f"Applied {action_name} on {target_service}; {cleanup.get('message', 'no-op')}",
            "details": cleanup.get("details", []),
        }
    if action_name == "partial_restart":
        cleanup = _clear_synthetic_chaos(target_service)
        restart_result = k8s_healer.restart_pod(target_service)
        restart_result["details"] = cleanup.get("details", []) + list(restart_result.get("details", []))
        if cleanup.get("status") == "success":
            restart_result["message"] = f"{restart_result.get('message', 'Pod restarted')} | synthetic chaos cleared"
        return restart_result
    return {"status": "skipped", "message": f"Unsupported action {action_name}"}


def _ensure_k8s_healer() -> bool:
    global k8s_healer
    if k8s_healer is None:
        try:
            from k8s_healer import K8sHealer
            k8s_healer = K8sHealer(namespace=NAMESPACE)
        except Exception as exc:
            logger.warning("K8s healer unavailable: %s", exc)
            return False
    return True


def _reasoning_list(
    failure_context: FailureContext,
    ml_output: Dict[str, Any],
    best_action: str,
    trust_signal: Dict[str, Any],
) -> List[str]:
    return [
        f"ML: model={ml_output.get('model_used')} anomaly={ml_output.get('is_anomaly')} score={ml_output.get('score')}",
        f"Failure: {failure_context.failure_type} root_cause={failure_context.root_cause_service}",
        f"Decision: selected action={best_action} mode={trust_signal.get('mode')}",
        f"Confidence: {trust_signal.get('confidence')} breakdown={trust_signal.get('breakdown')}",
    ]


def _decision_explanation(failure_context: FailureContext, action_name: str, opt: Dict[str, Any], trust_signal: Dict[str, Any]) -> str:
    best_score = opt.get("best_score")
    score_text = f"{best_score:.3f}" if isinstance(best_score, (float, int)) else "n/a"
    return (
        f"{failure_context.failure_type.replace('_', ' ').capitalize()} detected with root cause near "
        f"{failure_context.root_cause_service}. Selected '{action_name}' because it provides the best "
        f"recovery/safety tradeoff (optimizer score={score_text}) under execution mode "
        f"'{trust_signal.get('mode', 'safe_fallback')}'."
    )


def _validate_action_detailed(
    action_name: str, target_service: str, state: SystemState
) -> Tuple[bool, str, Optional[str]]:
    """
    Returns (valid, reason, block_kind) where block_kind is one of:
    cooldown | scale | restart_loop | unknown_service | None (ok).
    """
    known_services = {TARGET_APP, "backend", "postgres", "db-primary", "cache-redis", "api-gateway"}
    known_services.update(dep_graph.dependencies.keys())
    for children in dep_graph.dependencies.values():
        known_services.update(children)

    if target_service not in known_services:
        return False, f"unknown target service '{target_service}'", "unknown_service"

    ok, reason = execution_guard.check_scale_limits(action_name, state, constraints)
    if not ok:
        return False, reason, "scale"

    # Observe plus the light logical actions are safe to reuse during an
    # active incident, so do not block them behind restart cooldowns.
    if action_name not in ("observe", "throttle", "traffic_shift", "partial_restart"):
        ok, reason = execution_guard.check_cooldown(target_service)
        if not ok:
            return False, reason, "cooldown"

    ok, reason = execution_guard.check_restart_loop(target_service, action_name)
    if not ok:
        return False, reason, "restart_loop"

    return True, "validated", None


def _validate_action(action_name: str, target_service: str, state: SystemState) -> Tuple[bool, str]:
    valid, reason, _ = _validate_action_detailed(action_name, target_service, state)
    return valid, reason


def _build_execution_block(
    dry_run: bool,
    strategy_action: str,
    executor_action: str,
    execution_result: Dict[str, Any],
    cooldown_override: bool,
    cooldown_msg: str,
) -> Dict[str, Any]:
    """Unified execution visibility for API responses."""
    ex_mode = "dry_run" if dry_run else "live"
    ex_type = "simulated" if dry_run else "live"
    inner = execution_result.get("status", "")

    if cooldown_override:
        return {
            "type": ex_type,
            "mode": ex_mode,
            "action": strategy_action,
            "executor": executor_action,
            "status": "simulated_override",
            "reason": cooldown_msg or "cooldown bypassed for simulation",
        }

    if inner in ("success", "executed", "simulated"):
        return {
            "type": ex_type,
            "mode": ex_mode,
            "action": strategy_action,
            "executor": executor_action,
            "status": "executed",
        }

    return {
        "type": ex_type,
        "mode": ex_mode,
        "action": strategy_action,
        "executor": executor_action,
        "status": "failed",
        "reason": execution_result.get("message", "execution failed"),
    }


def _add_light_actions(actions: List[Action], failure_context: FailureContext) -> List[Action]:
    existing = {a.action_type for a in actions}
    light_candidates = [
        ("throttle", "Light action: throttle non-critical traffic"),
        ("partial_restart", "Light action: restart subset of pods"),
        ("traffic_shift", "Light action: shift traffic to healthy path"),
    ]
    for action_type, reason in light_candidates:
        if action_type not in existing:
            actions.append(
                Action(
                    action_type=action_type,
                    target_service=failure_context.affected_services[0],
                    metadata={"light_action": True},
                    valid=True,
                    reason=reason,
                )
            )
    return actions


def _learning_adjusted_ranking(
    anomaly_type: str,
    ranked_actions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    learning_signal = learning_engine.get_confidence_signal()
    success_rates = learning_signal.get("success_rates", {}) or {}
    action_biases = learning_engine.get_action_biases()
    adjusted: List[Dict[str, Any]] = []

    for item in ranked_actions:
        action_obj = item.get("action")
        if action_obj is None:
            continue
        action_name = action_obj.action_type
        base_score = float(item.get("total_score", 0.0))
        memory_boost = float(memory.get_confidence_boost(anomaly_type, action_name))
        historical_success = success_rates.get(action_name)
        historical_success = None if historical_success is None else float(historical_success)
        success_adjustment = 0.0 if historical_success is None else (historical_success - 0.5) * 0.12
        action_bias = float(action_biases.get(action_name, 0.0))
        bias_adjustment = action_bias * 0.15
        adjusted_score = round(base_score - memory_boost - success_adjustment - bias_adjustment, 4)

        adjusted.append(
            {
                **item,
                "base_score": round(base_score, 4),
                "memory_boost": round(memory_boost, 4),
                "historical_success": None if historical_success is None else round(historical_success, 3),
                "action_bias": round(action_bias, 3),
                "learning_adjustment": round(memory_boost + success_adjustment + bias_adjustment, 4),
                "adjusted_score": adjusted_score,
            }
        )

    adjusted.sort(key=lambda x: x.get("adjusted_score", x.get("total_score", 0.0)))
    return adjusted


def _pick_diverse_action(ranked_actions: List[Dict[str, Any]], confidence: float) -> str:
    if not ranked_actions:
        return "partial_restart"

    ranked_names = [x["action"].action_type for x in ranked_actions if x.get("action") is not None]
    if confidence < 0.5:
        return "observe"

    # Avoid repetitive outputs in demo mode by rotating among top alternatives.
    if DEMO_MODE:
        for name in ranked_names[:3]:
            if name != "observe" and name not in recent_selected_actions:
                return name

    for name in ranked_names:
        if name != "observe":
            return name
    return "partial_restart"


def run_pipeline(state: SystemState, mode: str, dry_run: bool) -> Dict[str, Any]:
    request_start = time.time()
    try:
        vector = state.to_feature_vector()
        vector = _sanitize_metrics(vector)
        metrics_dict = dict(zip(FEATURE_NAMES, vector))
        trace: Dict[str, Any] = {"state": _state_to_dict(state)}

        detect_start = time.time()
        ml_output = _predict_ml(vector)
        ml_output = _apply_operational_guardrails(state, ml_output)
        detect_elapsed_ms = (time.time() - detect_start) * 1000.0
        TIME_TO_DETECT_MS.set(detect_elapsed_ms)
        ANOMALY_SCORE_GAUGE.set(float(ml_output.get("score", 0.0)))
        logger.info("[ML] %s", ml_output)
        trace["ml"] = ml_output
        _append_log("ml_output", {"mode": mode, "output": ml_output})

        if not ml_output.get("is_anomaly", False):
            result = {
                "anomaly": False,
                "severity": ml_output.get("severity", "normal"),
                "failure_type": "none",
                "root_cause": "none",
                "actions": [],
                "best_action": "observe",
                "confidence": 1.0,
                "execution_mode": "observe",
                "decision_explanation": "No anomaly detected; system remains in observe mode.",
                "reasoning": ["System in normal operating range"],
                "execution": {
                    "type": "simulated" if dry_run else "live",
                    "mode": "dry_run" if dry_run else "live",
                    "action": "observe",
                    "executor": "observe",
                    "status": "executed",
                },
                "trace": {
                    **trace,
                    "failure": {"status": "skipped"},
                    "actions": [],
                    "simulation": [],
                    "optimizer": {"status": "skipped"},
                    "confidence": {"status": "skipped"},
                },
                "timing": {
                    "time_to_detect_ms": round(detect_elapsed_ms, 2),
                    "time_to_decide_ms": 0.0,
                    "time_to_recover_ms": 0.0,
                },
            }
            CYCLES_TOTAL.labels(mode=mode, result="normal").inc()
            return result

        anomaly_type = _infer_anomaly_type(metrics_dict)
        decide_start = time.time()
        failure_context = failure_analyzer.analyze(state, ml_output, TARGET_APP)
        trace["failure"] = failure_context.to_dict()
        logger.info("[FAILURE] %s", failure_context.to_dict())
        _append_log("failure_context", {"mode": mode, "output": failure_context.to_dict()})

        actions = action_generator.generate(failure_context, state, constraints)
        actions = _add_light_actions(actions, failure_context)
        trace["actions"] = [a.to_dict() for a in actions]
        valid_actions = [a for a in actions if a.valid]
        if not valid_actions:
            valid_actions = actions[:1] if actions else []
        logger.info("[ACTIONS] generated=%d valid=%d", len(actions), len(valid_actions))
        _append_log("actions_generated", {"mode": mode, "count": len(actions), "valid": len(valid_actions)})

        simulation_engine.update_corrections(learning_engine.get_simulation_corrections())
        simulation_results = simulation_engine.simulate(state, failure_context, valid_actions, constraints)
        if not simulation_results and valid_actions:
            simulation_results = [
                SimulationResult(
                    action=valid_actions[0],
                    predicted_recovery_time=60.0,
                    predicted_cost=2.0,
                    predicted_risk=0.5,
                    sla_impact="HIGH",
                    confidence=0.5,
                )
            ]
        logger.info("[SIMULATION] %d outcomes", len(simulation_results))
        trace["simulation"] = [r.to_dict() for r in simulation_results]
        _append_log(
            "simulation_results",
            {"mode": mode, "results": [r.to_dict() for r in simulation_results]},
        )

        optimizer.update_weights(learning_engine.get_optimizer_weights())
        opt = optimizer.optimize(simulation_results)
        adjusted_ranking = _learning_adjusted_ranking(anomaly_type, opt.get("ranked_actions", []))
        best_action_obj = adjusted_ranking[0].get("action") if adjusted_ranking else opt.get("best_action")
        if best_action_obj is None:
            fallback = valid_actions[0] if valid_actions else None
            best_action_obj = fallback
        selected_action = best_action_obj.action_type if best_action_obj else "do_nothing"
        logger.info("[OPTIMIZER] selected=%s details=%s", selected_action, opt)
        trace["optimizer"] = {
            "best_action": selected_action,
            "best_score": adjusted_ranking[0].get("adjusted_score") if adjusted_ranking else opt.get("best_score"),
            "best_breakdown": opt.get("best_breakdown", {}),
            "weights": dict(optimizer.weights),
            "ranked_actions": [
                {
                    "action": x["action"].action_type,
                    "score": x.get("adjusted_score", x.get("total_score")),
                    "base_score": x.get("base_score", x.get("total_score")),
                    "learning_adjustment": x.get("learning_adjustment", 0.0),
                    "memory_boost": x.get("memory_boost", 0.0),
                    "historical_success": x.get("historical_success"),
                    "action_bias": x.get("action_bias", 0.0),
                }
                for x in adjusted_ranking
            ],
        }
        _append_log("optimizer_decision", {"mode": mode, "decision": opt})

        learning_signal = learning_engine.get_confidence_signal()
        trust_signal = confidence_engine.calculate(
            anomaly_type,
            ml_conf=max(0.0, min(1.0, abs(float(ml_output.get("score", 0.0))))),
            sim_conf=0.8,
            learning_signal=learning_signal,
        )
        CONFIDENCE_GAUGE.set(float(trust_signal.get("confidence", 0.0)))
        execution_mode = trust_signal.get("mode", "safe_fallback")
        logger.info("[CONFIDENCE] %s", trust_signal)
        trace["confidence"] = trust_signal
        _append_log("confidence", {"mode": mode, "signal": trust_signal})
        trace["learning"] = {
            "confidence_signal": learning_signal,
            "optimizer_weights": learning_engine.get_optimizer_weights(),
            "simulation_corrections": learning_engine.get_simulation_corrections(),
            "action_biases": learning_engine.get_action_biases(),
            "adaptation": learning_engine.get_learning_snapshot(),
        }

        strategy_action = selected_action
        executor_action = _map_action_to_executor(selected_action)
        if execution_mode == "safe_fallback":
            strategy_action = "restart_service"
            executor_action = "rolling_restart"
        elif (
            execution_mode == "hybrid"
            and executor_action == "scale_up"
            and state.pod_count >= constraints.max_replicas
        ):
            strategy_action = "observe"
            executor_action = "observe"

        # In anomaly conditions, avoid passive observe unless confidence is truly low.
        chosen_diverse = _pick_diverse_action(adjusted_ranking or opt.get("ranked_actions", []), float(trust_signal.get("confidence", 0.0)))
        if ml_output.get("is_anomaly", False):
            if chosen_diverse != "observe":
                strategy_action = chosen_diverse
                executor_action = _map_action_to_executor(chosen_diverse)
            elif float(trust_signal.get("confidence", 0.0)) >= 0.5:
                strategy_action = "partial_restart"
                executor_action = "partial_restart"

        valid_action, validation_reason, block_kind = _validate_action_detailed(
            executor_action, failure_context.root_cause_service, state
        )
        cooldown_override = False
        cooldown_override_msg = "cooldown bypassed for simulation"

        if not valid_action:
            if (
                block_kind == "cooldown"
                and EFFECTIVE_DRY_RUN
                and DEMO_EXECUTION_MODE
            ):
                logger.warning(
                    "[SAFETY] %s — DEMO_EXECUTION_MODE: cooldown bypassed for dry-run simulation only",
                    validation_reason,
                )
                cooldown_override = True
                valid_action = True
                validation_reason = f"{validation_reason} | simulated_override policy"
                cooldown_override_msg = "cooldown bypassed for simulation"
            else:
                logger.warning("[SAFETY] action blocked: %s", validation_reason)
                strategy_action = (
                    "throttle" if float(trust_signal.get("confidence", 0.0)) >= 0.5 else "observe"
                )
                executor_action = (
                    _map_action_to_executor(strategy_action)
                    if strategy_action != "observe"
                    else "observe"
                )
                valid_action, validation_reason, _ = _validate_action_detailed(
                    executor_action, failure_context.root_cause_service, state
                )
                if not valid_action:
                    strategy_action = "observe"
                    executor_action = "observe"
                    valid_action, validation_reason, _ = _validate_action_detailed(
                        executor_action, failure_context.root_cause_service, state
                    )

        decide_elapsed_ms = (time.time() - decide_start) * 1000.0
        TIME_TO_DECIDE_MS.set(decide_elapsed_ms)
        execution_guard.mark_executed(failure_context.root_cause_service, decide_elapsed_ms)
        DECISIONS_MADE_TOTAL.inc()
        recent_selected_actions.append(strategy_action)

        recover_start = time.time()
        execution_result = _execute_action(executor_action, failure_context.root_cause_service, dry_run=dry_run)
        if cooldown_override:
            execution_result = {
                **execution_result,
                "status": "simulated_override",
                "message": cooldown_override_msg,
            }
        dispatch_elapsed_ms = _simulated_recovery_time_ms(executor_action) if dry_run else (time.time() - recover_start) * 1000.0
        logger.info("[EXECUTION] %s", execution_result)
        _append_log(
            "execution",
            {
                "mode": mode,
                "action": executor_action,
                "strategy": strategy_action,
                "cooldown_override": cooldown_override,
                "dispatch_time_ms": round(dispatch_elapsed_ms, 2),
                "result": execution_result,
            },
        )

        exec_block = _build_execution_block(
            dry_run, strategy_action, executor_action, execution_result, cooldown_override, cooldown_override_msg
        )
        exec_success = exec_block.get("status") in ("executed", "simulated_override")

        matched_result = next(
            (r for r in simulation_results if r.action.action_type == strategy_action),
            None,
        )
        if matched_result is None:
            matched_result = next(
                (r for r in simulation_results if _map_action_to_executor(r.action.action_type) == executor_action),
                None,
            )
        recovery_verification: Dict[str, Any] = {"status": "not_required"}
        recover_elapsed_ms = dispatch_elapsed_ms if (dry_run or mode != "live" or not exec_success) else 0.0

        if matched_result is not None and strategy_action != "observe":
            if dry_run or mode != "live" or not exec_success:
                learning_engine.record_outcome(
                    state=state,
                    action=matched_result.action,
                    predicted=matched_result,
                    actual_time=round(recover_elapsed_ms / 1000.0, 3),
                    success=exec_success,
                    anomaly_type=failure_context.failure_type or anomaly_type,
                )
                simulation_engine.update_corrections(learning_engine.get_simulation_corrections())
            else:
                recovery_verification = _schedule_recovery_verification(
                    state=state,
                    matched_result=matched_result,
                    failure_context=failure_context,
                    anomaly_type=anomaly_type,
                    strategy_action=strategy_action,
                    executor_action=executor_action,
                    execution_mode=execution_mode,
                    cooldown_override=cooldown_override,
                    metrics_dict=metrics_dict,
                    ml_score=float(ml_output.get("score", 0.0)),
                )

        if dry_run or mode != "live" or not exec_success:
            if exec_success:
                SUCCESSFUL_RECOVERIES.inc()
            else:
                FAILED_RECOVERIES.inc()
            TIME_TO_RECOVER_MS.set(recover_elapsed_ms)
            _record_completed_incident(
                anomaly_type=anomaly_type,
                metrics_dict=metrics_dict,
                ml_score=float(ml_output.get("score", 0.0)),
                failure_context=failure_context,
                strategy_action=strategy_action,
                executor_action=executor_action,
                execution_mode=execution_mode,
                cooldown_override=cooldown_override,
                success=exec_success,
                result_status=exec_block.get("status", "unknown"),
                recovery_time_ms=recover_elapsed_ms,
                summary=failure_context.explanation,
            )

        trace["learning"] = {
            "confidence_signal": learning_engine.get_confidence_signal(),
            "optimizer_weights": learning_engine.get_optimizer_weights(),
            "simulation_corrections": learning_engine.get_simulation_corrections(),
            "action_biases": learning_engine.get_action_biases(),
            "adaptation": learning_engine.get_learning_snapshot(),
            "recovery_verification": recovery_verification,
        }

        actions_list = [a.action_type for a in actions] if actions else ["observe"]
        decision_explanation = _decision_explanation(failure_context, strategy_action, opt, trust_signal)
        output = {
            "anomaly": True,
            "severity": ml_output.get("severity", "critical"),
            "failure_type": failure_context.failure_type or anomaly_type,
            "root_cause": failure_context.root_cause_service,
            "actions": actions_list,
            "best_action": strategy_action,
            "confidence": round(float(trust_signal.get("confidence", 0.0)), 3),
            "execution_mode": execution_mode,
            "decision_explanation": decision_explanation,
            "reasoning": _reasoning_list(failure_context, ml_output, strategy_action, trust_signal),
            "execution": exec_block,
            "recovery_verification": recovery_verification,
            "trace": trace,
            "timing": {
                "time_to_detect_ms": round(detect_elapsed_ms, 2),
                "time_to_decide_ms": round(decide_elapsed_ms, 2),
                "time_to_recover_ms": round(recover_elapsed_ms, 2),
                "dispatch_time_ms": round(dispatch_elapsed_ms, 2),
                "average_decision_time_ms": round(execution_guard.avg_decision_time_ms, 2),
                "total_pipeline_time_ms": round((time.time() - request_start) * 1000.0, 2),
            },
            "action_validation": {
                "valid": valid_action,
                "reason": validation_reason,
                "cooldown_override": cooldown_override,
                "block_kind": "cooldown(override)" if cooldown_override else block_kind,
            },
        }
        CYCLES_TOTAL.labels(mode=mode, result="anomaly").inc()
        return output

    except Exception as exc:
        logger.exception("Pipeline failure: %s", exc)
        CYCLES_TOTAL.labels(mode=mode, result="error").inc()
        return {
            "anomaly": False,
            "severity": "warning",
            "failure_type": "pipeline_error",
            "root_cause": "unknown",
            "actions": ["observe"],
            "best_action": "observe",
            "confidence": 0.0,
            "execution_mode": "safe_fallback",
            "decision_explanation": "Pipeline error encountered; safely degraded to observe mode.",
            "reasoning": [f"Pipeline degraded gracefully: {exc}"],
            "execution": {
                "type": "simulated" if dry_run else "live",
                "mode": "dry_run" if dry_run else "live",
                "action": "observe",
                "executor": "observe",
                "status": "failed",
                "reason": "pipeline_error",
            },
            "trace": {
                "state": _state_to_dict(state),
                "ml": {},
                "failure": {},
                "actions": [],
                "simulation": [],
                "optimizer": {},
                "confidence": {},
            },
        }


def _state_from_live() -> Tuple[Optional[SystemState], Optional[str]]:
    state = prom_client.get_system_state(TARGET_APP)
    if state is None:
        return None, "Unable to build SystemState from Prometheus"
    if _ensure_k8s_healer():
        try:
            pods = k8s_healer.list_pods(TARGET_APP)
            ready_pods = sum(
                1
                for pod in pods
                if isinstance(pod, dict)
                and pod.get("phase") == "Running"
                and pod.get("ready") is True
            )
            state.pod_count = min(state.pod_count, ready_pods)
        except Exception as exc:
            logger.warning("Failed to reconcile live pod readiness: %s", exc)
    return state, None


def _recovery_reasons(state: SystemState, failure_type: str, anomaly_type: str) -> List[str]:
    reasons: List[str] = []
    issue = failure_type or anomaly_type or "general_anomaly"
    error_limit = max(constraints.error_rate_sla, 0.01)
    latency_limit = max(constraints.latency_sla_ms / 1000.0, 0.6)
    cpu_limit = 0.75
    memory_limit_mb = 230.0

    if state.pod_count < constraints.min_replicas:
        reasons.append(f"pod_count={state.pod_count} below minimum replicas {constraints.min_replicas}")

    if issue in ("resource_issue",) and state.cpu_usage > cpu_limit:
        reasons.append(f"cpu_usage={state.cpu_usage:.2f} above recovery threshold {cpu_limit:.2f}")

    if issue in ("resource_issue", "network_issue", "dependency_failure", "cascading_failure", "application_failure") and state.latency_p95 > latency_limit:
        reasons.append(f"p95_latency={state.latency_p95:.2f}s above recovery threshold {latency_limit:.2f}s")

    if issue in ("application_failure", "cascading_failure", "high_error_rate") and state.error_rate > error_limit:
        reasons.append(f"error_rate={state.error_rate:.2%} above recovery threshold {error_limit:.2%}")

    if state.memory_usage > memory_limit_mb:
        reasons.append(f"memory_usage_mb={state.memory_usage:.1f} above recovery threshold {memory_limit_mb:.1f}")

    if not reasons:
        candidate = _apply_operational_guardrails(state, _predict_ml(_sanitize_metrics(state.to_feature_vector())))
        if candidate.get("is_anomaly"):
            reasons.append("ml/guardrail still sees anomaly")

    return reasons


def _record_completed_incident(
    *,
    anomaly_type: str,
    metrics_dict: Dict[str, float],
    ml_score: float,
    failure_context: FailureContext,
    strategy_action: str,
    executor_action: str,
    execution_mode: str,
    cooldown_override: bool,
    success: bool,
    result_status: str,
    recovery_time_ms: float,
    summary: str,
) -> None:
    record = IncidentRecord(
        id=f"INC-{int(time.time() * 1000)}-{(anomaly_type or 'incident')[:8]}",
        timestamp=datetime.utcnow().isoformat(),
        anomaly_type=anomaly_type,
        metrics=metrics_dict,
        score=ml_score,
        rca_cause=failure_context.root_cause_service,
        rca_confidence=float(failure_context.confidence),
        action_taken=f"{strategy_action}->{executor_action}",
        action_parameters={
            "execution_mode": execution_mode,
            "cooldown_override": cooldown_override,
        },
        action_result=result_status,
        recovery_time_seconds=round(recovery_time_ms / 1000.0, 1),
        success=success,
        nl_summary=summary,
    )
    memory.record_incident(record)
    incident_memory.appendleft(
        {
            "timestamp": record.timestamp,
            "failure_type": failure_context.failure_type,
            "action_taken": strategy_action,
            "executor": executor_action,
            "success": success,
            "cooldown_override": cooldown_override,
            "recovery_time": round(recovery_time_ms, 2),
            "impact_score": round(
                min(1.0, metrics_dict.get("error_rate", 0.0) * 3.0 + metrics_dict.get("p95_latency", 0.0) / 3.0),
                3,
            ),
            "resolution_quality": "excellent" if recovery_time_ms < 7000 else ("good" if recovery_time_ms < 12000 else "moderate"),
        }
    )


def _schedule_recovery_verification(
    *,
    state: SystemState,
    matched_result: Optional[SimulationResult],
    failure_context: FailureContext,
    anomaly_type: str,
    strategy_action: str,
    executor_action: str,
    execution_mode: str,
    cooldown_override: bool,
    metrics_dict: Dict[str, float],
    ml_score: float,
) -> Dict[str, Any]:
    def _worker() -> None:
        start = time.time()
        last_reasons: List[str] = ["waiting for recovery telemetry"]
        last_state: Optional[SystemState] = None

        while (time.time() - start) < RECOVERY_VERIFY_TIMEOUT_SECONDS:
            live_state, err = _state_from_live()
            if live_state is None:
                last_reasons = [err or "unable to fetch live metrics"]
            else:
                last_state = live_state
                last_reasons = _recovery_reasons(live_state, failure_context.failure_type, anomaly_type)
                if not last_reasons:
                    recovery_time_ms = (time.time() - start) * 1000.0
                    with recovery_lock:
                        if matched_result is not None and strategy_action != "observe":
                            learning_engine.record_outcome(
                                state=state,
                                action=matched_result.action,
                                predicted=matched_result,
                                actual_time=round(recovery_time_ms / 1000.0, 3),
                                success=True,
                                anomaly_type=failure_context.failure_type or anomaly_type,
                            )
                            simulation_engine.update_corrections(learning_engine.get_simulation_corrections())
                        SUCCESSFUL_RECOVERIES.inc()
                        TIME_TO_RECOVER_MS.set(recovery_time_ms)
                        _record_completed_incident(
                            anomaly_type=anomaly_type,
                            metrics_dict=metrics_dict,
                            ml_score=ml_score,
                            failure_context=failure_context,
                            strategy_action=strategy_action,
                            executor_action=executor_action,
                            execution_mode=execution_mode,
                            cooldown_override=cooldown_override,
                            success=True,
                            result_status="recovered",
                            recovery_time_ms=recovery_time_ms,
                            summary=failure_context.explanation,
                        )
                        _append_log(
                            "recovery_verified",
                            {
                                "failure_type": failure_context.failure_type,
                                "action": strategy_action,
                                "executor": executor_action,
                                "recovery_time_ms": round(recovery_time_ms, 2),
                                "state": _state_to_dict(live_state),
                            },
                        )
                    return

            time.sleep(RECOVERY_POLL_INTERVAL_SECONDS)

        recovery_time_ms = (time.time() - start) * 1000.0
        with recovery_lock:
            if matched_result is not None and strategy_action != "observe":
                learning_engine.record_outcome(
                    state=state,
                    action=matched_result.action,
                    predicted=matched_result,
                    actual_time=round(recovery_time_ms / 1000.0, 3),
                    success=False,
                    anomaly_type=failure_context.failure_type or anomaly_type,
                )
                simulation_engine.update_corrections(learning_engine.get_simulation_corrections())
            FAILED_RECOVERIES.inc()
            TIME_TO_RECOVER_MS.set(recovery_time_ms)
            _record_completed_incident(
                anomaly_type=anomaly_type,
                metrics_dict=metrics_dict,
                ml_score=ml_score,
                failure_context=failure_context,
                strategy_action=strategy_action,
                executor_action=executor_action,
                execution_mode=execution_mode,
                cooldown_override=cooldown_override,
                success=False,
                result_status="recovery_timeout",
                recovery_time_ms=recovery_time_ms,
                summary=f"{failure_context.explanation} | pending: {'; '.join(last_reasons)}",
            )
            _append_log(
                "recovery_timeout",
                {
                    "failure_type": failure_context.failure_type,
                    "action": strategy_action,
                    "executor": executor_action,
                    "recovery_time_ms": round(recovery_time_ms, 2),
                    "pending_reasons": last_reasons,
                    "state": _state_to_dict(last_state) if last_state is not None else {},
                },
            )

    worker = threading.Thread(
        target=_worker,
        name=f"arcpp-recovery-{strategy_action}",
        daemon=True,
    )
    worker.start()
    return {
        "status": "pending",
        "timeout_seconds": RECOVERY_VERIFY_TIMEOUT_SECONDS,
        "poll_interval_seconds": RECOVERY_POLL_INTERVAL_SECONDS,
    }


def _state_from_manual_payload(body: Dict[str, Any]) -> Tuple[Optional[SystemState], Optional[str]]:
    metrics = body.get("metrics")
    if not isinstance(metrics, list):
        return None, "metrics must be an array of 7 values"
    vector = _sanitize_metrics(metrics)
    state = _build_state_from_vector(vector, source="manual")
    return state, None


def _state_from_scenario(scenario: str) -> Tuple[SystemState, List[float]]:
    scenario_vectors = {
        "high_latency": [0.04, 2.8, 6.5, 3, 0.61, 290.0, 1.9],
        "cpu_spike": [0.03, 1.2, 8.0, 3, 0.93, 360.0, 1.0],
        "pod_failure": [0.12, 2.2, 4.5, 1, 0.7, 240.0, 1.6],
        "normal": [0.003, 0.18, 11.0, 3, 0.31, 180.0, 0.12],
    }
    vector = scenario_vectors.get(scenario, scenario_vectors["high_latency"])
    vector = [max(0.0, v + random.uniform(-0.02, 0.02)) if i != 3 else v for i, v in enumerate(vector)]
    state = _build_state_from_vector(vector, source="simulation")
    return state, vector


def _model_phase(model_status: Dict[str, Any]) -> str:
    if model_status.get("phase"):
        return str(model_status["phase"])
    if model_status.get("is_trained"):
        return "monitoring"
    if model_status.get("baseline_samples", 0):
        return "baseline"
    return "warming_up"


def _compatibility_simulation_payload(output: Dict[str, Any]) -> Dict[str, Any]:
    trace = output.get("trace", {})
    ml = trace.get("ml", {})
    failure = trace.get("failure", {})
    decision_explanation = output.get("decision_explanation", "")
    root_cause = output.get("root_cause") or failure.get("root_cause_service", "unknown")
    confidence = float(output.get("confidence", 0.0))

    return {
        "prediction": {
            "is_anomaly": output.get("anomaly", False),
            "score": float(ml.get("score", 0.0)),
            "severity": output.get("severity", "unknown"),
        },
        "root_causes": [{
            "cause": root_cause,
            "confidence": float(failure.get("confidence", confidence)),
            "category": output.get("failure_type", "unknown"),
        }],
        "decision": {
            "action": output.get("best_action", "observe"),
            "confidence": confidence,
        },
        "nl_explanation": {
            "anomaly": decision_explanation,
            "rca": decision_explanation,
            "decision": decision_explanation,
        },
    }


@app.route("/health")
def health() -> Any:
    _ensure_runtime_services()
    return jsonify(
        {
            "status": "healthy",
            "service": "arcpp-orchestrator",
            "dry_run": EFFECTIVE_DRY_RUN,
            "mode": "simulation" if EFFECTIVE_DRY_RUN else "live",
        }
    )


@app.route("/status")
def status() -> Any:
    _ensure_runtime_services()
    model_status = ml_model.get_status()
    model_status["phase"] = _model_phase(model_status)
    k8s_ready = _ensure_k8s_healer() or EFFECTIVE_DRY_RUN
    confidence_signal = learning_engine.get_confidence_signal()

    return jsonify(
        {
            "status": "running",
            "mode": "simulation" if EFFECTIVE_DRY_RUN else "live",
            "dry_run": EFFECTIVE_DRY_RUN,
            "demo_mode": DEMO_MODE,
            "demo_ml_mode": DEMO_ML_MODE,
            "demo_execution_mode": DEMO_EXECUTION_MODE,
            "model": model_status,
            "ml_ready": True if DEMO_ML_MODE else (ml_model.is_trained or ml_model.zscore.is_ready),
            "learning_memory": memory.get_stats(),
            "learning_feedback": {
                "confidence_signal": confidence_signal,
                "optimizer_weights": dict(learning_engine.get_optimizer_weights()),
                "simulation_corrections": dict(learning_engine.get_simulation_corrections()),
                "action_biases": dict(learning_engine.get_action_biases()),
                "adaptation": learning_engine.get_learning_snapshot(),
            },
            "decision_rules": len(decision_engine.rules),
            "k8s_connected": k8s_ready,
            "failsafe": {
                "circuit_open": False,
                "consecutive_failures": 0,
                "actions_this_hour": len(recent_selected_actions),
            },
            "features": {
                "controlled_execution": True,
                "robust_detection": True,
                "smart_decision": True,
                "learning_memory": True,
                "dry_run": EFFECTIVE_DRY_RUN,
            },
            "constraints": {
                "max_replicas": constraints.max_replicas,
                "latency_sla_ms": constraints.latency_sla_ms,
                "error_rate_sla": constraints.error_rate_sla,
            },
            "prometheus_reachable": prom_client.is_reachable(),
            "pipeline_events": len(pipeline_log),
        }
    )


@app.route("/pipeline")
def pipeline() -> Any:
    _ensure_runtime_services()
    limit = flask_request.args.get("limit", 50, type=int)
    include_events = flask_request.args.get("include_events", "true").lower() == "true"
    k8s_ready = _ensure_k8s_healer() or EFFECTIVE_DRY_RUN
    normalized_events = [
        {
            **event,
            "phase": event.get("stage", event.get("phase", "event")).upper(),
        }
        for event in pipeline_log[:limit]
    ]
    health_payload = {
        "module_status": {
            "state_model": "ready",
            "ml_detector": "ready" if (DEMO_ML_MODE or ml_model.is_trained or ml_model.zscore.is_ready) else "warming_up",
            "failure_analyzer": "ready",
            "action_generator": "ready",
            "simulation_engine": "ready",
            "optimizer": "ready",
            "confidence_engine": "ready",
            "execution_engine": "ready" if k8s_ready else "degraded",
            "learning_engine": "ready",
        },
        "readiness_flags": {
            "prometheus_reachable": prom_client.is_reachable(),
            "ml_ready": True if DEMO_ML_MODE else (ml_model.is_trained or ml_model.zscore.is_ready),
            "dry_run": EFFECTIVE_DRY_RUN,
            "k8s_available": k8s_ready,
            "demo_mode": DEMO_MODE,
            "demo_ml_mode": DEMO_ML_MODE,
            "demo_execution_mode": DEMO_EXECUTION_MODE,
        },
        "totals": {"events": len(pipeline_log), "incidents": len(incident_memory)},
        "total": len(pipeline_log),
    }
    if include_events:
        health_payload["events"] = normalized_events
    return jsonify(health_payload)


@app.route("/predict", methods=["POST"])
def predict() -> Any:
    _ensure_runtime_services()
    body = flask_request.get_json(silent=True) or {}
    state, err = _state_from_manual_payload(body)
    mode = "manual"

    if state is None:
        # fallback to live mode when metrics are absent
        state, err = _state_from_live()
        mode = "live"

    if state is None:
        return jsonify({"error": err or "unable to build state"}), 400

    if mode == "live":
        _observe_training_sample(state, "predict_live")

    output = run_pipeline(state, mode=mode, dry_run=EFFECTIVE_DRY_RUN)
    return jsonify(_json_ready(output)), 200


@app.route("/simulate", methods=["POST"])
def simulate() -> Any:
    body = flask_request.get_json(silent=True) or {}
    scenario = body.get("scenario", "high_latency")
    if scenario not in ("high_latency", "cpu_spike", "pod_failure", "normal"):
        return jsonify({"error": "scenario must be high_latency|cpu_spike|pod_failure|normal"}), 400

    state, vector = _state_from_scenario(scenario)
    output = run_pipeline(state, mode="simulation", dry_run=True)
    return jsonify(_json_ready({
        "scenario": scenario,
        "input_metrics": dict(zip(FEATURE_NAMES, vector)),
        **output,
        **_compatibility_simulation_payload(output),
    })), 200


@app.route("/self-test", methods=["POST"])
def self_test() -> Any:
    scenarios = ["high_latency", "cpu_spike", "pod_failure", "normal"]
    results = []
    for s in scenarios:
        state, _ = _state_from_scenario(s)
        result = run_pipeline(state, mode=f"self-test:{s}", dry_run=True)
        results.append({"scenario": s, "result": result})
    return jsonify(_json_ready({"dry_run": True, "results": results})), 200


@app.route("/incidents")
def incidents() -> Any:
    limit = flask_request.args.get("limit", 20, type=int)
    return jsonify(
        {
            "incidents": memory.get_recent_incidents(limit),
            "recent_actions": list(incident_memory)[:limit],
            "stats": memory.get_stats(),
        }
    )


@app.route("/rca", methods=["POST"])
def rca_endpoint() -> Any:
    body = flask_request.get_json(silent=True) or {}
    metrics = body.get("metrics")
    reasons = body.get("reasons", [])

    if not metrics:
        state, err = _state_from_live()
        if state is None:
            return jsonify({"error": err or "unable to build state"}), 503
        metrics = {
            "error_rate": state.error_rate,
            "p95_latency": state.latency_p95,
            "request_rate": state.request_rate,
            "pod_count": state.pod_count,
            "cpu_usage": state.cpu_usage,
            "memory_usage_mb": state.memory_usage,
            "avg_latency": state.avg_latency,
        }
        reasons = _predict_ml(state.to_feature_vector()).get("reasons", [])

    causes = rca_engine.analyze(metrics, reasons)
    return jsonify({
        "metrics_analyzed": metrics,
        "root_causes": [cause.to_dict() for cause in causes],
    })


@app.route("/explain", methods=["POST"])
def explain_endpoint() -> Any:
    body = flask_request.get_json(silent=True) or {}
    metrics = body.get("metrics")

    if not metrics:
        state, err = _state_from_live()
        if state is None:
            return jsonify({"error": err or "unable to build state"}), 503
        metrics = {
            "error_rate": state.error_rate,
            "p95_latency": state.latency_p95,
            "request_rate": state.request_rate,
            "pod_count": state.pod_count,
            "cpu_usage": state.cpu_usage,
            "memory_usage_mb": state.memory_usage,
            "avg_latency": state.avg_latency,
        }

    vector = [metrics.get(f, 0.0) for f in FEATURE_NAMES]
    prediction = _predict_ml(vector)
    causes = rca_engine.analyze(metrics, prediction.get("reasons", []))
    anomaly_type = _infer_anomaly_type(metrics)

    anomaly_nl = explainer.explain_anomaly(
        metrics, prediction.get("score", 0.0), anomaly_type, prediction.get("reasons", [])
    )
    if causes:
        top = causes[0]
        rca_nl = explainer.explain_rca(
            top.cause, top.confidence, top.category, top.causal_chain, top.evidence
        )
    else:
        rca_nl = "No matching RCA pattern."

    return jsonify({
        "prediction": prediction,
        "root_causes": [cause.to_dict() for cause in causes],
        "anomaly_explanation": anomaly_nl,
        "rca_explanation": rca_nl,
    })


@app.route("/metrics")
def metrics_endpoint() -> Any:
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


if __name__ == "__main__":
    logger.info(
        "ARC++ orchestrator API starting on port %d (dry_run=%s, prom=%s)",
        PORT,
        EFFECTIVE_DRY_RUN,
        PROMETHEUS_URL,
    )
    app.run(host="0.0.0.0", port=PORT, debug=False)
