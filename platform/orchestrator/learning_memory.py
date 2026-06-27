"""
Learning Memory — Incident Knowledge Base
==========================================
Stores past anomalies, actions taken, and their outcomes to enable
the system to learn from experience. Provides:

1. Historical incident lookup
2. Action effectiveness scoring
3. Pattern-based recommendation boosting
4. Persistent storage (JSON file, upgradeable to DB)

Design:
  Each incident record:
  {
    id, timestamp, anomaly_type, metrics, rca_cause,
    action_taken, action_result, recovery_time, success
  }
"""

import os
import json
import time
import logging
from datetime import datetime
from typing import Optional
from dataclasses import dataclass, field, asdict

logger = logging.getLogger("orchestrator.memory")

MEMORY_FILE = os.getenv("MEMORY_FILE", "/tmp/healing_memory.json")


@dataclass
class IncidentRecord:
    """Single incident: anomaly + action + outcome."""
    id: str
    timestamp: str
    anomaly_type: str
    metrics: dict
    score: float
    rca_cause: str
    rca_confidence: float
    action_taken: str
    action_parameters: dict
    action_result: str          # success, failed, skipped
    recovery_time_seconds: float  # 0 if not yet recovered
    success: bool
    nl_summary: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class LearningMemory:
    """
    Persistent learning memory for the self-healing system.
    Tracks incidents and action outcomes to improve future decisions.
    """

    def __init__(self, memory_file: str = MEMORY_FILE, max_records: int = 500):
        self.memory_file = memory_file
        self.max_records = max_records
        self.incidents: list[dict] = []
        self._action_stats: dict[str, dict] = {}  # action_type → {success, fail, total}
        self._pattern_stats: dict[str, dict] = {}  # anomaly_type → {action → success_rate}
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load(self):
        """Load memory from disk."""
        try:
            if os.path.exists(self.memory_file):
                with open(self.memory_file, "r") as f:
                    data = json.load(f)
                self.incidents = data.get("incidents", [])
                self._rebuild_stats()
                logger.info("Loaded %d incidents from memory", len(self.incidents))
            else:
                logger.info("No memory file found — starting fresh")
        except Exception as e:
            logger.error("Failed to load memory: %s", e)
            self.incidents = []

    def _save(self):
        """Persist memory to disk."""
        try:
            os.makedirs(os.path.dirname(self.memory_file) or ".", exist_ok=True)
            with open(self.memory_file, "w") as f:
                json.dump({
                    "incidents": self.incidents[-self.max_records:],
                    "stats": {
                        "action_effectiveness": self._action_stats,
                        "pattern_stats": self._pattern_stats,
                    },
                    "last_updated": datetime.utcnow().isoformat(),
                }, f, indent=2, default=str)
        except Exception as e:
            logger.error("Failed to save memory: %s", e)

    def _rebuild_stats(self):
        """Rebuild statistics from incident history."""
        self._action_stats.clear()
        self._pattern_stats.clear()
        for inc in self.incidents:
            self._update_stats(inc)

    def _update_stats(self, incident: dict):
        """Update running statistics for an incident."""
        action = incident.get("action_taken", "unknown")
        anomaly = incident.get("anomaly_type", "unknown")
        success = incident.get("success", False)

        # Action stats
        if action not in self._action_stats:
            self._action_stats[action] = {"success": 0, "fail": 0, "total": 0}
        self._action_stats[action]["total"] += 1
        if success:
            self._action_stats[action]["success"] += 1
        else:
            self._action_stats[action]["fail"] += 1

        # Pattern stats
        if anomaly not in self._pattern_stats:
            self._pattern_stats[anomaly] = {}
        if action not in self._pattern_stats[anomaly]:
            self._pattern_stats[anomaly][action] = {"success": 0, "total": 0}
        self._pattern_stats[anomaly][action]["total"] += 1
        if success:
            self._pattern_stats[anomaly][action]["success"] += 1

    # ------------------------------------------------------------------
    # Record incidents
    # ------------------------------------------------------------------
    def record_incident(self, record: IncidentRecord):
        """Store a completed incident record."""
        incident_dict = record.to_dict()
        self.incidents.append(incident_dict)

        # Trim
        if len(self.incidents) > self.max_records:
            self.incidents = self.incidents[-self.max_records:]

        self._update_stats(incident_dict)
        self._save()

        logger.info(
            "Incident recorded: #%s type=%s action=%s success=%s",
            record.id, record.anomaly_type, record.action_taken, record.success,
        )

    def start_incident(self, anomaly_type: str, metrics: dict, score: float,
                       rca_cause: str, rca_confidence: float,
                       action: str, parameters: dict) -> str:
        """Start tracking an incident. Returns incident ID."""
        incident_id = f"INC-{int(time.time())}-{anomaly_type[:8]}"

        self._pending = {
            "id": incident_id,
            "timestamp": datetime.utcnow().isoformat(),
            "anomaly_type": anomaly_type,
            "metrics": metrics,
            "score": score,
            "rca_cause": rca_cause,
            "rca_confidence": rca_confidence,
            "action_taken": action,
            "action_parameters": parameters,
            "start_time": time.time(),
        }
        return incident_id

    def complete_incident(self, success: bool, result: str, nl_summary: str = ""):
        """Finalize the pending incident with outcome."""
        if not hasattr(self, "_pending") or not self._pending:
            return

        p = self._pending
        recovery_time = time.time() - p.pop("start_time", time.time())

        record = IncidentRecord(
            id=p["id"],
            timestamp=p["timestamp"],
            anomaly_type=p["anomaly_type"],
            metrics=p["metrics"],
            score=p["score"],
            rca_cause=p["rca_cause"],
            rca_confidence=p["rca_confidence"],
            action_taken=p["action_taken"],
            action_parameters=p["action_parameters"],
            action_result=result,
            recovery_time_seconds=round(recovery_time, 1),
            success=success,
            nl_summary=nl_summary,
        )
        self.record_incident(record)
        self._pending = None

    # ------------------------------------------------------------------
    # Queries — used by decision engine for confidence boosting
    # ------------------------------------------------------------------
    def get_action_success_rate(self, action: str) -> float:
        """Historical success rate for an action type (0.0–1.0)."""
        stats = self._action_stats.get(action, {})
        total = stats.get("total", 0)
        if total == 0:
            return 0.5  # neutral prior
        return stats.get("success", 0) / total

    def get_best_action_for_anomaly(self, anomaly_type: str) -> Optional[str]:
        """Return the action with highest success rate for this anomaly type."""
        pattern = self._pattern_stats.get(anomaly_type, {})
        if not pattern:
            return None

        best_action = None
        best_rate = 0.0

        for action, stats in pattern.items():
            total = stats.get("total", 0)
            if total < 2:
                continue  # not enough data
            rate = stats.get("success", 0) / total
            if rate > best_rate:
                best_rate = rate
                best_action = action

        if best_action:
            logger.info(
                "Memory recommends '%s' for '%s' (%.0f%% success rate)",
                best_action, anomaly_type, best_rate * 100,
            )
        return best_action

    def get_confidence_boost(self, anomaly_type: str, proposed_action: str) -> float:
        """
        Return a confidence adjustment (-0.2 to +0.2) based on past outcomes.
        Positive = boost confidence, negative = reduce it.
        """
        pattern = self._pattern_stats.get(anomaly_type, {})
        action_stats = pattern.get(proposed_action, {})
        total = action_stats.get("total", 0)

        if total < 3:
            return 0.0  # not enough history

        success_rate = action_stats.get("success", 0) / total

        if success_rate > 0.8:
            return 0.15   # strong positive signal
        elif success_rate > 0.6:
            return 0.05   # weak positive
        elif success_rate < 0.3:
            return -0.15  # this action often fails for this anomaly
        elif success_rate < 0.5:
            return -0.05
        return 0.0

    def get_recent_incidents(self, limit: int = 20) -> list[dict]:
        """Return most recent incidents."""
        return list(reversed(self.incidents[-limit:]))

    def get_stats(self) -> dict:
        """Return learning memory statistics."""
        return {
            "total_incidents": len(self.incidents),
            "action_effectiveness": {
                action: {
                    **stats,
                    "success_rate": f"{stats['success']/max(stats['total'],1):.0%}",
                }
                for action, stats in self._action_stats.items()
            },
            "pattern_recommendations": {
                anomaly: {
                    action: f"{s['success']}/{s['total']} ({s['success']/max(s['total'],1):.0%})"
                    for action, s in actions.items()
                }
                for anomaly, actions in self._pattern_stats.items()
            },
        }
