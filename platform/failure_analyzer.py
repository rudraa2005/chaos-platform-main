"""
ARC++ Failure Understanding Layer
=================================
Converts raw anomalies into structured failure insights using behavioral
classification rules and dependency-based root cause inference.
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

# Import from sibling module
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))
try:
    from state_model import SystemState, DependencyGraph
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
    from state_model import SystemState, DependencyGraph

logger = logging.getLogger("orchestrator.analyzer")


@dataclass
class FailureContext:
    """Structured insights about a detected failure."""
    failure_type: str              # resource_issue, dependency_failure, network_issue, etc.
    root_cause_service: str        # the likely culprit service
    affected_services: List[str]   # list of services currently showing degradation
    confidence: float              # 0.0 - 1.0 logic-based confidence
    explanation: str               # human-readable summary
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "failure_type": self.failure_type,
            "root_cause_service": self.root_cause_service,
            "affected_services": self.affected_services,
            "confidence": self.confidence,
            "explanation": self.explanation,
            "metadata": self.metadata
        }


class FailureAnalyzer:
    """
    Analyzes system state and anomaly results to classify failures
    and infer root causes.
    """

    def __init__(self, dep_graph: Optional[DependencyGraph] = None):
        self.dep_graph = dep_graph or DependencyGraph()

    def analyze(self, 
                state: SystemState, 
                anomaly_result: Dict[str, Any], 
                target_service: str = "backend") -> FailureContext:
        """
        Executes classification and RCA logic.
        """
        affected_services = [target_service]
        
        # 1. Classification logic
        failure_type, confidence, base_explanation = self._classify(state)
        
        # 2. Root Cause Inference
        root_cause = target_service
        if failure_type == "dependency_failure":
            # Find downstream services that might be responsible
            downstream = self.dep_graph.dependencies.get(target_service, [])
            if downstream:
                # In a real system, we'd check downstream health here.
                # For now, we attribute to the primary downstream dependency if any.
                root_cause = downstream[0]
                base_explanation += f" Analysis suggests root cause in downstream service: {root_cause}."

        # 3. Explanation Generation
        explanation = self._generate_explanation(failure_type, target_service, root_cause, state, base_explanation)

        return FailureContext(
            failure_type=failure_type,
            root_cause_service=root_cause,
            affected_services=affected_services,
            confidence=confidence,
            explanation=explanation,
            metadata={
                "cpu_pressure": state.cpu_pressure,
                "latency_trend": state.latency_trend,
                "error_rate": state.error_rate
            }
        )

    def _classify(self, state: SystemState) -> (str, float, str):
        """Internal rules for failure type classification."""

        if state.pod_count < 1:
            return "deployment_failure", 0.92, "Running replica count dropped below the healthy minimum."

        # Cascading failures should win over simpler classifications when
        # latency and errors are both degrading user traffic.
        if state.error_rate > 0.02 and state.latency_p95 > 0.8:
            return "cascading_failure", 0.88, "Error rate and latency are degraded together, indicating a spreading failure."

        if state.cpu_pressure == "high" or state.memory_usage > 220:
            return "resource_issue", 0.86, "Symptoms point to CPU or memory saturation on the target workload."

        if state.error_rate > 0.05:
            return "application_failure", 0.9, "High error rate detected at the application layer."

        if state.latency_p95 > 1.2 and state.latency_trend == "increasing":
            return "dependency_failure", 0.8, "Latency is increasing over time, typical of a downstream bottleneck."

        if state.latency_p95 > 1.0 and state.cpu_pressure == "low":
            return "network_issue", 0.72, "Elevated latency with low resource pressure suggests network congestion or path degradation."

        return "unknown", 0.5, "Anomaly detected with non-specific metric patterns."

    def _generate_explanation(self, ftype: str, service: str, rc: str, state: SystemState, base: str) -> str:
        """Refines the explanation into a professional summary."""
        if ftype == "resource_issue":
            return f"Resource pressure on {service}: {state.cpu_pressure} CPU usage is causing latency spikes ({state.latency_p95:.2f}s)."
        elif ftype == "dependency_failure":
            return f"Degradation in {service} likely triggered by downstream dependency {rc}."
        elif ftype == "application_failure":
            return f"{service} is experiencing a critical error spike ({state.error_rate:.1%})."
        elif ftype == "network_issue":
            return f"Possible network degradation impacting {service}: high latency ({state.latency_p95:.2f}s) despite low resource usage."
        elif ftype == "cascading_failure":
            return f"{service} is showing a cascading failure pattern: errors and latency are rising together across the request path."
        elif ftype == "deployment_failure":
            return f"{service} lost healthy replicas and appears to be in a deployment or pod availability failure state."
        
        return base
