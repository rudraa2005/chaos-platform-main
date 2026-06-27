"""
ARC++ Learning Engine
=====================
Continuously improves the self-healing pipeline by analyzing the delta
between predicted and actual outcomes.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List

# Add parent directory to path to import other modules
import sys
sys.path.insert(0, os.path.dirname(__file__))
try:
    from state_model import SystemState
    from action_generator import Action
    from simulation_engine import SimulationResult
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
    from state_model import SystemState
    from action_generator import Action
    from simulation_engine import SimulationResult

logger = logging.getLogger("orchestrator.learning")

DEFAULT_STORAGE_PATH = os.getenv("LEARNING_MEMORY_PATH", "/tmp/arcpp_learning_memory.json")


@dataclass
class LearningExperience:
    """Historical record of an incident and the system's performance."""

    timestamp: str
    anomaly_type: str
    action_type: str
    predicted_time: float
    actual_time: float
    predicted_cost: float
    actual_cost: float
    success: bool
    error_latency: float  # actual - predicted
    error_rate: float
    latency_p95: float
    cpu_usage: float
    memory_usage_mb: float
    severity_score: float
    reward_signal: float
    penalty_signal: float
    optimizer_snapshot: Dict[str, float] = field(default_factory=dict)


class LearningEngine:
    """
    Analyzes historical success and prediction accuracy to
    calibrate the rest of the system.
    """

    def __init__(self, storage_path: str = DEFAULT_STORAGE_PATH):
        self.storage_path = storage_path
        self.history: List[LearningExperience] = []
        self.correction_factors: Dict[str, float] = {}  # action_type -> time_multiplier
        self.action_success_rates: Dict[str, float] = {}
        self.action_biases: Dict[str, float] = {}
        self.optimizer_weights: Dict[str, float] = {
            "time": 0.4,
            "cost": 0.2,
            "risk": 0.25,
            "sla": 0.15,
        }
        self.last_adaptation: Dict[str, Any] = {
            "timestamp": None,
            "action_type": "observe",
            "anomaly_type": "none",
            "success": True,
            "severity_score": 0.0,
            "reward_signal": 0.0,
            "penalty_signal": 0.0,
            "sim_refinement": 0.0,
            "action_bias": 0.0,
            "success_rate": 0.0,
            "weight_delta": {"time": 0.0, "cost": 0.0, "risk": 0.0, "sla": 0.0},
            "optimizer_weights": dict(self.optimizer_weights),
        }
        self._load_history()

    def record_outcome(
        self,
        state: SystemState,
        action: Action,
        predicted: SimulationResult,
        actual_time: float,
        success: bool,
        anomaly_type: str = "unknown",
    ) -> None:
        """
        Records the result of an action and updates internal models.
        """
        severity = self._severity_score(state)
        reward_signal = round((0.2 + (0.6 * severity)) if success else 0.0, 3)
        error_ratio = (
            abs(actual_time - predicted.predicted_recovery_time) / max(predicted.predicted_recovery_time, 1.0)
        )
        penalty_signal = round(
            (0.15 + (0.7 * severity) + min(0.25, error_ratio * 0.2))
            if not success
            else max(0.0, min(0.15, (error_ratio - 0.5) * 0.2)),
            3,
        )

        exp = LearningExperience(
            timestamp=datetime.utcnow().isoformat(),
            anomaly_type=anomaly_type,
            action_type=action.action_type,
            predicted_time=predicted.predicted_recovery_time,
            actual_time=actual_time,
            predicted_cost=predicted.predicted_cost,
            actual_cost=predicted.predicted_cost,
            success=success,
            error_latency=actual_time - predicted.predicted_recovery_time,
            error_rate=state.error_rate,
            latency_p95=state.latency_p95,
            cpu_usage=state.cpu_usage,
            memory_usage_mb=state.memory_usage,
            severity_score=severity,
            reward_signal=reward_signal,
            penalty_signal=penalty_signal,
            optimizer_snapshot=dict(self.optimizer_weights),
        )
        self.history.append(exp)
        self._update_models(exp)
        self._save_history()

    def get_simulation_corrections(self) -> Dict[str, float]:
        """Returns multipliers to adjust simulation heuristics."""
        return dict(self.correction_factors)

    def get_optimizer_weights(self) -> Dict[str, float]:
        """Returns adjusted weights for the optimizer."""
        return dict(self.optimizer_weights)

    def get_action_biases(self) -> Dict[str, float]:
        """Returns learned per-action preference signals."""
        return dict(self.action_biases)

    def get_learning_snapshot(self) -> Dict[str, Any]:
        """Returns the latest adaptation event for UI/telemetry."""
        return dict(self.last_adaptation)

    def get_confidence_signal(self) -> Dict[str, Any]:
        """Returns the overall reliability of the system."""
        total = len(self.history)
        if total == 0:
            return {
                "reliability_score": 1.0,
                "prediction_accuracy": 1.0,
                "total_samples": 0,
                "success_rates": {},
                "action_biases": {},
                "last_adaptation": dict(self.last_adaptation),
            }

        successes = sum(1 for e in self.history if e.success)
        avg_error = sum(abs(e.error_latency) for e in self.history) / total

        return {
            "reliability_score": round(successes / total, 2),
            "prediction_accuracy": round(1.0 / (1.0 + avg_error / 10.0), 2),
            "total_samples": total,
            "success_rates": dict(self.action_success_rates),
            "action_biases": dict(self.action_biases),
            "last_adaptation": dict(self.last_adaptation),
        }

    def _severity_score(self, state: SystemState) -> float:
        score = (
            min(1.0, state.error_rate * 4.0)
            + min(1.0, state.latency_p95 / 2.0)
            + min(1.0, state.cpu_usage)
            + min(1.0, state.memory_usage / 512.0)
        ) / 4.0
        return round(score, 3)

    def _normalize_weights(self, weights: Dict[str, float]) -> Dict[str, float]:
        cleaned = {key: max(0.01, float(value)) for key, value in weights.items()}
        total = sum(cleaned.values()) or 1.0
        return {key: round(value / total, 4) for key, value in cleaned.items()}

    def _update_models(self, latest: LearningExperience) -> None:
        """Adjusts weights and factors based on the latest experience."""
        atype = latest.action_type

        current_factor = self.correction_factors.get(atype, 1.0)
        error_ratio = latest.actual_time / latest.predicted_time if latest.predicted_time > 0 else 1.0
        new_factor = (current_factor * 0.7) + (error_ratio * 0.3)
        self.correction_factors[atype] = round(new_factor, 3)

        relevant_history = [e for e in self.history if e.action_type == atype]
        success_rate = sum(1 for e in relevant_history if e.success) / max(len(relevant_history), 1)
        self.action_success_rates[atype] = round(success_rate, 2)

        current_bias = self.action_biases.get(atype, 0.0)
        bias_delta = (latest.reward_signal * 0.35) - (latest.penalty_signal * 0.4)
        updated_bias = max(-1.0, min(1.0, current_bias + bias_delta))
        self.action_biases[atype] = round(updated_bias, 3)

        old_weights = dict(self.optimizer_weights)
        severity = latest.severity_score
        failure_risk = max(0.0, 1.0 - success_rate)

        target_weights = {
            "time": 0.38 + (0.18 * severity) + (0.07 if not latest.success else 0.0),
            "cost": 0.22 - (0.08 * severity) + (0.03 if latest.success else 0.0),
            "risk": 0.2 + (0.12 * failure_risk) + (0.05 if not latest.success else 0.0),
            "sla": 0.16 + (0.08 * severity) + (0.05 if not latest.success else 0.0),
        }
        target_weights = self._normalize_weights(target_weights)
        self.optimizer_weights = self._normalize_weights(
            {
                key: (old_weights.get(key, 0.0) * 0.65) + (target_weights[key] * 0.35)
                for key in target_weights
            }
        )

        weight_delta = {
            key: round(self.optimizer_weights[key] - old_weights.get(key, 0.0), 4)
            for key in self.optimizer_weights
        }
        self.last_adaptation = {
            "timestamp": latest.timestamp,
            "action_type": atype,
            "anomaly_type": latest.anomaly_type,
            "success": latest.success,
            "severity_score": round(severity, 3),
            "reward_signal": latest.reward_signal,
            "penalty_signal": latest.penalty_signal,
            "sim_refinement": round(abs(new_factor - current_factor), 3),
            "action_bias": self.action_biases[atype],
            "success_rate": round(success_rate, 3),
            "weight_delta": weight_delta,
            "optimizer_weights": dict(self.optimizer_weights),
        }

        logger.info(
            "[LEARN] action=%s success=%s factor=%.2f rate=%.2f bias=%.2f weights=%s",
            atype,
            latest.success,
            self.correction_factors[atype],
            self.action_success_rates[atype],
            self.action_biases[atype],
            self.optimizer_weights,
        )

    def _load_history(self) -> None:
        if not os.path.exists(self.storage_path):
            return
        try:
            with open(self.storage_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            raw_history = data.get("history", [])
            fields = set(LearningExperience.__dataclass_fields__.keys())
            self.history = [
                LearningExperience(**{key: item[key] for key in item if key in fields})
                for item in raw_history
                if isinstance(item, dict)
            ]
            self.correction_factors = dict(data.get("factors", {}))
            self.action_success_rates = dict(data.get("success_rates", {}))
            self.action_biases = dict(data.get("action_biases", {}))
            if data.get("weights"):
                self.optimizer_weights = self._normalize_weights(dict(data["weights"]))
            if data.get("last_adaptation"):
                self.last_adaptation = dict(data["last_adaptation"])
        except Exception as exc:
            logger.warning("Failed to load learning history from %s: %s", self.storage_path, exc)

    def _save_history(self) -> None:
        summary = {
            "history": [asdict(item) for item in self.history[-200:]],
            "factors": self.correction_factors,
            "success_rates": self.action_success_rates,
            "action_biases": self.action_biases,
            "weights": self.optimizer_weights,
            "last_adaptation": self.last_adaptation,
            "count": len(self.history),
        }
        os.makedirs(os.path.dirname(self.storage_path) or ".", exist_ok=True)
        with open(self.storage_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
