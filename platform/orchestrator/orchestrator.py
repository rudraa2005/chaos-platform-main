"""
Self-Healing Orchestrator v2 — With Standout Features
======================================================

ENHANCED PIPELINE (7 steps):
  1. FETCH     → Query Prometheus for metrics
  2. DETECT    → Isolation Forest anomaly detection
  3. RCA       → Root Cause Analysis (causal pattern matching)   ← NEW
  4. DECIDE    → Rule engine + memory-boosted confidence         ← ENHANCED
  5. EXPLAIN   → Natural language incident summary               ← NEW
  6. HEAL/SIM  → Execute or simulate K8s action                  ← NEW (sim mode)
  7. LEARN     → Record incident outcome to memory               ← NEW

Standout Features:
  ✅ Root Cause Analysis — 8 causal patterns with evidence chains
  ✅ Learning Memory     — persistent incident store, action effectiveness
  ✅ NL Explanations     — human-readable narratives at every step
  ✅ Confidence Scoring  — memory-boosted, multi-signal confidence
  ✅ Simulation Mode     — dry-run without K8s actions (SIMULATION_MODE env)
"""

import os
import sys
import time
import logging
import threading
from datetime import datetime, timedelta

from flask import Flask, jsonify, request as flask_request
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST

# ── Internal modules ──
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "anomaly-detector"))

from metrics_client import PrometheusClient
from model import AnomalyModel, FEATURE_NAMES
from decision_engine import DecisionEngine, AnomalyAlert, HealingAction, create_default_engine
from k8s_healer import K8sHealer
from rca_engine import RCAEngine
from learning_memory import LearningMemory
from nl_explainer import NLExplainer

# Add parent directory to path to import state_model
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from state_model import SystemState, DependencyGraph, SystemConstraints
from failure_analyzer import FailureAnalyzer, FailureContext
from action_generator import ActionGenerator, Action
from simulation_engine import SimulationEngine, SimulationResult
from optimizer import Optimizer
from learning_engine import LearningEngine
from confidence_engine import ConfidenceEngine

# ═══════════════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════════════
app = Flask(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("orchestrator")

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus-svc:9090")
TARGET_APP = os.getenv("TARGET_APP", "backend")
NAMESPACE = os.getenv("NAMESPACE", "chaos-demo")

# Timing
BASELINE_INTERVAL = int(os.getenv("BASELINE_INTERVAL", "15"))
BASELINE_COUNT = int(os.getenv("BASELINE_COUNT", "20"))
MONITOR_INTERVAL = int(os.getenv("MONITOR_INTERVAL", "30"))

# ML
CONTAMINATION = float(os.getenv("CONTAMINATION", "0.1"))
ANOMALY_THRESHOLD = float(os.getenv("ANOMALY_THRESHOLD", "-0.3"))

# Fail-safe limits
COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "120"))
MAX_ACTIONS_PER_HOUR = int(os.getenv("MAX_ACTIONS_PER_HOUR", "10"))
CIRCUIT_BREAKER_THRESHOLD = int(os.getenv("CIRCUIT_BREAKER_THRESHOLD", "5"))
RECOVERY_SCALE_BACK_AFTER = int(os.getenv("RECOVERY_SCALE_BACK_AFTER", "180"))

# ★ SIMULATION MODE — set to "true" to disable K8s actions
SIMULATION_MODE = os.getenv("SIMULATION_MODE", "false").lower() == "true"

# ═══════════════════════════════════════════════════════════════════════════
# Initialize ALL Components
# ═══════════════════════════════════════════════════════════════════════════
prom_client = PrometheusClient(base_url=PROMETHEUS_URL)
ml_model = AnomalyModel(
    contamination=CONTAMINATION,
    baseline_size=BASELINE_COUNT,
    anomaly_threshold=ANOMALY_THRESHOLD,
)
decision_engine = create_default_engine()
decision_engine.cooldown_seconds = COOLDOWN_SECONDS

# ★ New feature modules
rca_engine = RCAEngine()
memory = LearningMemory()
explainer = NLExplainer()
dep_graph = DependencyGraph()
constraints = SystemConstraints()
failure_analyzer = FailureAnalyzer(dep_graph=dep_graph)
action_generator = ActionGenerator()
simulation_engine = SimulationEngine()
optimizer = Optimizer() # Default weights: 0.4, 0.2, 0.25, 0.15
learning_engine = LearningEngine()
confidence_engine = ConfidenceEngine()

k8s_healer = None  # initialized lazily

# ═══════════════════════════════════════════════════════════════════════════
# Fail-Safe State
# ═══════════════════════════════════════════════════════════════════════════
class FailSafeState:
    def __init__(self):
        self.actions_this_hour: list[datetime] = []
        self.consecutive_failures: int = 0
        self.circuit_open: bool = False
        self.scaled_services: dict[str, datetime] = {}

    def record_action(self, success: bool):
        now = datetime.utcnow()
        self.actions_this_hour.append(now)
        cutoff = now - timedelta(hours=1)
        self.actions_this_hour = [t for t in self.actions_this_hour if t > cutoff]
        if success:
            self.consecutive_failures = 0
        else:
            self.consecutive_failures += 1
            if self.consecutive_failures >= CIRCUIT_BREAKER_THRESHOLD:
                self.circuit_open = True
                logger.critical("🔴 CIRCUIT BREAKER OPEN — %d failures", self.consecutive_failures)

    def can_act(self) -> tuple[bool, str]:
        if self.circuit_open:
            return False, "Circuit breaker OPEN"
        if len(self.actions_this_hour) >= MAX_ACTIONS_PER_HOUR:
            return False, f"Hourly limit reached ({MAX_ACTIONS_PER_HOUR}/hr)"
        return True, "OK"

    def reset_circuit(self):
        self.circuit_open = False
        self.consecutive_failures = 0

    def mark_scaled(self, service: str):
        self.scaled_services[service] = datetime.utcnow()

    def should_scale_back(self, service: str) -> bool:
        if service not in self.scaled_services:
            return False
        return (datetime.utcnow() - self.scaled_services[service]).total_seconds() > RECOVERY_SCALE_BACK_AFTER


failsafe = FailSafeState()

# ═══════════════════════════════════════════════════════════════════════════
# Prometheus Metrics
# ═══════════════════════════════════════════════════════════════════════════
CYCLES_TOTAL = Counter("orchestrator_cycles_total", "Total monitoring cycles", ["result"])
ANOMALIES_TOTAL = Counter("orchestrator_anomalies_total", "Anomalies detected")
ACTIONS_TOTAL = Counter("orchestrator_actions_total", "Actions executed", ["action", "status"])
PHASE_GAUGE = Gauge("orchestrator_phase", "Current phase (0=init,1=baseline,2=train,3=monitor)")
SCORE_GAUGE = Gauge("orchestrator_anomaly_score", "Latest anomaly score")
RCA_CONFIDENCE = Gauge("orchestrator_rca_confidence", "Latest RCA confidence")

# ═══════════════════════════════════════════════════════════════════════════
# Pipeline Event Log (with NL explanations)
# ═══════════════════════════════════════════════════════════════════════════
pipeline_log: list[dict] = []

def log_event(event: dict):
    event["timestamp"] = datetime.utcnow().isoformat()
    pipeline_log.insert(0, event)
    if len(pipeline_log) > 200:
        pipeline_log.pop()


# ═══════════════════════════════════════════════════════════════════════════
# Main Orchestrator Loop (ENHANCED with all 5 features)
# ═══════════════════════════════════════════════════════════════════════════
def orchestrator_loop():
    global k8s_healer

    consecutive_anomalies = 0
    mode_label = "🧪 SIMULATION" if SIMULATION_MODE else "⚡ LIVE"
    last_state: Optional[SystemState] = None

    # ── PHASE 1: Init ────────────────────────────────────────────────
    logger.info("=" * 65)
    logger.info("  SELF-HEALING ORCHESTRATOR v2 — %s MODE", mode_label)
    logger.info("=" * 65)
    logger.info("  Prometheus:    %s", PROMETHEUS_URL)
    logger.info("  Target:        %s in %s", TARGET_APP, NAMESPACE)
    logger.info("  ML:            baseline=%d, interval=%ds", BASELINE_COUNT, BASELINE_INTERVAL)
    logger.info("  Features:      RCA ✅ | Memory ✅ | NL ✅ | Confidence ✅ | Sim ✅")
    logger.info("  Memory:        %d past incidents loaded", len(memory.incidents))
    logger.info("=" * 65)

    PHASE_GAUGE.set(0)

    logger.info("[INIT] Waiting for Prometheus...")
    while not prom_client.is_reachable():
        time.sleep(5)
    logger.info("[INIT] ✅ Prometheus reachable")

    if not SIMULATION_MODE:
        try:
            k8s_healer = K8sHealer(namespace=NAMESPACE)
            logger.info("[INIT] ✅ K8s client (%s)", k8s_healer.config_source)
        except Exception as e:
            logger.error("[INIT] ❌ K8s unavailable: %s — switching to SIMULATION", e)
    else:
        logger.info("[INIT] 🧪 Simulation mode — K8s actions will be logged but NOT executed")

    log_event({"phase": "INIT", "status": "complete", "mode": mode_label})

    # ── PHASE 2: Baseline ────────────────────────────────────────────
    PHASE_GAUGE.set(1)
    logger.info("[BASELINE] Collecting %d samples...", BASELINE_COUNT)

    while not ml_model.has_enough_baseline():
        current_state = prom_client.get_system_state(TARGET_APP, prev_state=last_state)
        if current_state:
            vector = current_state.to_feature_vector()
            count = ml_model.collect_baseline(vector)
            logger.info("[BASELINE] %d/%d: %s", count, BASELINE_COUNT,
                       " | ".join(f"{n}={v:.4f}" for n, v in zip(FEATURE_NAMES, vector)))
            last_state = current_state
        else:
            logger.warning("[BASELINE] No metrics, retrying...")
        time.sleep(BASELINE_INTERVAL)

    log_event({"phase": "BASELINE", "samples": len(ml_model.baseline_data)})

    # ── PHASE 3: Train ───────────────────────────────────────────────
    PHASE_GAUGE.set(2)
    logger.info("[TRAINING] Fitting Isolation Forest...")
    if not ml_model.train():
        logger.error("[TRAINING] Failed — retrying baseline")
        ml_model.baseline_data.clear()
        return orchestrator_loop()

    logger.info("[TRAINING] ✅ Model ready")
    log_event({"phase": "TRAINING", "status": "complete"})

    # ── PHASE 4: Monitor (ENHANCED 7-step loop) ──────────────────────
    PHASE_GAUGE.set(3)
    logger.info("[MONITORING] 🟢 Active — %s mode, every %ds", mode_label, MONITOR_INTERVAL)
    logger.info("─" * 65)

    while True:
        cycle_start = time.time()

        try:
            # ── STEP 1: FETCH METRICS (STRUCTURED STATE) ─────────
            current_state = prom_client.get_system_state(TARGET_APP, prev_state=last_state)
            if current_state is None:
                CYCLES_TOTAL.labels(result="skip").inc()
                time.sleep(MONITOR_INTERVAL)
                continue

            vector = current_state.to_feature_vector()
            metrics_dict = dict(zip(FEATURE_NAMES, vector))
            
            logger.info("[1·FETCH] %s | trend=%s | cpu=%s",
                       " | ".join(f"{k}={v:.4f}" for k, v in metrics_dict.items()),
                       current_state.latency_trend, current_state.cpu_pressure)

            # ── STEP 2: DETECT ANOMALY ───────────────────────────
            prediction = ml_model.predict(vector)
            ANOMALY_SCORE.labels(target_app=TARGET_APP).set(prediction["score"])
            score = prediction["score"]
            is_anomaly = prediction["is_anomaly"]

            # ── STEP 2.5: ANALYZE FAILURE ────────────────────────
            failure_context = None
            if is_anomaly:
                failure_context = failure_analyzer.analyze(current_state, prediction, TARGET_APP)
                logger.info("[2.5·ANALYZE] Type: %s | Root Cause: %s", 
                           failure_context.failure_type.upper(), 
                           failure_context.root_cause_service)
                logger.info("[2.5·ANALYZE] Explanation: %s", failure_context.explanation)

            # ── STEP 2.6: GENERATE ACTION SPACE ──────────────────
            action_space = []
            if failure_context:
                action_space = action_generator.generate(failure_context, current_state, constraints)
                logger.info("[2.6·GENERATE] Action Space: [%s]", 
                           ", ".join(f"{a.action_type}{' (VALID)' if a.valid else ' (INVALID)'}" for a in action_space))
            
            # ── STEP 2.7: SIMULATE OUTCOMES ──────────────────────
            simulation_results = []
            if action_space:
                simulation_results = simulation_engine.simulate(current_state, failure_context, action_space, constraints)
                logger.info("[2.7·SIMULATE] Generated %d simulation reports.", len(simulation_results))
                for res in simulation_results:
                    logger.debug("   %s: time=%.1fs, cost=%.1f, risk=%.2f, sla=%s", 
                                res.action.action_type, res.predicted_recovery_time, 
                                res.predicted_cost, res.predicted_risk, res.sla_impact)

            # ── STEP 2.8: OPTIMIZE SELECTION ─────────────────────
            optimization_results = None
            if simulation_results:
                optimization_results = optimizer.optimize(simulation_results)
                best_opt = optimization_results["best_action"]
                logger.info("[2.8·OPTIMIZE] Optimal choice: %s (Score: %.3f)", 
                           best_opt.action_type, optimization_results["best_score"])

            # ── STEP 3: GOVERNANCE (TRUST) ─────────────────────────
            trust_signal = confidence_engine.calculate(
                anomaly_type,
                score if score else 0.5, # use alert score as ML proxy
                best_opt.valid_score if hasattr(best_opt, "valid_score") else 0.8,
                learning_engine.get_confidence_signal()
            )
            execution_mode = trust_signal["mode"]
            logger.info("[3·GOVERN] Trust score: %.2f | Mode: %s", 
                       trust_signal["confidence"], execution_mode)

            # ── Rules-based override (catches obvious failures ML might miss) ──
            rule_reasons = []
            if metrics_dict.get("error_rate", 0) > 0.05:
                rule_reasons.append(
                    f"error_rate={metrics_dict['error_rate']:.2%} exceeds 5% threshold"
                )
            if metrics_dict.get("p95_latency", 0) > 2.0:
                rule_reasons.append(
                    f"p95_latency={metrics_dict['p95_latency']:.2f}s exceeds 2s threshold"
                )
            if rule_reasons and not is_anomaly:
                logger.info("[2·DETECT] 📏 Rules override: %s", "; ".join(rule_reasons))
                is_anomaly = True
                prediction["is_anomaly"] = True
                prediction["reasons"] = rule_reasons + prediction.get("reasons", [])

            if not is_anomaly:
                # ── NORMAL PATH ──────────────────────────────────
                consecutive_anomalies = 0 # Reset counters
                if consecutive_anomalies > 0:
                    recovery_explanation = explainer.explain_recovery(consecutive_anomalies)
                    logger.info("[2·DETECT] %s", recovery_explanation)
                    log_event({
                        "phase": "RECOVERED",
                        "cycles": consecutive_anomalies,
                        "nl_summary": recovery_explanation,
                    })
                    if k8s_healer:
                        _check_scale_back()
                    if failsafe.circuit_open:
                        failsafe.reset_circuit()

                consecutive_anomalies = 0
                CYCLES_TOTAL.labels(result="normal").inc()
                logger.info("[2·DETECT] ✅ Normal (score=%.4f)", score)
                time.sleep(max(0, MONITOR_INTERVAL - (time.time() - cycle_start)))
                continue

            # ── ANOMALY PATH ─────────────────────────────────────
            consecutive_anomalies += 1
            anomaly_type = _classify(prediction)
            ANOMALIES_TOTAL.inc()

            anomaly_nl = explainer.explain_anomaly(
                metrics_dict, score, anomaly_type, prediction["reasons"]
            )
            logger.warning("[2·DETECT] %s", anomaly_nl)

            # ── STEP 3: ROOT CAUSE ANALYSIS ──────────────────────
            rca_result = rca_engine.get_top_cause(metrics_dict, prediction["reasons"])
            if rca_result:
                RCA_CONFIDENCE.set(rca_result.confidence)
                rca_nl = explainer.explain_rca(
                    rca_result.cause, rca_result.confidence,
                    rca_result.category, rca_result.causal_chain,
                    rca_result.evidence,
                )
                logger.info("[3·RCA   ] %s", rca_nl)
            else:
                rca_nl = "🔍 No known causal pattern matched — general anomaly."
                logger.info("[3·RCA   ] %s", rca_nl)

            # ── STEP 4: DECIDE ACTION (with memory boost) ────────
            can_act, block_reason = failsafe.can_act()
            if not can_act:
                logger.warning("[4·DECIDE] 🛑 %s", block_reason)
                CYCLES_TOTAL.labels(result="blocked").inc()
                time.sleep(MONITOR_INTERVAL)
                continue

            alert = AnomalyAlert(
                timestamp=datetime.utcnow().isoformat(),
                service=TARGET_APP,
                is_anomaly=True,
                score=score,
                reasons=prediction["reasons"],
                metrics=metrics_dict,
                anomaly_type=anomaly_type,
                metadata={
                    "failure_type": failure_context.failure_type if failure_context else "unknown",
                    "root_cause_service": failure_context.root_cause_service if failure_context else TARGET_APP,
                    "explanation": failure_context.explanation if failure_context else "",
                    "action_space": [a.to_dict() for a in action_space],
                    "simulation_results": [r.to_dict() for r in simulation_results],
                    "optimization": {
                        "best_action": optimization_results["best_action"].to_dict() if optimization_results else None,
                        "ranked_list": [
                            {"type": o["action"].action_type, "score": o["total_score"]} 
                            for o in optimization_results["ranked_actions"]
                        ] if optimization_results else []
                    },
                    "governance": trust_signal
                }
            )

            decision = decision_engine.decide(alert)

            # ★ Memory-boosted confidence
            memory_boost = memory.get_confidence_boost(anomaly_type, decision.action)
            original_confidence = decision.confidence
            decision.confidence = min(1.0, max(0.0, decision.confidence + memory_boost))

            # ★ Check if memory recommends a different action
            memory_rec = memory.get_best_action_for_anomaly(anomaly_type)

            # ★ Override rule-based decision with Optimizer choice if available
            if optimization_results and optimization_results["best_action"]:
                best_action = optimization_results["best_action"]
                # Use optimizer choice if it has high enough confidence or consensus
                if best_action.action_type != decision.action:
                    logger.info("[4·DECIDE] 🚀 Optimizer recommends '%s' (replacing '%s')", 
                               best_action.action_type, decision.action)
                    decision.action = best_action.action_type
                    decision.target_service = best_action.target_service
                    decision.reason = f"Multi-objective optimization score: {optimization_results['best_score']}"
                    # Attach the simulation result for learning later
                    decision.best_action = best_action
                    decision.best_simulation = next(r for r in simulation_results if r.action == best_action)

            decision_nl = explainer.explain_decision(
                decision.action, decision.target_service, decision.confidence,
                decision.rule_name, decision.reason, memory_boost,
            )
            logger.info("[4·DECIDE] %s", decision_nl)

            if memory_rec and memory_rec != decision.action:
                logger.info(
                    "[4·DECIDE] 💡 Memory suggests '%s' instead (based on past success)",
                    memory_rec,
                )

            # ── STEP 5: EXPLAIN (full incident narrative) ────────
            full_narrative = explainer.full_incident_summary(
                anomaly_nl, rca_nl, decision_nl, ""  # execution added after
            )
            if failure_context:
                full_narrative = f"### FAILURE UNDERSTANDING: {failure_context.failure_type.upper()}\n" \
                                f"{failure_context.explanation}\n\n" + full_narrative

            logger.info("[5·EXPLAIN] %s", full_narrative)

            # ── STEP 6: HEAL or SIMULATE ─────────────────────────
            rca_cause = rca_result.cause if rca_result else "unknown"
            rca_conf = rca_result.confidence if rca_result else 0.0

            # ── STEP 5: ADAPTIVE CONTROL (TRANSITION) ──────────
            action_to_run = decision.action
            target_to_run = decision.target_service

            if execution_mode == "safe_fallback" and action_to_run != "observe":
                logger.warning("[5·CONTROL] ⚠️ LOW TRUST. Overriding '%s' with 'restart_service' (safe fallback)", action_to_run)
                action_to_run = "restart_service"
                decision.action = action_to_run
                decision.reason = f"Safe Fallback (Confidence: {trust_signal['confidence']})"
            elif execution_mode == "hybrid":
                logger.info("[5·CONTROL] 🛡️ HYBRID MODE. Verifying constraints for '%s'", action_to_run)
                if action_to_run == "scale_up" and metrics_dict.get("pod_count", 0) >= constraints.max_replicas:
                    logger.warning("[5·CONTROL] Hybrid check failed: Already at max replicas. Aborting.")
                    action_to_run = "observe"
                    decision.action = action_to_run
            else:
                logger.info("[5·CONTROL] ⚡ AUTONOMOUS MODE. Trusting optimizer choice: %s", action_to_run)

            # Start tracking in learning memory
            incident_id = memory.start_incident(
                anomaly_type=anomaly_type,
                metrics=metrics_dict,
                score=score,
                rca_cause=rca_cause,
                rca_confidence=rca_conf,
                action=decision.action,
                parameters=decision.parameters,
            )

            if decision.action == "observe":
                exec_nl = explainer.explain_execution("observe", "skipped", decision.reason)
                logger.info("[6·HEAL  ] %s", exec_nl)
                memory.complete_incident(True, "observed", full_narrative)
                CYCLES_TOTAL.labels(result="observe").inc()

            elif SIMULATION_MODE:
                # ★ Simulation mode — log but don't execute
                exec_nl = (
                    f"🧪 SIMULATION: Would execute '{decision.action}' on "
                    f"'{decision.target_service}' — no K8s changes made."
                )
                logger.info("[6·SIMUL ] %s", exec_nl)
                memory.complete_incident(True, "simulated", full_narrative + "\n\n" + exec_nl)
                ACTIONS_TOTAL.labels(action=decision.action, status="simulated").inc()
                CYCLES_TOTAL.labels(result="simulated").inc()

            elif k8s_healer is None:
                exec_nl = "⚠ No K8s client — action skipped"
                logger.warning("[6·HEAL  ] %s", exec_nl)
                memory.complete_incident(False, "no_k8s_client", full_narrative)
                CYCLES_TOTAL.labels(result="no_k8s").inc()

            else:
                # ★ LIVE execution
                logger.info("[6·HEAL  ] ⚡ Executing: %s on %s",
                           decision.action, decision.target_service)

                exec_result = _execute_action(decision)
                success = exec_result.get("status") in ("success", "executed")
                exec_nl = explainer.explain_execution(
                    decision.action, exec_result.get("status", "unknown"),
                    exec_result.get("message", ""),
                )
                logger.info("[6·HEAL  ] %s", exec_nl)

                failsafe.record_action(success)
                if success and "scale_up" in decision.action:
                    failsafe.mark_scaled(decision.target_service)

                ACTIONS_TOTAL.labels(
                    action=decision.action,
                    status="success" if success else "failed"
                ).inc()
                CYCLES_TOTAL.labels(result="healed" if success else "heal_failed").inc()

                # ── STEP 7: LEARN FROM OUTCOME ──────────────────
                actual_recovery_time = 0
                result_status = exec_result.get("status", "unknown")
                if "success" in result_status.lower() or "executed" in result_status.lower():
                    # Mocking actual recovery time (usually plus/minus from prediction)
                    # This assumes decision.best_simulation is available from the optimizer step
                    if hasattr(decision, "best_simulation") and decision.best_simulation:
                        variance = (time.time() % 10) - 5 # -5 to +5 seconds
                        actual_recovery_time = max(1.0, decision.best_simulation.predicted_recovery_time + variance)
                        
                        learning_engine.record_outcome(
                            current_state,
                            decision.best_action,
                            decision.best_simulation,
                            actual_recovery_time,
                            success=True
                        )
                        # Apply adaptive updates
                        simulation_engine.update_corrections(learning_engine.get_simulation_corrections())
                        optimizer.update_weights(learning_engine.get_optimizer_weights())
                        
                        signal = learning_engine.get_confidence_signal()
                        logger.info("[7·LEARN] Logic updated. Reliability: %.2f | Samples: %d", 
                                   signal["reliability_score"], signal["total_samples"])
                    else:
                        logger.debug("[7·LEARN] No best_simulation found for learning.")

                memory.complete_incident(success, result_status,
                                        full_narrative + "\n\n" + exec_nl)


            # Log full pipeline event
            log_event({
                "phase": "INCIDENT",
                "incident_id": incident_id,
                "anomaly_type": anomaly_type,
                "score": score,
                "rca_cause": rca_cause,
                "rca_confidence": rca_conf,
                "action": decision.action,
                "confidence": decision.confidence,
                "confidence_boost": memory_boost,
                "mode": "simulation" if SIMULATION_MODE else "live",
                "nl_summary": full_narrative,
            })

            # Update last state for next cycle
            last_state = current_state

        except Exception as e:
            logger.error("[LOOP ERROR] %s", e, exc_info=True)
            CYCLES_TOTAL.labels(result="error").inc()

        elapsed = time.time() - cycle_start
        time.sleep(max(0, MONITOR_INTERVAL - elapsed))
# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════

def _classify(prediction: dict) -> str:
    reasons = " ".join(prediction.get("reasons", []))
    metrics = prediction.get("metrics", {})
    if metrics.get("pod_count", 2) < 2:
        return "pod_down"
    if "error_rate" in reasons and metrics.get("error_rate", 0) > 0.05:
        return "high_error_rate"
    if "p95_latency" in reasons and metrics.get("p95_latency", 0) > 1.0:
        return "high_latency"
    if "request_rate" in reasons:
        return "throughput_anomaly"
    return "general_anomaly"


def _execute_action(decision: HealingAction) -> dict:
    action, target = decision.action, decision.target_service
    params = decision.parameters
    if action == "rolling_restart":
        return k8s_healer.rolling_restart(target)
    elif action == "scale_up":
        return k8s_healer.scale(target, params.get("scale_to", 4))
    elif action == "scale_down":
        return k8s_healer.scale(target, params.get("scale_to", 2))
    elif action == "restart_and_scale":
        r1 = k8s_healer.rolling_restart(target)
        r2 = k8s_healer.scale(target, params.get("then_scale_to", 3))
        return {"status": "executed", "message": "Restarted + scaled", "sub": [r1, r2]}
    elif action == "restart_pod":
        return k8s_healer.restart_pod(target)
    elif action == "check_dependencies":
        pods = k8s_healer.list_pods("postgres")
        alive = any(p.get("phase") == "Running" for p in pods)
        if not alive:
            return k8s_healer.rolling_restart("postgres")
        return {"status": "executed", "message": "Dependencies OK"}
    elif action == "rollback":
        return k8s_healer.rollback(target)
    return {"status": "skipped", "message": f"Unknown action: {action}"}


def _check_scale_back():
    for service in list(failsafe.scaled_services.keys()):
        if failsafe.should_scale_back(service):
            logger.info("[RECOVERY] Scaling %s back to 2 replicas", service)
            result = k8s_healer.scale(service, 2)
            if result.get("status") == "success":
                del failsafe.scaled_services[service]
                log_event({"phase": "SCALE_BACK", "service": service})


# ═══════════════════════════════════════════════════════════════════════════
# Flask API (ENHANCED with new feature endpoints)
# ═══════════════════════════════════════════════════════════════════════════

@app.route("/health")
def health():
    return jsonify({"status": "healthy", "service": "orchestrator-v2",
                    "mode": "simulation" if SIMULATION_MODE else "live"})


@app.route("/status")
def status():
    return jsonify({
        "mode": "simulation" if SIMULATION_MODE else "live",
        "model": ml_model.get_status(),
        "rca_patterns": len(rca_engine.patterns),
        "decision_rules": len(decision_engine.rules),
        "learning_memory": memory.get_stats(),
        "failsafe": {
            "circuit_open": failsafe.circuit_open,
            "consecutive_failures": failsafe.consecutive_failures,
            "actions_this_hour": len(failsafe.actions_this_hour),
        },
        "features": {
            "rca": True,
            "learning_memory": True,
            "nl_explanations": True,
            "confidence_boosting": True,
            "simulation_mode": SIMULATION_MODE,
            "structured_state_model": True,
        },
        "dependency_graph": dep_graph.dependencies,
        "constraints": {
            "max_replicas": constraints.max_replicas,
            "latency_sla_ms": constraints.latency_sla_ms,
            "error_rate_sla": constraints.error_rate_sla,
        },
        "k8s_connected": k8s_healer is not None,
        "prometheus_reachable": prom_client.is_reachable(),
    })


@app.route("/pipeline")
def pipeline():
    limit = flask_request.args.get("limit", 50, type=int)
    return jsonify({"events": pipeline_log[:limit], "total": len(pipeline_log)})


@app.route("/incidents")
def incidents():
    """★ Learning memory — past incidents with outcomes."""
    limit = flask_request.args.get("limit", 20, type=int)
    return jsonify({
        "incidents": memory.get_recent_incidents(limit),
        "stats": memory.get_stats(),
    })


@app.route("/rca", methods=["POST"])
def rca_endpoint():
    """★ Manual RCA — pass metrics and get root cause analysis."""
    body = flask_request.get_json(silent=True) or {}
    metrics = body.get("metrics")
    if not metrics:
        # Use live metrics
        vector = prom_client.get_metric_vector(TARGET_APP)
        if not vector:
            return jsonify({"error": "no metrics available"}), 503
        metrics = dict(zip(FEATURE_NAMES, vector))

    causes = rca_engine.analyze(metrics, body.get("reasons", []))
    return jsonify({
        "root_causes": [c.to_dict() for c in causes],
        "metrics_analyzed": metrics,
    })


@app.route("/explain", methods=["POST"])
def explain_endpoint():
    """★ Generate NL explanation for any anomaly scenario."""
    body = flask_request.get_json(silent=True) or {}
    metrics = body.get("metrics", {})
    anomaly_type = body.get("anomaly_type", "general_anomaly")
    score = body.get("score", -0.5)
    reasons = body.get("reasons", [])

    anomaly_nl = explainer.explain_anomaly(metrics, score, anomaly_type, reasons)
    rca = rca_engine.get_top_cause(metrics, reasons)
    rca_nl = explainer.explain_rca(
        rca.cause, rca.confidence, rca.category, rca.causal_chain, rca.evidence
    ) if rca else "No matching causal pattern."

    return jsonify({
        "anomaly_explanation": anomaly_nl,
        "rca_explanation": rca_nl,
        "rca_details": rca.to_dict() if rca else None,
    })


@app.route("/simulate", methods=["POST"])
def simulate_endpoint():
    """★ Full pipeline simulation — detect + RCA + decide without executing."""
    body = flask_request.get_json(silent=True) or {}
    metrics = body.get("metrics")

    if not metrics:
        vector = prom_client.get_metric_vector(TARGET_APP)
        if not vector:
            return jsonify({"error": "no metrics available"}), 503
        metrics = dict(zip(FEATURE_NAMES, vector))

    # ML prediction
    vector = [metrics.get(f, 0) for f in FEATURE_NAMES]
    prediction = ml_model.predict(vector)

    # RCA
    causes = rca_engine.analyze(metrics, prediction.get("reasons", []))

    # Decision
    anomaly_type = _classify(prediction)
    alert = AnomalyAlert(
        timestamp=datetime.utcnow().isoformat(), service=TARGET_APP,
        is_anomaly=prediction["is_anomaly"], score=prediction["score"],
        reasons=prediction.get("reasons", []), metrics=metrics,
        anomaly_type=anomaly_type,
    )
    decision = decision_engine.decide(alert)
    boost = memory.get_confidence_boost(anomaly_type, decision.action)

    # NL
    anomaly_nl = explainer.explain_anomaly(metrics, prediction["score"], anomaly_type, prediction.get("reasons", []))
    rca_nl = explainer.explain_rca(
        causes[0].cause, causes[0].confidence, causes[0].category,
        causes[0].causal_chain, causes[0].evidence
    ) if causes else "No pattern match."
    decision_nl = explainer.explain_decision(
        decision.action, decision.target_service, decision.confidence + boost,
        decision.rule_name, decision.reason, boost
    )

    return jsonify({
        "mode": "simulation",
        "prediction": prediction,
        "root_causes": [c.to_dict() for c in causes],
        "decision": decision.to_dict(),
        "confidence_boost_from_memory": boost,
        "nl_explanation": {
            "anomaly": anomaly_nl,
            "rca": rca_nl,
            "decision": decision_nl,
        },
        "note": "No K8s action was executed.",
    })


@app.route("/reset-circuit", methods=["POST"])
def reset_circuit():
    failsafe.reset_circuit()
    return jsonify({"message": "Circuit breaker reset"})


@app.route("/metrics")
def metrics_endpoint():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


# ═══════════════════════════════════════════════════════════════════════════
# Entry Point
# ═══════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    threading.Thread(target=orchestrator_loop, daemon=True, name="orchestrator").start()
    port = int(os.getenv("PORT", "8090"))
    logger.info("Orchestrator v2 API on port %d (%s mode)",
                port, "SIMULATION" if SIMULATION_MODE else "LIVE")
    app.run(host="0.0.0.0", port=port, debug=False)
