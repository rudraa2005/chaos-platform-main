"""
ARC++ ML Engine
===============
Wraps the heritage ML models (Isolation Forest, Z-Score, LSTM) 
into a clean interface for the ARC++ Intelligence Core.
"""

import logging
from typing import Dict, Any, Optional, List

try:
    from anomaly_detector.model import AnomalyModel, SEVERITY_NORMAL
except ImportError:
    from model import AnomalyModel, SEVERITY_NORMAL

logger = logging.getLogger("platform.ml_engine")

class MLResult:
    """Standardized output of the ML Detection layer."""
    def __init__(self, 
                 is_anomaly: bool, 
                 score: float, 
                 severity: str, 
                 confidence: float,
                 reasons: List[str],
                 metrics: Dict[str, float],
                 sub_scores: Dict[str, float],
                 model_used: str):
        self.is_anomaly = is_anomaly
        self.score = score
        self.severity = severity
        self.confidence = confidence
        self.reasons = reasons
        self.metrics = metrics
        self.sub_scores = sub_scores
        self.model_used = model_used

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_anomaly": self.is_anomaly,
            "score": self.score,
            "severity": self.severity,
            "confidence": self.confidence,
            "reasons": self.reasons,
            "metrics": self.metrics,
            "sub_scores": self.sub_scores,
            "model_used": self.model_used
        }

class MLEngine:
    """
    Wrapper for AnomalyModel to provide a clean ARC++ interface.
    """
    def __init__(self, model_instance: AnomalyModel):
        self.model = model_instance

    def detect(self, state) -> MLResult:
        """
        Runs detection on the current SystemState.
        """
        # 1. Convert state to feature vector
        vector = state.to_feature_vector()
        
        # 2. Run heritage prediction
        raw_result = self.model.predict(vector)
        
        # 3. Compute confidence score
        # Confidence is higher if multiple models agree or if the score is very far from threshold
        confidence = 0.5 # baseline
        if raw_result.get("sub_scores"):
            agreement = 0
            sub = raw_result["sub_scores"]
            # Check if IF and Z-Score agree on anomaly status
            if (sub.get("isolation_forest", 0) < self.model.anomaly_threshold) == raw_result["is_anomaly"]:
                agreement += 1
            if (sub.get("zscore", 0) < self.model.anomaly_threshold) == raw_result["is_anomaly"]:
                agreement += 1
            confidence = 0.5 + (0.25 * agreement)

        # 4. Map to standardized result
        return MLResult(
            is_anomaly=raw_result["is_anomaly"],
            score=raw_result["score"],
            severity=raw_result["severity"],
            confidence=round(confidence, 2),
            reasons=raw_result["reasons"],
            metrics=raw_result["metrics"],
            sub_scores=raw_result.get("sub_scores", {}),
            model_used=raw_result.get("model_used", "unknown")
        )

    def get_status(self) -> Dict[str, Any]:
        return self.model.get_status()
