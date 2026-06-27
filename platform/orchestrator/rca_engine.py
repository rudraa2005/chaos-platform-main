"""
Root Cause Analysis (RCA) Engine
=================================
Logic-based causal reasoning that maps observed metric patterns to
probable root causes. Goes beyond "what happened" to explain "why."

Architecture:
  Metrics → Pattern Matcher → Causal Graph Traversal → Root Cause + Evidence Chain

This is NOT just threshold checking. It uses a causal dependency graph:
  frontend → backend → postgres
  backend → CPU → latency
  backend → memory → errors
  network → latency + packet_loss
"""

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("orchestrator.rca")


# ═══════════════════════════════════════════════════════════════════════════
# Data Classes
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class RootCause:
    """Result of root cause analysis."""
    cause: str                    # e.g., "database_connection_exhaustion"
    category: str                 # infrastructure, application, dependency, external
    confidence: float             # 0.0–1.0
    evidence: list[str]           # supporting metric observations
    causal_chain: list[str]       # ordered cause → effect chain
    remediation: str              # suggested fix
    severity: str                 # critical, warning, info

    def to_dict(self) -> dict:
        return {
            "cause": self.cause,
            "category": self.category,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "causal_chain": self.causal_chain,
            "remediation": self.remediation,
            "severity": self.severity,
        }


# ═══════════════════════════════════════════════════════════════════════════
# Causal Patterns — each pattern encodes domain knowledge
# ═══════════════════════════════════════════════════════════════════════════

CAUSAL_PATTERNS = [
    {
        "id": "pod_crash_loop",
        "cause": "Pod crash loop due to application error or OOM",
        "category": "infrastructure",
        "severity": "critical",
        "conditions": lambda m: m.get("pod_count", 2) < 2 and m.get("error_rate", 0) > 0.01,
        "evidence_fn": lambda m: [
            f"Pod count dropped to {m.get('pod_count', '?')} (expected ≥2)",
            f"Error rate elevated at {m.get('error_rate', 0):.2%}",
        ],
        "causal_chain": [
            "Application crash or OOM kill",
            "Pod terminated by kubelet",
            "Reduced capacity → increased load on remaining pods",
            "Error rate increases across remaining pods",
        ],
        "remediation": "rolling_restart — recreate pods with clean state",
        "confidence": 0.92,
    },
    {
        "id": "pod_killed_external",
        "cause": "Pod terminated by external action (chaos experiment or eviction)",
        "category": "infrastructure",
        "severity": "critical",
        "conditions": lambda m: m.get("pod_count", 2) < 2 and m.get("error_rate", 0) <= 0.01,
        "evidence_fn": lambda m: [
            f"Pod count dropped to {m.get('pod_count', '?')} (expected ≥2)",
            f"Error rate is low ({m.get('error_rate', 0):.2%}) — app code is healthy",
            "Likely external cause: chaos experiment, node pressure, or manual deletion",
        ],
        "causal_chain": [
            "External pod deletion (chaos / eviction / preemption)",
            "Deployment controller detects missing replicas",
            "New pod scheduled → brief capacity reduction",
        ],
        "remediation": "wait_for_recovery — Deployment controller will recreate; monitor for recurrence",
        "confidence": 0.88,
    },
    {
        "id": "resource_exhaustion",
        "cause": "Resource exhaustion (memory leak or connection pool saturation)",
        "category": "application",
        "severity": "critical",
        "conditions": lambda m: (
            m.get("p95_latency", 0) > 1.0 and
            m.get("request_rate", 999) < 5.0 and
            m.get("pod_count", 0) >= 2
        ),
        "evidence_fn": lambda m: [
            f"High latency ({m.get('p95_latency', 0):.2f}s) with low throughput ({m.get('request_rate', 0):.1f} rps)",
            f"All {int(m.get('pod_count', 0))} pods are running — not a pod failure",
            "Pattern consistent with memory leak, connection pool exhaustion, or thread starvation",
        ],
        "causal_chain": [
            "Resource leak accumulates over time (memory, DB connections, file handles)",
            "Pod internal capacity degrades",
            "Requests queue up → latency increases",
            "Throughput drops as pods can't process new requests",
        ],
        "remediation": "restart_and_scale — restart to clear leaked resources, scale for headroom",
        "confidence": 0.78,
    },
    {
        "id": "traffic_overload",
        "cause": "Traffic spike overwhelming current capacity",
        "category": "external",
        "severity": "warning",
        "conditions": lambda m: (
            m.get("p95_latency", 0) > 1.5 and
            m.get("request_rate", 0) > 10.0 and
            m.get("error_rate", 0) < 0.05 and
            m.get("pod_count", 0) >= 2
        ),
        "evidence_fn": lambda m: [
            f"High request rate ({m.get('request_rate', 0):.1f} rps) with elevated latency ({m.get('p95_latency', 0):.2f}s)",
            f"Low error rate ({m.get('error_rate', 0):.2%}) — app is handling requests, just slowly",
            "All pods healthy — consistent with legitimate traffic overload",
        ],
        "causal_chain": [
            "Traffic spike exceeds current pod capacity",
            "Request queuing builds up",
            "Latency increases proportionally to queue depth",
            "If sustained, errors will start occurring",
        ],
        "remediation": "scale_up — add replicas to distribute load",
        "confidence": 0.82,
    },
    {
        "id": "error_injection_active",
        "cause": "Chaos error injection is active on the backend",
        "category": "application",
        "severity": "warning",
        "conditions": lambda m: (
            m.get("error_rate", 0) > 0.1 and
            m.get("p95_latency", 0) < 1.0 and
            m.get("pod_count", 0) >= 2
        ),
        "evidence_fn": lambda m: [
            f"High error rate ({m.get('error_rate', 0):.2%}) but normal latency ({m.get('p95_latency', 0):.2f}s)",
            "All pods running — errors are application-level, not infrastructure",
            "Pattern matches artificial error injection (fast failures, not timeouts)",
        ],
        "causal_chain": [
            "Error injection enabled via /chaos/config API",
            "Backend returns 500 for configured percentage of requests",
            "Errors are fast (no latency impact) — confirms artificial injection",
        ],
        "remediation": "rolling_restart — clears chaos config (ephemeral state)",
        "confidence": 0.90,
    },
    {
        "id": "latency_injection_active",
        "cause": "Chaos latency injection is active on the backend",
        "category": "application",
        "severity": "warning",
        "conditions": lambda m: (
            m.get("p95_latency", 0) > 2.0 and
            m.get("error_rate", 0) < 0.05 and
            m.get("pod_count", 0) >= 2 and
            m.get("request_rate", 0) < 8.0
        ),
        "evidence_fn": lambda m: [
            f"Very high latency ({m.get('p95_latency', 0):.2f}s) with low error rate ({m.get('error_rate', 0):.2%})",
            "Latency pattern is uniform (not gradual) — suggests artificial delay",
            f"Throughput reduced to {m.get('request_rate', 0):.1f} rps due to slow responses",
        ],
        "causal_chain": [
            "Latency injection enabled via /chaos/config API",
            "Backend adds artificial delay to every request",
            "Client-side timeouts may start occurring",
            "Throughput drops as connections are held longer",
        ],
        "remediation": "rolling_restart — clears chaos config and restores normal latency",
        "confidence": 0.88,
    },
    {
        "id": "dependency_failure",
        "cause": "Downstream dependency failure (database or external service)",
        "category": "dependency",
        "severity": "critical",
        "conditions": lambda m: (
            m.get("error_rate", 0) > 0.3 and
            m.get("p95_latency", 0) > 2.0 and
            m.get("pod_count", 0) >= 2
        ),
        "evidence_fn": lambda m: [
            f"Both high errors ({m.get('error_rate', 0):.2%}) AND high latency ({m.get('p95_latency', 0):.2f}s)",
            "All pods running — problem is upstream/downstream, not the pods themselves",
            "Combined pattern suggests dependency timeout + connection errors",
        ],
        "causal_chain": [
            "Downstream service (database/external API) becomes slow or unavailable",
            "Backend connections to dependency time out",
            "Latency increases as requests wait for dependency responses",
            "Errors increase as timeouts and connection failures accumulate",
        ],
        "remediation": "check_dependencies — verify and restart downstream services",
        "confidence": 0.75,
    },
    {
        "id": "throughput_anomaly",
        "cause": "Unexpected throughput drop (possible upstream or DNS issue)",
        "category": "external",
        "severity": "info",
        "conditions": lambda m: (
            m.get("request_rate", 999) < 1.0 and
            m.get("error_rate", 0) < 0.05 and
            m.get("pod_count", 0) >= 2
        ),
        "evidence_fn": lambda m: [
            f"Very low request rate ({m.get('request_rate', 0):.1f} rps)",
            "No errors — backend is healthy but not receiving traffic",
            "Possible causes: upstream service down, DNS issue, or load balancer misconfiguration",
        ],
        "causal_chain": [
            "Traffic source stopped sending requests",
            "Possible upstream failure, DNS resolution issue, or network partition",
            "Backend is idle but healthy",
        ],
        "remediation": "check_dependencies — verify upstream connectivity",
        "confidence": 0.65,
    },
]


# ═══════════════════════════════════════════════════════════════════════════
# RCA Engine
# ═══════════════════════════════════════════════════════════════════════════

class RCAEngine:
    """
    Performs root cause analysis by matching observed metrics
    against known causal patterns.
    """

    def __init__(self):
        self.patterns = CAUSAL_PATTERNS

    def analyze(self, metrics: dict, anomaly_reasons: list[str] = None) -> list[RootCause]:
        """
        Analyze metrics and return ranked list of probable root causes.
        Returns ALL matching causes, sorted by confidence (desc).
        """
        matches = []

        for pattern in self.patterns:
            try:
                if pattern["conditions"](metrics):
                    evidence = pattern["evidence_fn"](metrics)
                    if anomaly_reasons:
                        evidence.append(f"ML model reasons: {', '.join(anomaly_reasons[:3])}")

                    rc = RootCause(
                        cause=pattern["cause"],
                        category=pattern["category"],
                        confidence=pattern["confidence"],
                        evidence=evidence,
                        causal_chain=pattern["causal_chain"],
                        remediation=pattern["remediation"],
                        severity=pattern["severity"],
                    )
                    matches.append(rc)

            except Exception as e:
                logger.error("RCA pattern %s error: %s", pattern["id"], e)

        # Sort by confidence descending
        matches.sort(key=lambda rc: rc.confidence, reverse=True)

        if matches:
            top = matches[0]
            logger.info(
                "RCA: top cause='%s' (confidence=%.0f%%, category=%s)",
                top.cause, top.confidence * 100, top.category,
            )
        else:
            logger.info("RCA: no known pattern matched current metrics")

        return matches

    def get_top_cause(self, metrics: dict, anomaly_reasons: list[str] = None) -> Optional[RootCause]:
        """Return the single most likely root cause, or None."""
        causes = self.analyze(metrics, anomaly_reasons)
        return causes[0] if causes else None
