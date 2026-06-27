"""
Decision Engine — Smart Rule-Based Anomaly → Action Mapper
==========================================================

Maps anomaly alerts to concrete healing actions using an extensible
rule pipeline. Each rule is a standalone class that can be independently
tested, reordered, or replaced.

Architecture:
┌─────────────────────────────────────────────────────┐
│                  Decision Engine                     │
│                                                      │
│  Alert ──▶ [Rule 1] ──▶ [Rule 2] ──▶ ... ──▶ Action │
│                                                      │
│  Rules are evaluated in priority order (highest       │
│  first). First matching rule wins. If no rule         │
│  matches, a default "observe" action is returned.    │
└─────────────────────────────────────────────────────┘

Extensibility:
  - Add new rules by subclassing HealingRule
  - Register rules with engine.add_rule(rule)
  - Rules can be loaded from config/YAML in future
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

logger = logging.getLogger("healer.decision-engine")


# ═══════════════════════════════════════════════════════════════════════════
# Data Classes
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class AnomalyAlert:
    """Incoming alert from the anomaly detector."""
    timestamp: str
    service: str
    is_anomaly: bool
    score: float
    reasons: list[str]
    metrics: dict
    anomaly_type: str   # pod_down, high_error_rate, high_latency, etc.


@dataclass
class HealingAction:
    """Computed healing action to execute."""
    action: str           # restart_pod, rolling_restart, scale_up, scale_down, check_deps, observe
    target_service: str
    reason: str
    rule_name: str
    confidence: float     # 0.0–1.0, how confident the engine is in this action
    parameters: dict = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "target_service": self.target_service,
            "reason": self.reason,
            "rule_name": self.rule_name,
            "confidence": self.confidence,
            "parameters": self.parameters,
            "timestamp": self.timestamp,
        }


# ═══════════════════════════════════════════════════════════════════════════
# Base Rule (Abstract)
# ═══════════════════════════════════════════════════════════════════════════

class HealingRule(ABC):
    """
    Base class for all healing rules.
    Subclass this to create new anomaly → action mappings.
    """

    def __init__(self, name: str, priority: int = 50, description: str = ""):
        self.name = name
        self.priority = priority   # higher = evaluated first
        self.description = description

    @abstractmethod
    def matches(self, alert: AnomalyAlert) -> bool:
        """Return True if this rule applies to the given alert."""
        ...

    @abstractmethod
    def action(self, alert: AnomalyAlert) -> HealingAction:
        """Return the healing action to perform."""
        ...


# ═══════════════════════════════════════════════════════════════════════════
# Concrete Rules
# ═══════════════════════════════════════════════════════════════════════════

class PodDownRule(HealingRule):
    """
    Trigger: pod_count < expected (a pod has crashed or been killed)
    Action:  Restart the pod via rolling restart of the Deployment
    Logic:   If pods are down, the fastest fix is a Deployment rollout.
             K8s Deployment controller handles recreation gracefully.
    """

    def __init__(self):
        super().__init__(
            name="pod_down_rule",
            priority=100,  # highest — pod outage is most critical
            description="Detects pod failures and triggers rolling restart"
        )

    def matches(self, alert: AnomalyAlert) -> bool:
        if alert.anomaly_type == "pod_down":
            return True
        pod_count = alert.metrics.get("pod_count", 2)
        return pod_count < 2  # expected replicas

    def action(self, alert: AnomalyAlert) -> HealingAction:
        return HealingAction(
            action="rolling_restart",
            target_service=alert.service,
            reason=f"Pod count dropped to {alert.metrics.get('pod_count', '?')}. "
                   f"Triggering rolling restart to recover.",
            rule_name=self.name,
            confidence=0.95,
            parameters={"expected_pods": 2},
        )


class HighErrorRateRule(HealingRule):
    """
    Trigger: error_rate > 0.05 (5%) sustained
    Action:  Rolling restart — clears bad state, connection pools, memory leaks
    Logic:   High error rates usually indicate corrupted internal state.
             A clean restart is the safest remediation.
    """

    def __init__(self, error_threshold: float = 0.05):
        super().__init__(
            name="high_error_rate_rule",
            priority=90,
            description="Detects high 5xx error rates and restarts the service"
        )
        self.error_threshold = error_threshold

    def matches(self, alert: AnomalyAlert) -> bool:
        if alert.anomaly_type == "high_error_rate":
            return True
        return alert.metrics.get("error_rate", 0) > self.error_threshold

    def action(self, alert: AnomalyAlert) -> HealingAction:
        error_rate = alert.metrics.get("error_rate", 0)
        return HealingAction(
            action="rolling_restart",
            target_service=alert.service,
            reason=f"Error rate at {error_rate:.1%} (threshold: {self.error_threshold:.1%}). "
                   f"Rolling restart to clear bad state.",
            rule_name=self.name,
            confidence=0.85,
            parameters={"error_rate": error_rate, "threshold": self.error_threshold},
        )


class HighLatencyRule(HealingRule):
    """
    Trigger: p95_latency > 2.0s
    Action:  Scale up replicas to spread the load
    Logic:   If latency is high but errors are low, the service is overloaded.
             Adding replicas distributes traffic and reduces per-pod load.
             Also checks downstream dependencies as a secondary action.
    """

    def __init__(self, latency_threshold: float = 2.0):
        super().__init__(
            name="high_latency_rule",
            priority=80,
            description="Detects high p95 latency and scales up deployment"
        )
        self.latency_threshold = latency_threshold

    def matches(self, alert: AnomalyAlert) -> bool:
        if alert.anomaly_type == "high_latency":
            return True
        return alert.metrics.get("p95_latency", 0) > self.latency_threshold

    def action(self, alert: AnomalyAlert) -> HealingAction:
        p95 = alert.metrics.get("p95_latency", 0)
        error_rate = alert.metrics.get("error_rate", 0)

        # If latency is high AND errors are high, prefer restart over scale
        if error_rate > 0.1:
            return HealingAction(
                action="rolling_restart",
                target_service=alert.service,
                reason=f"High latency ({p95:.2f}s) with errors ({error_rate:.1%}). "
                       f"Restart to fix root cause instead of scaling broken pods.",
                rule_name=self.name,
                confidence=0.80,
                parameters={"p95_latency": p95, "error_rate": error_rate},
            )

        return HealingAction(
            action="scale_up",
            target_service=alert.service,
            reason=f"P95 latency at {p95:.2f}s (threshold: {self.latency_threshold:.1f}s). "
                   f"Scaling up to reduce per-pod load.",
            rule_name=self.name,
            confidence=0.75,
            parameters={"p95_latency": p95, "scale_to": 4, "threshold": self.latency_threshold},
        )


class ThroughputDropRule(HealingRule):
    """
    Trigger: request_rate drops significantly (anomaly_type = throughput_anomaly)
    Action:  Check dependencies — throughput drop usually means upstream/downstream issues
    Logic:   If requests aren't coming in, the problem is likely the caller
             or a dependency (DB, network), not the service itself.
    """

    def __init__(self):
        super().__init__(
            name="throughput_drop_rule",
            priority=60,
            description="Detects throughput drops and checks dependencies"
        )

    def matches(self, alert: AnomalyAlert) -> bool:
        return alert.anomaly_type == "throughput_anomaly"

    def action(self, alert: AnomalyAlert) -> HealingAction:
        rps = alert.metrics.get("request_rate", 0)
        return HealingAction(
            action="check_dependencies",
            target_service=alert.service,
            reason=f"Throughput dropped to {rps:.1f} req/s. "
                   f"Checking dependencies (DB, upstream services).",
            rule_name=self.name,
            confidence=0.60,
            parameters={"request_rate": rps},
        )


class ResourceExhaustionRule(HealingRule):
    """
    Trigger: High latency + low throughput + pods still up
    Action:  Restart + scale up (two-phase healing)
    Logic:   Indicates resource leak (memory, connections, file handles).
             Restart clears the leak, scale-up provides headroom.
    """

    def __init__(self):
        super().__init__(
            name="resource_exhaustion_rule",
            priority=70,
            description="Detects resource exhaustion patterns and restarts + scales"
        )

    def matches(self, alert: AnomalyAlert) -> bool:
        m = alert.metrics
        high_latency = m.get("p95_latency", 0) > 1.0
        low_throughput = m.get("request_rate", 999) < 5.0
        pods_up = m.get("pod_count", 0) >= 2
        return high_latency and low_throughput and pods_up

    def action(self, alert: AnomalyAlert) -> HealingAction:
        return HealingAction(
            action="restart_and_scale",
            target_service=alert.service,
            reason=f"Resource exhaustion pattern: high latency ({alert.metrics.get('p95_latency', 0):.2f}s) "
                   f"+ low throughput ({alert.metrics.get('request_rate', 0):.1f} rps) "
                   f"with all pods up. Likely memory/connection leak.",
            rule_name=self.name,
            confidence=0.70,
            parameters={"restart_first": True, "then_scale_to": 3},
        )


# ═══════════════════════════════════════════════════════════════════════════
# Decision Engine
# ═══════════════════════════════════════════════════════════════════════════

class DecisionEngine:
    """
    Evaluates anomaly alerts against a prioritized list of healing rules.

    Rules are evaluated in priority order (highest first).
    The first matching rule determines the action.
    """

    def __init__(self):
        self.rules: list[HealingRule] = []
        self._recent_actions: list[dict] = []
        self._cooldowns: dict[str, float] = {}  # service → timestamp of last action
        self.cooldown_seconds: int = 120  # min interval between actions per service

    def add_rule(self, rule: HealingRule):
        """Register a healing rule. Rules are kept sorted by priority (desc)."""
        self.rules.append(rule)
        self.rules.sort(key=lambda r: r.priority, reverse=True)
        logger.info("Rule registered: %s (priority=%d)", rule.name, rule.priority)

    def decide(self, alert: AnomalyAlert) -> HealingAction:
        """
        Evaluate the alert against all rules and return the best action.
        Includes cooldown check to prevent action spam.
        """
        # Cooldown check
        import time
        last_action_time = self._cooldowns.get(alert.service, 0)
        if time.time() - last_action_time < self.cooldown_seconds:
            remaining = int(self.cooldown_seconds - (time.time() - last_action_time))
            return HealingAction(
                action="observe",
                target_service=alert.service,
                reason=f"Cooldown active ({remaining}s remaining). Observing.",
                rule_name="cooldown",
                confidence=1.0,
            )

        # Evaluate rules in priority order
        for rule in self.rules:
            try:
                if rule.matches(alert):
                    action = rule.action(alert)
                    logger.info(
                        "Rule MATCHED: %s → action=%s target=%s (confidence=%.0f%%)",
                        rule.name, action.action, action.target_service,
                        action.confidence * 100,
                    )
                    # Record action and set cooldown
                    self._cooldowns[alert.service] = time.time()
                    self._recent_actions.insert(0, action.to_dict())
                    if len(self._recent_actions) > 50:
                        self._recent_actions.pop()
                    return action
            except Exception as e:
                logger.error("Rule %s error: %s", rule.name, e)

        # No rule matched — default to observe
        return HealingAction(
            action="observe",
            target_service=alert.service,
            reason="No rule matched this anomaly pattern. Observing.",
            rule_name="default",
            confidence=0.5,
        )

    def get_rules_info(self) -> list[dict]:
        """Return info about all registered rules."""
        return [
            {
                "name": r.name,
                "priority": r.priority,
                "description": r.description,
                "type": r.__class__.__name__,
            }
            for r in self.rules
        ]

    def get_recent_actions(self, limit: int = 20) -> list[dict]:
        return self._recent_actions[:limit]


def create_default_engine() -> DecisionEngine:
    """
    Factory: create a DecisionEngine with all default rules registered.
    Call this at startup.
    """
    engine = DecisionEngine()
    engine.add_rule(PodDownRule())
    engine.add_rule(HighErrorRateRule(error_threshold=0.05))
    engine.add_rule(HighLatencyRule(latency_threshold=2.0))
    engine.add_rule(ResourceExhaustionRule())
    engine.add_rule(ThroughputDropRule())
    logger.info("Decision engine initialized with %d rules", len(engine.rules))
    return engine
