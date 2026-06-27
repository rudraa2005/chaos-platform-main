"""
ARC++ State Model Layer
========================
Provides structured representations for system metrics, dependency graphs,
and operational constraints.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional


@dataclass
class SystemState:
    """Structured representation of the system state at a point in time."""
    timestamp: datetime = field(default_factory=datetime.utcnow)
    error_rate: float = 0.0
    latency_p95: float = 0.0
    avg_latency: float = 0.0
    request_rate: float = 0.0
    cpu_usage: float = 0.0
    memory_usage: float = 0.0
    pod_count: int = 0
    retry_rate: float = 0.0
    
    # Metadata
    service_name: str = "backend"
    
    # Previous state for delta calculations
    _prev_state: Optional['SystemState'] = field(default=None, repr=False)

    @classmethod
    def from_prometheus(cls, metrics_dict: Dict[str, float], prev_state: Optional['SystemState'] = None) -> 'SystemState':
        """Converts raw metrics dictionary into a SystemState object."""
        return cls(
            error_rate=metrics_dict.get("error_rate", 0.0),
            latency_p95=metrics_dict.get("p95_latency", 0.0),
            avg_latency=metrics_dict.get("avg_latency", 0.0),
            request_rate=metrics_dict.get("request_rate", 0.0),
            cpu_usage=metrics_dict.get("cpu_usage", 0.0),
            memory_usage=metrics_dict.get("memory_usage_mb", 0.0),
            pod_count=int(metrics_dict.get("pod_count", 0)),
            retry_rate=metrics_dict.get("retry_rate", 0.0),
            _prev_state=prev_state
        )

    def to_feature_vector(self) -> List[float]:
        """
        Returns the 7-element feature vector expected by the ML model.
        [error_rate, p95_latency, request_rate, pod_count, cpu_usage, memory_usage_mb, avg_latency]
        """
        return [
            self.error_rate,
            self.latency_p95,
            self.request_rate,
            float(self.pod_count),
            self.cpu_usage,
            self.memory_usage,
            self.avg_latency
        ]

    # --- Derived Features ---

    @property
    def latency_trend(self) -> str:
        """Returns 'increasing', 'decreasing', or 'stable' based on p95 latency delta."""
        if not self._prev_state or self._prev_state.latency_p95 == 0:
            return "stable"
        
        diff = self.latency_p95 - self._prev_state.latency_p95
        threshold = 0.05 * self._prev_state.latency_p95 # 5% change threshold
        
        if diff > threshold:
            return "increasing"
        elif diff < -threshold:
            return "decreasing"
        return "stable"

    @property
    def error_rate_change(self) -> float:
        """Returns the absolute change in error rate from previous state."""
        if not self._prev_state:
            return 0.0
        return self.error_rate - self._prev_state.error_rate

    @property
    def cpu_pressure(self) -> str:
        """Returns 'low' (< 30%), 'medium' (30-70%), or 'high' (> 70%) based on CPU usage."""
        # Assuming cpu_usage is normalized to 1.0 per core
        # We need to know the pod count to judge pressure properly
        # Or if cpu_usage is average per pod, we use thresholds
        if self.cpu_usage < 0.3:
            return "low"
        elif self.cpu_usage < 0.7:
            return "medium"
        return "high"


@dataclass
class DependencyGraph:
    """Dictionary-based service dependency mapping."""
    dependencies: Dict[str, List[str]] = field(default_factory=lambda: {
        "api-gateway": ["backend"],
        "backend": ["db-primary", "cache-redis"],
        "db-primary": ["db-replica"]
    })

    def get_dependents(self, service: str) -> List[str]:
        """Returns list of services that depend on the given service."""
        dependents = []
        for parent, children in self.dependencies.items():
            if service in children:
                dependents.append(parent)
        return dependents


@dataclass
class SystemConstraints:
    """Operational constraints and SLAs."""
    max_replicas: int = 10
    min_replicas: int = 1
    latency_sla_ms: float = 500.0
    error_rate_sla: float = 0.01  # 1%
    cost_budget_monthly: float = 500.0
