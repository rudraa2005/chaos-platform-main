"""
ARC++ Intelligence Core Orchestrator
====================================
The central hub of the autonomous self-healing pipeline.
"""

import logging
import time
import uuid
from typing import Dict, Any, List, Optional

# Import Core Layers
from ml_engine import MLEngine, MLResult
from failure_analyzer import FailureAnalyzer, FailureContext
from action_generator import ActionGenerator, Action
from simulation_engine import SimulationEngine, SimulationResult
from optimizer import Optimizer
from confidence_engine import ConfidenceEngine
from execution_engine import ExecutionEngine, ExecutionResult
from learning_engine import LearningEngine

logger = logging.getLogger("platform.orchestrator")

class Orchestrator:
    """
    Coordinates the 8-layer ARC++ Intelligence Core pipeline.
    """

    def __init__(self, 
                 ml_engine: MLEngine,
                 failure_analyzer: FailureAnalyzer,
                 action_generator: ActionGenerator,
                 simulation_engine: SimulationEngine,
                 optimizer: Optimizer,
                 confidence_engine: ConfidenceEngine,
                 execution_engine: ExecutionEngine,
                 learning_engine: LearningEngine,
                 dry_run: bool = False):
        self.ml_engine = ml_engine
        self.failure_analyzer = failure_analyzer
        self.action_generator = action_generator
        self.simulation_engine = simulation_engine
        self.optimizer = optimizer
        self.confidence_engine = confidence_engine
        self.execution_engine = execution_engine
        self.learning_engine = learning_engine
        self.dry_run = dry_run

    def process(self, state, target_app: str = "backend") -> Dict[str, Any]:
        """
        Executes the full ARC++ pipeline for a given system state.
        Returns the final decision and metadata.
        """
        cycle_id = str(uuid.uuid4())[:8]
        logger.info("[ARC++] ── Lifecycle %s Start ──", cycle_id)
        
        # 1. ML DETECTION
        ml_result = self.ml_engine.detect(state)
        logger.info("[1·ML] Anomaly: %s | Score: %.2f | Severity: %s", 
                    ml_result.is_anomaly, ml_result.score, ml_result.severity)

        if not ml_result.is_anomaly:
            return {
                "cycle_id": cycle_id,
                "anomaly": False,
                "status": "normal",
                "ml": ml_result.to_dict()
            }

        # 2. FAILURE UNDERSTANDING
        failure_context = self.failure_analyzer.analyze(state, ml_result)
        logger.info("[2·ANALYZE] Type: %s | Cause: %s", 
                    failure_context.failure_type, failure_context.root_cause_service)

        # 3. ACTION GENERATION
        action_space = self.action_generator.generate(failure_context)
        logger.info("[3·GENERATE] Action Space: %d actions", len(action_space))

        # 4. SIMULATION
        simulation_results = self.simulation_engine.simulate(action_space, state)
        logger.info("[4·SIMULATE] Simulated %d outcomes", len(simulation_results))

        # 5. OPTIMIZATION
        optimization_results = self.optimizer.optimize(simulation_results)
        best_opt = optimization_results["best_action"]
        logger.info("[5·OPTIMIZE] Best action: %s (Score: %.2f)", 
                    best_opt.action_type, optimization_results["best_score"])

        # 6. CONFIDENCE & GOVERNANCE
        trust_signal = self.confidence_engine.calculate(
            failure_context.failure_type,
            ml_result.confidence,
            best_opt.valid_score if hasattr(best_opt, "valid_score") else 0.8,
            self.learning_engine.get_confidence_signal()
        )
        execution_mode = trust_signal["mode"]
        logger.info("[6·CONFIDENCE] Trust: %.2f | Mode: %s", 
                    trust_signal["confidence"], execution_mode)

        # 7. EXECUTION (Adaptive Control)
        action_to_run = best_opt.action_type
        target_to_run = best_opt.target_service
        
        # Adaptive Logic
        final_action = action_to_run
        if execution_mode == "safe_fallback":
            final_action = "restart_service" # Safe default
            logger.warning("[7·CONTROL] ⚠️ LOW TRUST. Overriding '%s' with '%s'", action_to_run, final_action)
        elif execution_mode == "hybrid":
            logger.info("[7·CONTROL] 🛡️ HYBRID MODE. Action: %s", final_action)
        else:
            logger.info("[7·CONTROL] ⚡ AUTONOMOUS MODE. Action: %s", final_action)

        if self.dry_run:
            logger.info("[7·EXECUTE] 🧪 DRY RUN. Skipping real execution of '%s'", final_action)
            exec_result = ExecutionResult(True, "simulated", "Dry run enabled")
        else:
            exec_result = self.execution_engine.execute(final_action, target_to_run, cycle_id)
            logger.info("[7·EXECUTE] Result: %s | Message: %s", exec_result.status, exec_result.message)

        # 8. LEARNING
        # Mock actual recovery time for now as in orchestrator-v2
        if exec_result.success and not self.dry_run:
            # Match simulation result for learning
            best_sim = next(r for r in simulation_results if r.action == best_opt)
            variance = (time.time() % 4) - 2 # -2 to +2s
            actual_time = max(1.0, best_sim.predicted_recovery_time + variance)
            
            self.learning_engine.record_outcome(
                state, best_opt, best_sim, actual_time, success=True
            )
            # Self-calibration
            self.simulation_engine.update_corrections(self.learning_engine.get_simulation_corrections())
            self.optimizer.update_weights(self.learning_engine.get_optimizer_weights())
            
            logger.info("[8·LEARN] Logic calibrated. Prediction variance: %.2fs", variance)

        return {
            "cycle_id": cycle_id,
            "anomaly": True,
            "failure_type": failure_context.failure_type,
            "actions": [a.action_type for a in action_space],
            "best_action": final_action,
            "confidence": trust_signal["confidence"],
            "mode": execution_mode,
            "reasoning": [
                f"Failure: {failure_context.explanation}",
                f"Optimization: {best_opt.parameters.get('reason', 'Best trade-off')}",
                f"Confidence breakdown: {trust_signal.get('breakdown', {})}"
            ],
            "ml": ml_result.to_dict(),
            "execution": exec_result.to_dict()
        }
