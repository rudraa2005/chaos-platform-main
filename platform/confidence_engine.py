"""
ARC++ Confidence Engine & Adaptive Control
==========================================
Determines the level of trust in a decision and selects the 
appropriate execution mode (Autonomous, Hybrid, or Safe Fallback).
"""

import logging
from typing import Dict, List, Optional, Any

logger = logging.getLogger("orchestrator.confidence")

class ConfidenceEngine:
    """
    Computes a final trust score by combining ML, Simulation, and Learning signals.
    """

    def __init__(self, 
                 w_ml: float = 0.25, 
                 w_sim: float = 0.25, 
                 w_hist: float = 0.2, 
                 w_acc: float = 0.15,
                 w_cons: float = 0.15):
        self.weights = {
            "ml": w_ml,
            "sim": w_sim,
            "history": w_hist,
            "accuracy": w_acc,
            "consistency": w_cons
        }
        # Track anomaly consistency across cycles
        self.anomaly_tracking: Dict[str, int] = {} # incident_type -> cycle_count

    def calculate(self, 
                  anomaly_type: str,
                  ml_conf: float, 
                  sim_conf: float, 
                  learning_signal: Dict[str, Any]) -> Dict[str, Any]:
        """
        Computes final confidence and determines execution mode.
        """
        # 1. Update Consistency Score
        # If we see the same anomaly type multiple times, increase consistency
        count = self.anomaly_tracking.get(anomaly_type, 0) + 1
        self.anomaly_tracking[anomaly_type] = count
        
        # Consistency score: 0.2 for first time, 0.6 for second, 1.0 for 3+
        consistency_score = min(1.0, 0.2 if count == 1 else (0.6 if count == 2 else 1.0))

        # 2. Extract Learning Signals
        hist_success = learning_signal.get("reliability_score", 1.0)
        pred_accuracy = learning_signal.get("prediction_accuracy", 1.0)
        
        # 3. Weighted Confidence Calculation
        c_ml = self.weights["ml"] * ml_conf
        c_sim = self.weights["sim"] * sim_conf
        c_hist = self.weights["history"] * hist_success
        c_acc = self.weights["accuracy"] * pred_accuracy
        c_cons = self.weights["consistency"] * consistency_score
        
        final_confidence = c_ml + c_sim + c_hist + c_acc + c_cons
        
        # 4. Determine Execution Mode
        mode = "safe_fallback"
        if final_confidence > 0.75:
            mode = "autonomous"
        elif final_confidence >= 0.5:
            mode = "hybrid"
            
        logger.info("[CONFIDENCE] Final: %.2f | Mode: %s | Consistency: %d", 
                    final_confidence, mode, count)

        return {
            "confidence": round(final_confidence, 3),
            "mode": mode,
            "breakdown": {
                "ml": round(c_ml, 3),
                "sim": round(c_sim, 3),
                "history": round(c_hist, 3),
                "accuracy": round(c_acc, 3),
                "consistency": round(c_cons, 3)
            }
        }

    def reset_consistency(self, anomaly_type: str):
        """Reset tracking once an issue is resolved."""
        if anomaly_type in self.anomaly_tracking:
            del self.anomaly_tracking[anomaly_type]
