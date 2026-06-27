"""
ARC++ Simulation Engine
=======================
Evaluates potential recovery actions and predicts their outcomes
(recovery time, cost, risk, SLA impact) using heuristics and system state.
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

# Add parent directory to path to import state_model, failure_analyzer, action_generator
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))
try:
    from state_model import SystemState, SystemConstraints
    from failure_analyzer import FailureContext
    from action_generator import Action
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
    from state_model import SystemState, SystemConstraints
    from failure_analyzer import FailureContext
    from action_generator import Action

logger = logging.getLogger("orchestrator.simulation")


@dataclass
class SimulationResult:
    """Predicted outcome of an action."""
    action: Action
    predicted_recovery_time: float   # in seconds
    predicted_cost: float            # relative units (0-10)
    predicted_risk: float            # probability of failure/regression (0.0-1.0)
    sla_impact: str                  # HIGH, LOW
    confidence: float                # prediction confidence (0.0-1.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action.to_dict(),
            "predicted_recovery_time": self.predicted_recovery_time,
            "predicted_cost": self.predicted_cost,
            "predicted_risk": self.predicted_risk,
            "sla_impact": self.sla_impact,
            "confidence": self.confidence
        }


class SimulationEngine:
    """
    Simulates the predicted effects of actions based on historical heuristics
    and current system pressure.
    """

    def __init__(self):
        # Base heuristics: (time, cost, risk)
        self.heuristics = {
            "restart_service": (10.0, 1.0, 0.2),
            "partial_restart": (12.0, 1.5, 0.25),
            "scale_up": (30.0, 8.0, 0.1),
            "scale_down": (20.0, 0.0, 0.3),
            "restart_dependency": (15.0, 2.0, 0.4),
            "reroute_traffic": (8.0, 2.5, 0.15),
            "traffic_shift": (6.0, 2.0, 0.12),
            "throttle": (7.0, 0.5, 0.3),
            "clear_cache": (5.0, 0.5, 0.3),
            "rollback_deployment": (45.0, 5.0, 0.2),
            "do_nothing": (120.0, 0.0, 0.9),
            "observe": (120.0, 0.0, 0.95),
        }
        self.correction_factors: Dict[str, float] = {}

    def update_corrections(self, factors: Dict[str, float]):
        """Update the correction factors from the learning engine."""
        self.correction_factors.update(factors)

    def simulate(self, 
                 state: SystemState, 
                 context: FailureContext, 
                 actions: List[Action], 
                 constraints: SystemConstraints) -> List[SimulationResult]:
        """
        Runs simulations for all provided actions.
        """
        results = []
        for action in actions:
            if not action.valid:
                continue
                
            res = self._simulate_single_action(action, state, context, constraints)
            results.append(res)
            
        return results

    def _simulate_single_action(self, 
                                action: Action, 
                                state: SystemState, 
                                context: FailureContext, 
                                constraints: SystemConstraints) -> SimulationResult:
        """
        Applies heuristics and dynamic adjustments to predict action outcome.
        """
        atype = action.action_type
        base_time, base_cost, base_risk = self.heuristics.get(atype, (60.0, 5.0, 0.5))
        
        # Apply learning correction
        base_time *= self.correction_factors.get(atype, 1.0)
        
        # 1. Dynamic Adjustments
        time = base_time
        risk = base_risk
        
        if atype in ("restart_service", "partial_restart") and state.cpu_pressure == "high":
            time *= 0.7  # Restart is more effective when clearing CPU-intensive state

        if atype == "scale_up" and context.failure_type == "resource_issue":
            time *= 0.65
            risk *= 0.85

        if atype in ("traffic_shift", "reroute_traffic") and context.failure_type in ("network_issue", "dependency_failure"):
            time *= 0.7
            risk *= 0.75

        if atype == "throttle" and context.failure_type == "cascading_failure":
            time *= 0.75
            risk *= 0.85

        if atype in ("do_nothing", "observe") and state.error_rate > 0.1:
            risk = 1.0  # Doing nothing during a major error spike is maximum risk
            
        if atype == "restart_dependency" and context.failure_type == "dependency_failure":
            risk *= 0.8  # Higher confidence that this will help if it's a known dep failure

        if context.failure_type == "deployment_failure" and atype in ("partial_restart", "restart_service"):
            time *= 0.6
            risk *= 0.8
        
        # 2. SLA Impact Calculation
        # Assuming constraints.latency_sla_ms is the threshold (e.g., 500ms)
        # Here we compare predicted_recovery_time against an arbitrary 'tolerable recovery window'
        # Or if the current latency is already over SLA, any long recovery is HIGH impact.
        sla_impact = "LOW"
        if time > 40.0 or state.latency_p95 > (constraints.latency_sla_ms / 1000.0):
            sla_impact = "HIGH"

        return SimulationResult(
            action=action,
            predicted_recovery_time=round(time, 1),
            predicted_cost=base_cost,
            predicted_risk=round(risk, 2),
            sla_impact=sla_impact,
            confidence=0.8
        )
