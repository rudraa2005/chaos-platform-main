"""
Anomaly Detector Service
========================
Flask HTTP server + background monitoring thread.

Lifecycle:
  1. STARTUP phase    — try to load saved model (skip baseline if found)
  2. BASELINE phase   — collects normal metrics for ~10 minutes
  3. TRAINING phase   — fits the Isolation Forest model
  4. MONITORING phase — continuous 30s-interval anomaly checks
    └─ periodic retraining every RETRAIN_INTERVAL cycles

When an anomaly is detected, it POSTs an alert to the healer service.

Models:
  - Z-Score fallback:  ready after ~5 baseline samples (immediate coverage)
  - Isolation Forest:  ready after full baseline (~40 samples)
  - LSTM sequence:     ready after 10 monitoring cycles (temporal patterns)
  - Ensemble:          combines all available models
"""

import os
import sys
import time
import threading
import logging
from datetime import datetime
from typing import Optional

from flask import Flask, jsonify, request
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST
import requests as http_requests

from metrics_client import PrometheusClient
from model import AnomalyModel, FEATURE_NAMES, SEVERITY_CRITICAL, SEVERITY_EMERGENCY

# Add parent directory to path to import core architecture
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from state_model import SystemState
from ml_engine import MLEngine
from failure_analyzer import FailureAnalyzer
from action_generator import ActionGenerator
from simulation_engine import SimulationEngine
from optimizer import Optimizer
from confidence_engine import ConfidenceEngine
from execution_engine import ExecutionEngine
from learning_engine import LearningEngine
from orchestrator import Orchestrator

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s"
)
logger = logging.getLogger("anomaly-detector")

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus-svc:9090")
HEALER_URL = os.getenv("HEALER_URL", "http://healer-svc:8082")
TARGET_APP = os.getenv("TARGET_APP", "backend")

# Timing
BASELINE_INTERVAL = int(os.getenv("BASELINE_INTERVAL", "15"))   # seconds between baseline samples
BASELINE_COUNT = int(os.getenv("BASELINE_COUNT", "40"))          # samples before training (~10 min)
MONITOR_INTERVAL = int(os.getenv("MONITOR_INTERVAL", "30"))      # seconds between anomaly checks

# ML settings
CONTAMINATION = float(os.getenv("CONTAMINATION", "0.1"))
ANOMALY_THRESHOLD = float(os.getenv("ANOMALY_THRESHOLD", "-0.3"))

# Model persistence
MODEL_PATH = os.getenv("MODEL_PATH", "/data/anomaly_model.joblib")
DRY_RUN = os.getenv("DRY_RUN", "true").lower() == "true"

# Retraining
RETRAIN_INTERVAL = int(os.getenv("RETRAIN_INTERVAL", "100"))    # cycles between retraining

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------
prom = PrometheusClient(base_url=PROMETHEUS_URL)
model = AnomalyModel(
    contamination=CONTAMINATION,
    baseline_size=BASELINE_COUNT,
    anomaly_threshold=ANOMALY_THRESHOLD,
)

# ── ARC++ Intelligence Stack Initialization ──
class HealerClient:
    """Compatibility client to talk to the legacy healer service."""
    def __init__(self, url): self.url = url
    def execute(self, action, target, incident_id):
        # Implementation of the original POST send_alert_to_healer logic
        try:
            resp = http_requests.post(f"{self.url}/heal", json={"action": action, "target": target, "incident_id": incident_id}, timeout=5)
            return {"status": "success" if resp.ok else "failed", "message": resp.text}
        except Exception as e: return {"status": "error", "message": str(e)}
    # Mock other methods for ExecutionEngine compatibility
    def rolling_restart(self, t): return self.execute("rolling_restart", t, "manual")
    def scale(self, t, r): return self.execute("scale_up", t, "manual")
    def restart_pod(self, t): return self.execute("restart_pod", t, "manual")

ml_engine = MLEngine(model)
failure_analyzer = FailureAnalyzer()
action_generator = ActionGenerator()
simulation_engine = SimulationEngine()
optimizer = Optimizer()
confidence_engine = ConfidenceEngine()
execution_engine = ExecutionEngine(HealerClient(HEALER_URL))
learning_engine = LearningEngine()

orchestrator = Orchestrator(
    ml_engine, failure_analyzer, action_generator, 
    simulation_engine, optimizer, confidence_engine, 
    execution_engine, learning_engine,
    dry_run=DRY_RUN
)

# State
current_phase = "INITIALIZING"  # INITIALIZING → BASELINE → TRAINING → MONITORING
anomaly_history: list[dict] = []
recent_normal_samples: list[list[float]] = []  # for sliding window retraining
cooldown_until = 0.0  # Unix timestamp for healing cooldown
last_state: Optional[SystemState] = None

# ---------------------------------------------------------------------------
# Prometheus metrics (about the detector itself)
# ---------------------------------------------------------------------------
ANOMALIES_DETECTED = Counter(
    "anomalies_detected_total",
    "Total anomalies detected",
    ["target_app", "severity"]
)
DETECTOR_PHASE = Gauge(
    "detector_phase_info",
    "Current detector phase (0=init, 1=baseline, 2=training, 3=monitoring)"
)
ANOMALY_SCORE = Gauge(
    "anomaly_score",
    "Latest anomaly score from the model",
    ["target_app"]
)
HEALER_ALERTS_SENT = Counter(
    "healer_alerts_sent_total",
    "Alerts sent to the healer service"
)
ZSCORE_READY = Gauge(
    "zscore_model_ready",
    "Z-score fallback model readiness (0/1)"
)
LSTM_READY = Gauge(
    "lstm_model_ready",
    "LSTM sequence model readiness (0/1)"
)
IF_READY = Gauge(
    "isolation_forest_trained",
    "Isolation Forest model trained (0/1)"
)
MTTD_GAUGE = Gauge(
    "mean_time_to_detect_seconds",
    "Mean Time To Detect anomalies in seconds"
)


# ---------------------------------------------------------------------------
# Health gate — verify system is healthy before baseline
# ---------------------------------------------------------------------------
def check_system_health() -> bool:
    """
    Verify the target application is healthy before collecting baseline.
    This prevents collecting anomalous data as 'normal' baseline.
    """
    try:
        # Check if backend /health returns healthy
        state = prom.get_system_state(TARGET_APP)
        if state is None:
            return False

        if state.error_rate > 0.1:
            logger.warning("System unhealthy: error_rate=%.4f (> 0.1)", state.error_rate)
            return False
        if state.pod_count < 1:
            logger.warning("System unhealthy: pod_count=%d (< 1)", state.pod_count)
            return False

        return True
    except Exception as e:
        logger.error("Health check failed: %s", e)
        return False


# ---------------------------------------------------------------------------
# Alert logic
# ---------------------------------------------------------------------------
# Legacy alert functions removed — now handled by Orchestrator/ExecutionEngine


# ---------------------------------------------------------------------------
# Background monitoring loop
# ---------------------------------------------------------------------------
def monitoring_loop():
    """Main monitoring loop — runs in a background thread."""
    global current_phase

    logger.info("Monitoring loop started")

    # ── Phase 0: Try loading saved model ──
    current_phase = "INITIALIZING"
    DETECTOR_PHASE.set(0)

    loaded = model.load_model(MODEL_PATH)
    if loaded:
        logger.info("✅ Loaded saved model — skipping baseline, going to MONITORING")
        IF_READY.set(1)
        ZSCORE_READY.set(1 if model.zscore.is_ready else 0)
        # Jump to monitoring
        current_phase = "MONITORING"
        DETECTOR_PHASE.set(3)
    else:
        # ── Phase 1: Wait for Prometheus ──
        logger.info("Waiting for Prometheus at %s ...", PROMETHEUS_URL)

        while not prom.is_reachable():
            time.sleep(5)
        logger.info("Prometheus is reachable!")

        # ── Health gate: wait for system to be healthy ──
        logger.info("Checking system health before baseline collection...")
        health_checks = 0
        while not check_system_health():
            health_checks += 1
            if health_checks % 4 == 0:
                logger.warning("System not healthy after %d checks, still waiting...",
                               health_checks)
            time.sleep(15)
        logger.info("✅ System is healthy — starting baseline collection")

        # ── Phase 2: Collect baseline (~10 minutes) ──
        current_phase = "BASELINE"
        DETECTOR_PHASE.set(1)
        logger.info("BASELINE phase: collecting %d samples (every %ds, ~%d min)...",
                     BASELINE_COUNT, BASELINE_INTERVAL,
                     BASELINE_COUNT * BASELINE_INTERVAL // 60)

        while not model.has_enough_baseline():
            vector = prom.get_metric_vector(TARGET_APP)
            if vector is not None:
                count = model.collect_baseline(vector)

                # Log feature values
                feature_str = " ".join(
                    f"{name}={val:.4f}" for name, val in zip(FEATURE_NAMES, vector)
                )
                logger.info("Baseline %d/%d: %s", count, BASELINE_COUNT, feature_str)

                # Update sub-model readiness gauges
                ZSCORE_READY.set(1 if model.zscore.is_ready else 0)
                LSTM_READY.set(1 if model.lstm.is_ready else 0)
            else:
                logger.warning("Could not fetch metrics, retrying...")
            time.sleep(BASELINE_INTERVAL)

        # ── Phase 3: Train ──
        current_phase = "TRAINING"
        DETECTOR_PHASE.set(2)
        logger.info("TRAINING phase: fitting Isolation Forest on %d samples...",
                     len(model.baseline_data))

        success = model.train()
        if not success:
            logger.error("Model training failed! Falling back to baseline re-collection.")
            model.baseline_data.clear()
            current_phase = "BASELINE"
            DETECTOR_PHASE.set(1)
            return monitoring_loop()  # retry

        IF_READY.set(1)

        # Save model after training
        if model.save_model(MODEL_PATH):
            logger.info("Model persisted to %s", MODEL_PATH)

        current_phase = "MONITORING"
        DETECTOR_PHASE.set(3)

    # ── Phase 4: Monitor ──
    logger.info("MONITORING phase: checking every %ds (threshold=%.2f)",
                MONITOR_INTERVAL, ANOMALY_THRESHOLD)

    consecutive_anomalies = 0
    cycle_count = 0

    while True:
        try:
            # Check cooldown from healing feedback loop
            if time.time() < cooldown_until:
                logger.debug("In healing cooldown phase (%.1fs remaining) — skipping detection.", cooldown_until - time.time())
                time.sleep(MONITOR_INTERVAL)
                continue

            # Fetch structured system state
            global last_state
            current_state = prom.get_system_state(TARGET_APP, prev_state=last_state)
            if current_state is None:
                logger.warning("Metrics unavailable, skipping cycle")
                time.sleep(MONITOR_INTERVAL)
                continue
            
            # ── RUN FULL ARC++ PIPELINE ──
            arc_decision = orchestrator.process(current_state, TARGET_APP)
            ml_result = arc_decision["ml"]
            
            ANOMALY_SCORE.labels(target_app=TARGET_APP).set(ml_result["score"])

            if ml_result["is_anomaly"]:
                consecutive_anomalies += 1
                severity = ml_result.get("severity", "warning")
                
                # Update gauges and history
                ANOMALIES_DETECTED.labels(target_app=TARGET_APP, severity=severity).inc()
                
                logger.warning(
                    "🚨 ARC++ DETECTED: %s | Best Action: %s | Confidence: %.2f",
                    arc_decision["failure_type"], arc_decision["best_action"], arc_decision["confidence"]
                )

                # Store in history
                entry = {
                    "timestamp": datetime.utcnow().isoformat(),
                    "consecutive": consecutive_anomalies,
                    **arc_decision,
                }
                anomaly_history.insert(0, entry)
                if len(anomaly_history) > 100:
                    anomaly_history.pop()

                # Monitoring readiness
                ZSCORE_READY.set(1 if model.zscore.is_ready else 0)
                LSTM_READY.set(1 if model.lstm.is_ready else 0)
                
                # Handle debouncing if needed, but orchestrator already manages execution frequency/trust

            else:
                if consecutive_anomalies > 0:
                    logger.info(
                        "✅ RECOVERED — score=%.4f (was anomalous for %d cycles)",
                        result["score"], consecutive_anomalies
                    )
                consecutive_anomalies = 0

                # Collect normal samples for sliding window retraining
                recent_normal_samples.append(vector)
                if len(recent_normal_samples) > 200:
                    recent_normal_samples.pop(0)

            # ── Periodic retraining (concept drift adaptation) ──
            cycle_count += 1
            if (cycle_count % RETRAIN_INTERVAL == 0
                    and len(recent_normal_samples) >= 20):
                logger.info("🔄 Periodic retraining (cycle %d)...", cycle_count)
                if model.retrain_with_recent(recent_normal_samples):
                    model.save_model(MODEL_PATH)
                    recent_normal_samples.clear()

            # Update last known state for next cycle
            last_state = current_state

        except Exception as e:
            logger.error("Monitoring error: %s", e)

        time.sleep(MONITOR_INTERVAL)


# ---------------------------------------------------------------------------
# Flask API Routes
# ---------------------------------------------------------------------------
@app.route("/health")
def health():
    return jsonify({
        "status": "healthy",
        "service": "anomaly-detector",
        "phase": current_phase,
        "timestamp": datetime.utcnow().isoformat(),
    })


@app.route("/status")
def status():
    """Full status of the anomaly detector."""
    return jsonify({
        "phase": current_phase,
        "model": model.get_status(),
        "prometheus_reachable": prom.is_reachable(),
        "target_app": TARGET_APP,
        "config": {
            "monitor_interval": MONITOR_INTERVAL,
            "baseline_interval": BASELINE_INTERVAL,
            "baseline_count": BASELINE_COUNT,
            "contamination": CONTAMINATION,
            "anomaly_threshold": ANOMALY_THRESHOLD,
            "retrain_interval": RETRAIN_INTERVAL,
            "model_path": MODEL_PATH,
        },
    })


@app.route("/predict", methods=["POST"])
def predict():
    """
    Manual prediction endpoint.
    Body: { "metrics": [error_rate, p95, rps, pods, cpu, mem, avg_lat] }
    Or empty body to use live Prometheus metrics.
    """
    body = request.get_json(silent=True) or {}

    if "metrics" in body:
        # Mock a system state from raw metrics for a manual call
        # [error_rate, p95, rps, pods, cpu, mem, avg_lat]
        m = body["metrics"]
        # Ensure we have at least 6 features for SystemState
        if len(m) < 6:
            return jsonify({"error": "Need at least 6 metrics: [err, p95, rps, pods, cpu, mem]"}), 400
            
        state = SystemState(
            error_rate=float(m[0]),
            latency_p95=float(m[1]),
            request_rate=float(m[2]),
            pod_count=int(m[3]),
            cpu_usage=float(m[4]),
            memory_usage=float(m[5]),
            avg_latency=float(m[6]) if len(m) > 6 else float(m[1])
        )
    else:
        state = prom.get_system_state(TARGET_APP)
        if state is None:
            return jsonify({"error": "cannot fetch live metrics"}), 503

    # Use full pipeline for prediction
    logger.info("[API] Manual prediction requested for state: %s", state)
    result = orchestrator.process(state, TARGET_APP)
    return jsonify(result)


@app.route("/simulate", methods=["POST"])
def simulate():
    """
    Simulation mode for demo.
    Body: { "scenario": "high_latency" | "cpu_spike" | "pod_failure" }
    Generates synthetic SystemState and runs pipeline.
    """
    body = request.get_json(silent=True) or {}
    scenario = body.get("scenario", "high_latency")
    
    logger.info("[SIMULATE] Triggering synthetic scenario: %s", scenario)
    
    if scenario == "high_latency":
        state = SystemState(error_rate=0.01, latency_p95=2.8, request_rate=120, 
                           pod_count=2, cpu_usage=0.45, memory_usage=512)
    elif scenario == "cpu_spike":
        state = SystemState(error_rate=0.02, latency_p95=0.9, request_rate=180, 
                           pod_count=2, cpu_usage=0.96, memory_usage=1024)
    elif scenario == "pod_failure":
        state = SystemState(error_rate=0.18, latency_p95=0.4, request_rate=30, 
                           pod_count=1, cpu_usage=0.15, memory_usage=256)
    else:
        # Normal
        state = SystemState(error_rate=0.001, latency_p95=0.15, request_rate=100, 
                           pod_count=2, cpu_usage=0.3, memory_usage=400)

    result = orchestrator.process(state, TARGET_APP)
    return jsonify({
        "scenario": scenario,
        "injected_state": {
            "error_rate": state.error_rate,
            "p95_latency": state.latency_p95,
            "cpu_usage": state.cpu_usage,
            "pod_count": state.pod_count
        },
        "pipeline_result": result
    })


@app.route("/history")
def history():
    """Recent anomaly detections."""
    limit = request.args.get("limit", 20, type=int)
    return jsonify({
        "anomalies": anomaly_history[:limit],
        "total": len(anomaly_history),
    })


@app.route("/baseline")
def baseline():
    """View collected baseline data."""
    return jsonify({
        "phase": current_phase,
        "samples": len(model.baseline_data),
        "required": model.baseline_size,
        "data": model.baseline_data[-10:],  # last 10 samples
        "feature_names": FEATURE_NAMES,
    })


@app.route("/mttd")
def mttd():
    """Mean Time To Detect statistics."""
    return jsonify(model.get_mttd_stats())


@app.route("/chaos/start", methods=["POST"])
def chaos_start():
    """
    Notify the detector that chaos injection has started.
    This starts the MTTD timer.
    """
    model.mark_chaos_start()
    return jsonify({
        "status": "ok",
        "message": "MTTD timer started",
        "timestamp": datetime.utcnow().isoformat(),
    })


@app.route("/retrain", methods=["POST"])
def retrain():
    """
    Manually trigger model retraining with recent normal samples.
    """
    if not recent_normal_samples:
        return jsonify({"error": "no recent normal samples available"}), 400

    success = model.retrain_with_recent(recent_normal_samples)
    if success:
        model.save_model(MODEL_PATH)
        recent_normal_samples.clear()
        return jsonify({"status": "retrained", "message": "Model retrained and saved"})
    else:
        return jsonify({"error": "retraining failed"}), 500


@app.route("/feedback", methods=["POST"])
def feedback():
    """
    Feedback loop from the Healer service.
    When a healing action is executed, it POSTs here. We enter a 60s cooldown
    to prevent detecting the healing operation itself (like pod restarts) as a new anomaly.
    """
    global cooldown_until, consecutive_anomalies
    
    body = request.get_json(silent=True) or {}
    logger.info("Feedback received from Healer: %s. Entering 60s cooldown.", body.get("action", "unknown"))
    
    # 60 second cooldown where monitoring loop skips execution
    cooldown_until = time.time() + 60.0
    
    # Reset streak counters since we just healed
    consecutive_anomalies = 0
    
    return jsonify({
        "status": "acknowledged", 
        "cooldown_seconds": 60,
        "message": "Anomaly detector paused to allow system recovery"
    })


@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def start_monitor_thread():
    """Start the background monitoring thread."""
    thread = threading.Thread(target=monitoring_loop, daemon=True, name="monitor")
    thread.start()
    logger.info("Monitoring thread started")
    return thread


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    start_monitor_thread()
    logger.info("Anomaly detector starting on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False)
