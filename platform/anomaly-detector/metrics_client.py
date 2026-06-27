"""
Prometheus Metrics Client
=========================
Queries Prometheus HTTP API for the metrics used by the anomaly detector.

Provides 7 features for the ML model:
  1. error_rate      - 5xx / total requests
  2. p95_latency     - 95th-percentile response time
  3. request_rate    - requests per second
  4. pod_count       - running backend pods
  5. cpu_usage       - CPU pressure normalized to backend CPU limit
  6. memory_usage_mb - container working-set memory in MiB
  7. avg_latency     - mean response time (complements p95)
"""

import logging
import os
import sys
from typing import Optional

import requests

# Add parent directory to path to import state_model
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    from state_model import SystemState
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    from state_model import SystemState

logger = logging.getLogger("anomaly-detector.metrics")


class PrometheusClient:
    """Thin wrapper around the Prometheus query API."""

    _APP_FILTER = 'endpoint!~"/metrics|/health|/chaos/config"'

    def __init__(self, base_url: str = "http://prometheus-svc:9090", timeout: int = 5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.namespace = os.getenv("NAMESPACE", "chaos-demo")
        self.query_window = os.getenv("PROM_QUERY_WINDOW", "15s")
        self.cpu_window = os.getenv("PROM_CPU_WINDOW", self.query_window)
        self.cpu_limit_cores = max(
            float(os.getenv("TARGET_CPU_LIMIT_CORES", os.getenv("BACKEND_CPU_LIMIT_CORES", "0.3"))),
            0.01,
        )

    def query(self, promql: str) -> Optional[float]:
        """
        Run an instant PromQL query and return the first scalar result.
        Returns None if the query fails or returns no data.
        """
        try:
            resp = requests.get(
                f"{self.base_url}/api/v1/query",
                params={"query": promql},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()

            if data["status"] != "success":
                logger.warning("Prometheus query failed: %s", data)
                return None

            results = data["data"]["result"]
            if not results:
                return None

            return float(results[0]["value"][1])
        except requests.exceptions.ConnectionError:
            logger.error("Cannot connect to Prometheus at %s", self.base_url)
            return None
        except Exception as e:
            logger.error("Prometheus query error: %s | query=%s", e, promql)
            return None

    def query_all(self, promql: str) -> list[dict]:
        """
        Run a PromQL query and return all results with labels.
        Returns [{"labels": {...}, "value": float}, ...]
        """
        try:
            resp = requests.get(
                f"{self.base_url}/api/v1/query",
                params={"query": promql},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()

            if data["status"] != "success" or not data["data"]["result"]:
                return []

            return [
                {"labels": r["metric"], "value": float(r["value"][1])}
                for r in data["data"]["result"]
            ]
        except Exception as e:
            logger.error("Prometheus query_all error: %s", e)
            return []

    def is_reachable(self) -> bool:
        """Check if Prometheus is up."""
        try:
            resp = requests.get(f"{self.base_url}/-/ready", timeout=3)
            return resp.status_code == 200
        except Exception:
            return False

    def _pod_matcher(self, app: str) -> str:
        return f'job="kubernetes-pods",namespace="{self.namespace}",app="{app}"'

    def _request_matcher(self, app: str) -> str:
        return f'{self._pod_matcher(app)},{self._APP_FILTER}'

    def _normalize_cpu_usage(self, raw_cpu_cores: Optional[float]) -> Optional[float]:
        if raw_cpu_cores is None:
            return None
        return max(0.0, min(2.0, raw_cpu_cores / self.cpu_limit_cores))

    def get_error_rate(self, app: str = "backend", window: Optional[str] = None) -> Optional[float]:
        """Error rate as a ratio: errors / total app requests (excludes infra endpoints)."""
        window = window or self.query_window
        return self.query(
            f'sum(rate(http_errors_total{{{self._request_matcher(app)}}}[{window}]))'
            f' / clamp_min(sum(rate(http_requests_total{{{self._request_matcher(app)}}}[{window}])), 0.001)'
        )

    def get_p95_latency(self, app: str = "backend", window: Optional[str] = None) -> Optional[float]:
        """P95 request latency in seconds (app endpoints only)."""
        window = window or self.query_window
        return self.query(
            f'histogram_quantile(0.95, sum(rate('
            f'request_latency_seconds_bucket{{{self._request_matcher(app)}}}[{window}])) by (le))'
        )

    def get_request_rate(self, app: str = "backend", window: Optional[str] = None) -> Optional[float]:
        """App requests per second (excludes infra endpoints)."""
        window = window or self.query_window
        return self.query(
            f'sum(rate(http_requests_total{{{self._request_matcher(app)}}}[{window}]))'
        )

    def get_pod_count(self, app: str = "backend") -> Optional[float]:
        """Number of running backend pods."""
        val = self.query(f'count(up{{{self._pod_matcher(app)}}} == 1)')
        if val is not None:
            return val
        return 1.0

    def get_cpu_usage(self, app: str = "backend", window: Optional[str] = None) -> Optional[float]:
        """
        CPU pressure normalized to the configured backend CPU limit.
        Falls back from cAdvisor -> backend-reported container gauge -> process gauge.
        """
        window = window or self.cpu_window
        val = self.query(
            f'sum(rate(container_cpu_usage_seconds_total'
            f'{{container="{app}", image!=""}}[{window}]))'
        )
        if val is not None:
            return self._normalize_cpu_usage(val)

        val = self.query(f'sum(container_cpu_usage_cores{{{self._pod_matcher(app)}}})')
        if val is not None:
            return self._normalize_cpu_usage(val)

        return self._normalize_cpu_usage(
            self.query(
                f'sum(rate(process_cpu_seconds_total{{{self._pod_matcher(app)}}}[{window}]))'
            )
        )

    def get_memory_usage(self, app: str = "backend") -> Optional[float]:
        """
        Container working-set memory in MiB.
        Falls back from cAdvisor -> backend-reported container gauge -> process gauge.
        """
        val = self.query(
            f'sum(container_memory_working_set_bytes'
            f'{{container="{app}", image!=""}})'
        )
        if val is not None:
            return val / (1024 * 1024)

        val = self.query(f'sum(container_memory_usage_mb{{{self._pod_matcher(app)}}})')
        if val is not None:
            return val

        val = self.query(
            f'sum(process_resident_memory_bytes{{{self._pod_matcher(app)}}})'
        )
        if val is not None:
            return val / (1024 * 1024)
        return None

    def get_avg_latency(self, app: str = "backend", window: Optional[str] = None) -> Optional[float]:
        """
        Mean request latency in seconds.
        Complements p95; together they capture both typical and tail latency.
        """
        window = window or self.query_window
        return self.query(
            f'sum(rate(request_latency_seconds_sum{{{self._request_matcher(app)}}}[{window}]))'
            f' / clamp_min(sum(rate(request_latency_seconds_count{{{self._request_matcher(app)}}}[{window}])), 0.001)'
        )

    def get_metric_vector(self, app: str = "backend") -> Optional[list[float]]:
        """
        Fetch all 7 metrics as a single vector for the ML model.
        Returns [error_rate, p95_latency, request_rate, pod_count,
                 cpu_usage, memory_usage_mb, avg_latency]
        """
        state = self.get_system_state(app)
        if state is None:
            return None
        return state.to_feature_vector()

    def get_system_state(self, app: str = "backend", prev_state: Optional[SystemState] = None) -> Optional[SystemState]:
        """
        Fetch metrics and return a structured SystemState object.
        """
        try:
            metrics = {
                "error_rate": self.get_error_rate(app) or 0.0,
                "p95_latency": self.get_p95_latency(app) or 0.0,
                "request_rate": self.get_request_rate(app) or 0.0,
                "pod_count": self.get_pod_count(app),
                "cpu_usage": self.get_cpu_usage(app) or 0.0,
                "memory_usage_mb": self.get_memory_usage(app) or 0.0,
                "avg_latency": self.get_avg_latency(app) or 0.0,
            }

            if metrics["pod_count"] is None:
                logger.warning("Could not fetch pod count for app=%s", app)
                return None

            return SystemState.from_prometheus(metrics, prev_state=prev_state)
        except Exception as e:
            logger.error("Error building system state: %s", e)
            return None
