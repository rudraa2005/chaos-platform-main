"""
ARC++ Multi-Objective Optimizer
================================
Selects the optimal recovery action by balancing competing objectives:
recovery time, financial/resource cost, operational risk, and SLA impact.
"""

import logging
from typing import Dict, List, Optional, Any

# Add parent directory to path to import state_model and simulation_engine
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))
try:
    from action_generator import Action
    from simulation_engine import SimulationResult
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
    from action_generator import Action
    from simulation_engine import SimulationResult

logger = logging.getLogger("orchestrator.optimizer")


class Optimizer:
    """
    Ranks recovery actions based on a multi-objective scoring function.
    Higher score = WORSE action (cost). The goal is to minimize the total cost.
    """

    def __init__(self, 
                 w_time: float = 0.4, 
                 w_cost: float = 0.2, 
                 w_risk: float = 0.25, 
                 w_sla: float = 0.15):
        self.weights = {
            "time": w_time,
            "cost": w_cost,
            "risk": w_risk,
            "sla": w_sla
        }

    def update_weights(self, new_weights: Dict[str, float]):
        """Update optimization weights from the learning engine."""
        self.weights.update(new_weights)

    def optimize(self, results: List[SimulationResult]) -> Dict[str, Any]:
        """
        Ranks simulation results and selects the best action (lowest score).
        """
        if not results:
            return {"best_action": None, "ranked_actions": []}

        scored_list = []
        for res in results:
            score_data = self._compute_score(res)
            scored_list.append(score_data)

        # Sort by total score ascending (lowest score is best)
        ranked = sorted(scored_list, key=lambda x: x["total_score"])
        
        best = ranked[0]
        logger.info("[OPTIMIZE] Best Action: %s (Score: %.3f)", 
                    best["action"].action_type, best["total_score"])

        return {
            "best_action": best["action"],
            "best_score": best["total_score"],
            "best_breakdown": best["breakdown"],
            "ranked_actions": ranked
        }

    def _compute_score(self, res: SimulationResult) -> Dict[str, Any]:
        """
        Computes a normalized weighted score for a single simulation result.
        """
        # 1. Normalize components (0.0 to 1.0)
        norm_time = min(1.0, res.predicted_recovery_time / 120.0) # Assume 120s is max window
        norm_cost = min(1.0, res.predicted_cost / 10.0)          # Assume 10 is max relative cost
        norm_risk = res.predicted_risk                          # Already 0-1
        norm_sla = 1.0 if res.sla_impact == "HIGH" else 0.0      # Binary 0 or 1
        
        # 2. Weighted score components
        c_time = self.weights["time"] * norm_time
        c_cost = self.weights["cost"] * norm_cost
        c_risk = self.weights["risk"] * norm_risk
        c_sla = self.weights["sla"] * norm_sla
        
        total_score = c_time + c_cost + c_risk + c_sla
        
        return {
            "action": res.action,
            "total_score": round(total_score, 4),
            "breakdown": {
                "time_component": round(c_time, 4),
                "cost_component": round(c_cost, 4),
                "risk_component": round(c_risk, 4),
                "sla_component": round(c_sla, 4)
            }
        }
