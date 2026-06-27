"""
Anomaly Detection Models — Isolation Forest + Z-Score Fallback + LSTM
=====================================================================

This module implements a production-grade ML pipeline for real-time
anomaly detection on Kubernetes system metrics.

Architecture:
─────────────
  ┌─────────────────────────────────────────────────────┐
  │                  EnsembleDetector                    │
  │                                                     │
  │   ┌──────────────┐  ┌───────────┐  ┌────────────┐  │
  │   │  Isolation    │  │  Z-Score  │  │   LSTM     │  │
  │   │  Forest       │  │  Fallback │  │   Seq.     │  │
  │   │  (primary)    │  │  (early)  │  │   Pred.    │  │
  │   └──────────────┘  └───────────┘  └────────────┘  │
  │              ↓              ↓             ↓         │
  │         weighted ensemble score = final decision    │
  └─────────────────────────────────────────────────────┘

WHY THREE MODELS:
  1. Z-Score: Immediate detection with just 5 samples (covers blind phase)
  2. Isolation Forest: Multivariate unsupervised detection (primary)
  3. LSTM: Temporal sequence anomaly detection (catches trends & degradation)

FEATURES (7-element vector):
  [error_rate, p95_latency, request_rate, pod_count,
   cpu_usage, memory_usage_mb, avg_latency]
"""

import logging
import os
import time
import numpy as np
from typing import Optional
from collections import deque
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler, RobustScaler

logger = logging.getLogger("anomaly-detector.model")

# ─── Feature definitions ────────────────────────────────────────────────
FEATURE_NAMES = [
    "error_rate",       # 0: 5xx / total requests
    "p95_latency",      # 1: 95th percentile response time (s)
    "request_rate",     # 2: requests per second
    "pod_count",        # 3: running backend pod count
    "cpu_usage",        # 4: CPU cores used
    "memory_usage_mb",  # 5: working-set memory in MiB
    "avg_latency",      # 6: mean response time (s)
]

NUM_FEATURES = len(FEATURE_NAMES)

# ─── Severity levels ────────────────────────────────────────────────────
SEVERITY_NORMAL = "normal"
SEVERITY_WARNING = "warning"
SEVERITY_CRITICAL = "critical"
SEVERITY_EMERGENCY = "emergency"


# ========================================================================
# Z-Score Fallback Model
# ========================================================================
class ZScoreFallback:
    """
    Simple per-metric Z-score anomaly detector.

    Works with as few as 5 samples — provides immediate anomaly detection
    while the Isolation Forest is still collecting its baseline.

    For each feature, flags anomaly if |z-score| > threshold (default 3.0).
    """

    def __init__(self, z_threshold: float = 3.0, min_samples: int = 5):
        self.z_threshold = z_threshold
        self.min_samples = min_samples
        self.samples: list[list[float]] = []
        self._means: Optional[np.ndarray] = None
        self._stds: Optional[np.ndarray] = None

    def update(self, vector: list[float]) -> None:
        """Add a sample and recompute running statistics."""
        self.samples.append(vector)
        if len(self.samples) >= self.min_samples:
            arr = np.array(self.samples)
            self._means = arr.mean(axis=0)
            self._stds = arr.std(axis=0)
            # Prevent division by zero
            self._stds[self._stds < 1e-9] = 1e-9

    @property
    def is_ready(self) -> bool:
        return self._means is not None

    def predict(self, vector: list[float]) -> dict:
        """
        Score a single vector using per-feature Z-scores.

        Returns dict matching AnomalyModel.predict() format.
        """
        if not self.is_ready:
            return {
                "is_anomaly": False,
                "score": 0.0,
                "severity": SEVERITY_NORMAL,
                "reasons": ["z-score model: collecting samples"],
                "metrics": dict(zip(FEATURE_NAMES, vector)),
                "model_used": "zscore",
            }

        z_scores = np.abs((np.array(vector) - self._means) / self._stds)
        max_z = float(np.max(z_scores))

        # Anomaly if ANY feature exceeds threshold
        is_anomaly = bool(max_z > self.z_threshold)

        reasons = []
        if is_anomaly:
            for i, (name, z) in enumerate(zip(FEATURE_NAMES, z_scores)):
                if z > self.z_threshold:
                    direction = "high" if vector[i] > self._means[i] else "low"
                    reasons.append(
                        f"{name}={vector[i]:.4f} ({direction}, z={z:.1f}, "
                        f"baseline={self._means[i]:.4f}±{self._stds[i]:.4f})"
                    )

        # Convert max_z to a score in [-1, 1] range (negative = anomalous)
        normalized_score = max(1.0 - (max_z / self.z_threshold), -1.0)

        return {
            "is_anomaly": is_anomaly,
            "score": round(normalized_score, 4),
            "severity": _score_to_severity(normalized_score),
            "reasons": reasons,
            "metrics": dict(zip(FEATURE_NAMES, [round(v, 4) for v in vector])),
            "model_used": "zscore",
        }


# ========================================================================
# LSTM Sequence Model (lightweight PyTorch-free implementation)
# ========================================================================
class LSTMSequenceDetector:
    """
    Lightweight sequence-based anomaly detector using prediction error.

    Instead of a full LSTM neural network (which requires PyTorch/TF),
    this uses an exponentially-weighted moving average (EWMA) prediction
    model that captures temporal patterns:

    1. Maintains a sliding window of recent metric vectors
    2. Predicts next vector using EWMA of the window
    3. If prediction error exceeds threshold → temporal anomaly

    This captures TREND anomalies that point-wise detectors miss:
    - Gradual degradation (latency slowly climbing)
    - Periodic pattern breaks (traffic drops during peak hours)
    - Rate-of-change anomalies (sudden spikes vs gradual recovery)
    """

    def __init__(self, window_size: int = 10, alpha: float = 0.3,
                 error_threshold: float = 3.0):
        """
        Args:
            window_size: Number of past vectors to consider
            alpha: EWMA smoothing factor (higher = more recent weight)
            error_threshold: Prediction error z-score threshold for anomaly
        """
        self.window_size = window_size
        self.alpha = alpha
        self.error_threshold = error_threshold
        self.history: deque = deque(maxlen=window_size)
        self.error_history: list[float] = []  # historical prediction errors
        self._error_mean: float = 0.0
        self._error_std: float = 1.0

    @property
    def is_ready(self) -> bool:
        return len(self.history) >= self.window_size

    def update(self, vector: list[float]) -> None:
        """Add a vector to the sliding window."""
        self.history.append(np.array(vector))

    def predict(self, vector: list[float]) -> dict:
        """
        Predict whether this vector is a temporal anomaly.

        1. Use EWMA to predict expected values
        2. Calculate prediction error (MSE)
        3. If error z-score > threshold → anomaly
        """
        if not self.is_ready:
            return {
                "is_anomaly": False,
                "score": 0.0,
                "severity": SEVERITY_NORMAL,
                "reasons": ["lstm: building sequence history"],
                "model_used": "lstm_sequence",
            }

        # EWMA prediction
        weights = np.array([self.alpha * (1 - self.alpha) ** i
                           for i in range(len(self.history) - 1, -1, -1)])
        weights /= weights.sum()

        history_array = np.array(list(self.history))
        predicted = np.average(history_array, axis=0, weights=weights)

        # Prediction error (normalized MSE per feature)
        actual = np.array(vector)
        # Use robust scaling: divide by IQR of history to normalize
        history_std = np.std(history_array, axis=0)
        history_std[history_std < 1e-9] = 1e-9
        normalized_error = np.abs(actual - predicted) / history_std
        mse = float(np.mean(normalized_error ** 2))

        # Track error history for adaptive thresholding
        self.error_history.append(mse)
        if len(self.error_history) > 100:
            self.error_history = self.error_history[-100:]

        if len(self.error_history) >= 5:
            self._error_mean = np.mean(self.error_history)
            self._error_std = max(np.std(self.error_history), 1e-9)

        # Z-score of current error vs historical errors
        error_z = (mse - self._error_mean) / self._error_std
        is_anomaly = error_z > self.error_threshold

        reasons = []
        if is_anomaly:
            # Identify which features deviated most from prediction
            for i, name in enumerate(FEATURE_NAMES):
                if normalized_error[i] > 2.0:
                    trend = "increasing" if actual[i] > predicted[i] else "decreasing"
                    reasons.append(
                        f"{name}: predicted={predicted[i]:.4f}, "
                        f"actual={actual[i]:.4f} ({trend})"
                    )
            if not reasons:
                reasons.append(f"temporal pattern deviation (error_z={error_z:.2f})")

        # Score: lower = more anomalous (matching IF convention)
        score = max(-1.0, 1.0 - error_z / self.error_threshold)

        return {
            "is_anomaly": is_anomaly,
            "score": round(score, 4),
            "severity": _score_to_severity(score),
            "reasons": reasons,
            "model_used": "lstm_sequence",
        }


# ========================================================================
# Main Anomaly Model (Ensemble)
# ========================================================================
class AnomalyModel:
    """
    Ensemble anomaly detector combining Isolation Forest, Z-Score, and
    LSTM sequence prediction.

    Lifecycle:
        1. collect_baseline() — gather normal-state samples during startup
        2. train()            — fit the Isolation Forest + calibrate models
        3. predict()          — ensemble scoring on new metric vectors
        4. save_model()       — persist to disk
        5. load_model()       — restore from disk (skip baseline on restart)

    Prediction priority:
        - If IF not trained + Z-score not ready → "collecting data"
        - If IF not trained + Z-score ready     → Z-score only
        - If IF trained + LSTM not ready        → IF + Z-score ensemble
        - If all models ready                   → full 3-model ensemble
    """

    # Ensemble weights
    WEIGHT_IF = 0.50      # Isolation Forest (primary)
    WEIGHT_ZSCORE = 0.20  # Z-Score (simple, fast)
    WEIGHT_LSTM = 0.30    # LSTM sequence (temporal patterns)

    def __init__(self, contamination: float = 0.1, n_estimators: int = 100,
                 baseline_size: int = 40, anomaly_threshold: float = -0.3):
        """
        Args:
            contamination: Expected fraction of anomalies (0.0 to 0.5).
            n_estimators: Number of trees in the forest.
            baseline_size: Minimum samples needed before IF training.
            anomaly_threshold: Decision function threshold. Scores below = anomaly.
        """
        self.contamination = contamination
        self.anomaly_threshold = anomaly_threshold
        self.baseline_size = baseline_size

        # Primary model: Isolation Forest
        self.model = IsolationForest(
            n_estimators=n_estimators,
            contamination=contamination,
            random_state=42,
            n_jobs=-1,
        )
        self.scaler = StandardScaler()

        # Fallback model: Z-Score
        self.zscore = ZScoreFallback(z_threshold=3.0, min_samples=5)

        # Temporal model: LSTM-like sequence detector
        self.lstm = LSTMSequenceDetector(window_size=10, alpha=0.3)

        # Data storage
        self.baseline_data: list[list[float]] = []
        self.is_trained = False

        # MTTD (Mean Time to Detect) tracking
        self._chaos_start_time: Optional[float] = None
        self._detection_times: list[float] = []
        self._last_detection_time: Optional[float] = None

    # ------------------------------------------------------------------
    # Data validation
    # ------------------------------------------------------------------
    @staticmethod
    def validate_vector(vector: list[float]) -> tuple[bool, str]:
        """
        Validate a metric vector before using it.
        Returns (is_valid, reason).
        """
        if len(vector) != NUM_FEATURES:
            return False, f"expected {NUM_FEATURES} features, got {len(vector)}"

        for i, val in enumerate(vector):
            if val is None:
                return False, f"{FEATURE_NAMES[i]} is None"
            if np.isnan(val) or np.isinf(val):
                return False, f"{FEATURE_NAMES[i]}={val} (NaN or Inf)"
            if val < 0 and FEATURE_NAMES[i] not in ("error_rate",):
                # error_rate can sometimes be slightly negative due to rate() edge cases
                if val < -0.01:
                    return False, f"{FEATURE_NAMES[i]}={val} (unexpected negative)"

        return True, "ok"

    # ------------------------------------------------------------------
    # MTTD tracking
    # ------------------------------------------------------------------
    def mark_chaos_start(self) -> None:
        """Call when chaos injection begins. Starts the detection timer."""
        self._chaos_start_time = time.time()
        logger.info("⏱ Chaos injection started — MTTD timer running")

    def mark_detection(self) -> Optional[float]:
        """
        Call when an anomaly is detected. Returns MTTD in seconds
        if a chaos start was previously marked.
        """
        now = time.time()
        self._last_detection_time = now

        if self._chaos_start_time is not None:
            mttd = now - self._chaos_start_time
            self._detection_times.append(mttd)
            self._chaos_start_time = None  # reset
            logger.info("⏱ MTTD = %.1f seconds", mttd)
            return mttd
        return None

    def get_mttd_stats(self) -> dict:
        """Return MTTD statistics."""
        if not self._detection_times:
            return {"mean_mttd": None, "min_mttd": None, "max_mttd": None,
                    "total_detections": 0}
        return {
            "mean_mttd": round(float(np.mean(self._detection_times)), 2),
            "min_mttd": round(float(np.min(self._detection_times)), 2),
            "max_mttd": round(float(np.max(self._detection_times)), 2),
            "total_detections": len(self._detection_times),
        }

    # ------------------------------------------------------------------
    # Baseline collection
    # ------------------------------------------------------------------
    def collect_baseline(self, metric_vector: list[float]) -> int:
        """
        Add one metric vector to the baseline training set.
        Also feeds Z-Score and LSTM models for early readiness.
        Returns the current baseline size.
        """
        valid, reason = self.validate_vector(metric_vector)
        if not valid:
            logger.warning("Skipping invalid baseline sample: %s", reason)
            return len(self.baseline_data)

        self.baseline_data.append(metric_vector)

        # Feed sub-models so they warm up during baseline
        self.zscore.update(metric_vector)
        self.lstm.update(metric_vector)

        return len(self.baseline_data)

    def has_enough_baseline(self) -> bool:
        """Check if we have enough data to start training."""
        return len(self.baseline_data) >= self.baseline_size

    # ------------------------------------------------------------------
    # Training
    # ------------------------------------------------------------------
    def train(self) -> bool:
        """
        Train the Isolation Forest on collected baseline data.
        Returns True if training succeeded.
        """
        if not self.has_enough_baseline():
            logger.warning(
                "Not enough baseline data: %d/%d samples",
                len(self.baseline_data), self.baseline_size
            )
            return False

        try:
            X = np.array(self.baseline_data)
            logger.info("Training on %d samples x %d features", X.shape[0], X.shape[1])

            # Data quality check
            if np.any(np.isnan(X)) or np.any(np.isinf(X)):
                logger.error("Baseline contains NaN/Inf — filtering out bad rows")
                mask = ~(np.isnan(X).any(axis=1) | np.isinf(X).any(axis=1))
                X = X[mask]
                if len(X) < self.baseline_size // 2:
                    logger.error("Too few valid samples after filtering: %d", len(X))
                    return False

            # Fit scaler and transform
            X_scaled = self.scaler.fit_transform(X)

            # Fit Isolation Forest
            self.model.fit(X_scaled)
            self.is_trained = True

            # Log baseline statistics for each feature
            for i, name in enumerate(FEATURE_NAMES):
                col = X[:, i]
                logger.info(
                    "  %s: mean=%.4f, std=%.4f, min=%.4f, max=%.4f",
                    name, col.mean(), col.std(), col.min(), col.max()
                )

            # Evaluate model on training data (sanity check)
            train_scores = self.model.decision_function(X_scaled)
            train_anomalies = (train_scores < self.anomaly_threshold).sum()
            logger.info(
                "Training sanity check: %d/%d samples below threshold (expected ~%d)",
                train_anomalies, len(X),
                int(len(X) * self.contamination)
            )

            logger.info(
                "✅ Model trained successfully (contamination=%.2f, threshold=%.2f)",
                self.contamination, self.anomaly_threshold
            )
            return True

        except Exception as e:
            logger.error("Training failed: %s", e)
            return False

    # ------------------------------------------------------------------
    # Prediction (ensemble)
    # ------------------------------------------------------------------
    def predict(self, metric_vector: list[float]) -> dict:
        """
        Ensemble prediction using all available models.

        Priority:
            1. If nothing is ready → return "collecting"
            2. If only Z-score ready → Z-score only
            3. If IF trained → IF + Z-score (+ LSTM if ready)
        """
        # Validate input
        valid, reason = self.validate_vector(metric_vector)
        if not valid:
            return {
                "is_anomaly": False,
                "score": 0.0,
                "severity": SEVERITY_NORMAL,
                "reasons": [f"invalid input: {reason}"],
                "metrics": dict(zip(FEATURE_NAMES, metric_vector)),
                "model_used": "none",
                "mttd": None,
            }

        # Feed LSTM with every sample (builds temporal context)
        self.lstm.update(metric_vector)

        # ── Case 1: Nothing trained ──
        if not self.is_trained and not self.zscore.is_ready:
            return {
                "is_anomaly": False,
                "score": 0.0,
                "severity": SEVERITY_NORMAL,
                "reasons": ["models warming up — collecting baseline data"],
                "metrics": dict(zip(FEATURE_NAMES, metric_vector)),
                "model_used": "none",
                "mttd": None,
            }

        # ── Case 2: Only Z-score ready (early detection) ──
        if not self.is_trained:
            result = self.zscore.predict(metric_vector)
            result["mttd"] = None
            if result["is_anomaly"]:
                mttd = self.mark_detection()
                result["mttd"] = mttd
            return result

        # ── Case 3: IF trained → ensemble ──
        try:
            # Isolation Forest prediction
            X = np.array([metric_vector])
            X_scaled = self.scaler.transform(X)
            if_score = float(self.model.decision_function(X_scaled)[0])

            # Z-score prediction
            zs_result = self.zscore.predict(metric_vector)
            zs_score = zs_result["score"]

            # LSTM prediction (if ready)
            lstm_result = self.lstm.predict(metric_vector)
            lstm_score = lstm_result["score"]
            lstm_ready = self.lstm.is_ready

            # ── Ensemble score ──
            if lstm_ready:
                # Full ensemble: IF + Z-score + LSTM
                ensemble_score = (
                    self.WEIGHT_IF * if_score +
                    self.WEIGHT_ZSCORE * zs_score +
                    self.WEIGHT_LSTM * lstm_score
                )
                models_used = "ensemble(IF+ZS+LSTM)"
            else:
                # Partial ensemble: IF + Z-score only
                w_if = self.WEIGHT_IF / (self.WEIGHT_IF + self.WEIGHT_ZSCORE)
                w_zs = self.WEIGHT_ZSCORE / (self.WEIGHT_IF + self.WEIGHT_ZSCORE)
                ensemble_score = w_if * if_score + w_zs * zs_score
                models_used = "ensemble(IF+ZS)"

            is_anomaly = ensemble_score < self.anomaly_threshold

            # Determine severity
            severity = _score_to_severity(ensemble_score, self.anomaly_threshold)

            # Collect reasons from all models
            reasons = []
            if is_anomaly:
                reasons = self._explain_anomaly(metric_vector)

                # Add sub-model insights
                if if_score < self.anomaly_threshold:
                    reasons.append(f"[IF] score={if_score:.4f}")
                if zs_result["is_anomaly"]:
                    reasons.extend([f"[ZS] {r}" for r in zs_result["reasons"][:2]])
                if lstm_ready and lstm_result["is_anomaly"]:
                    reasons.extend([f"[LSTM] {r}" for r in lstm_result["reasons"][:2]])

            # MTTD tracking
            mttd = None
            if is_anomaly:
                mttd = self.mark_detection()

            return {
                "is_anomaly": is_anomaly,
                "score": round(ensemble_score, 4),
                "severity": severity,
                "reasons": reasons,
                "metrics": dict(zip(FEATURE_NAMES, [round(v, 4) for v in metric_vector])),
                "model_used": models_used,
                "sub_scores": {
                    "isolation_forest": round(if_score, 4),
                    "zscore": round(zs_score, 4),
                    "lstm": round(lstm_score, 4) if lstm_ready else None,
                },
                "mttd": mttd,
            }

        except Exception as e:
            logger.error("Prediction error: %s", e)
            return {
                "is_anomaly": False,
                "score": 0.0,
                "severity": SEVERITY_NORMAL,
                "reasons": [f"prediction error: {e}"],
                "metrics": dict(zip(FEATURE_NAMES, metric_vector)),
                "model_used": "error",
                "mttd": None,
            }

    def _explain_anomaly(self, metric_vector: list[float]) -> list[str]:
        """
        Explain which features contributed to the anomaly.
        Compares each feature to baseline mean ± 2σ.
        """
        if not self.baseline_data:
            return ["insufficient baseline data for explanation"]

        baseline = np.array(self.baseline_data)
        means = baseline.mean(axis=0)
        stds = baseline.std(axis=0)

        reasons = []
        for i, (name, val) in enumerate(zip(FEATURE_NAMES, metric_vector)):
            if stds[i] < 1e-9:
                if abs(val - means[i]) > 1e-9:
                    reasons.append(f"{name}={val:.4f} (baseline constant={means[i]:.4f})")
                continue

            z = abs(val - means[i]) / stds[i]
            if z > 2.0:
                direction = "high" if val > means[i] else "low"
                reasons.append(
                    f"{name}={val:.4f} ({direction}, z={z:.1f}, "
                    f"baseline={means[i]:.4f}±{stds[i]:.4f})"
                )

        if not reasons:
            reasons.append("multivariate anomaly (no single dominant feature)")

        return reasons

    # ------------------------------------------------------------------
    # Sliding window retraining
    # ------------------------------------------------------------------
    def retrain_with_recent(self, recent_normal_samples: list[list[float]],
                           keep_ratio: float = 0.5) -> bool:
        """
        Retrain the IF model using a mix of original baseline + recent
        normal samples. Handles concept drift (system behavior evolves).

        Args:
            recent_normal_samples: Recent samples classified as normal
            keep_ratio: Fraction of original baseline to keep (0.0-1.0)
        """
        if not self.is_trained:
            logger.warning("Cannot retrain: model was never trained")
            return False

        if len(recent_normal_samples) < 10:
            logger.info("Not enough recent samples for retraining: %d", len(recent_normal_samples))
            return False

        try:
            # Mix old baseline + new samples
            n_keep = max(5, int(len(self.baseline_data) * keep_ratio))
            mixed = self.baseline_data[-n_keep:] + recent_normal_samples

            X = np.array(mixed)
            logger.info("Retraining on %d samples (%d old + %d new)",
                        len(mixed), n_keep, len(recent_normal_samples))

            X_scaled = self.scaler.fit_transform(X)
            self.model.fit(X_scaled)

            # Update baseline
            self.baseline_data = mixed

            # Also update Z-score model
            self.zscore.samples = mixed
            arr = np.array(mixed)
            self.zscore._means = arr.mean(axis=0)
            self.zscore._stds = arr.std(axis=0)
            self.zscore._stds[self.zscore._stds < 1e-9] = 1e-9

            logger.info("✅ Model retrained successfully")
            return True

        except Exception as e:
            logger.error("Retraining failed: %s", e)
            return False

    # ------------------------------------------------------------------
    # Model persistence
    # ------------------------------------------------------------------
    def save_model(self, path: str) -> bool:
        """
        Save trained model, scaler, and baseline to disk using joblib.
        Returns True on success.
        """
        if not self.is_trained:
            logger.warning("Cannot save: model not trained")
            return False

        try:
            import joblib
            state = {
                "model": self.model,
                "scaler": self.scaler,
                "baseline_data": self.baseline_data,
                "feature_names": FEATURE_NAMES,
                "contamination": self.contamination,
                "anomaly_threshold": self.anomaly_threshold,
                "zscore_samples": self.zscore.samples,
                "zscore_means": self.zscore._means,
                "zscore_stds": self.zscore._stds,
                "detection_times": self._detection_times,
            }

            # Ensure directory exists
            os.makedirs(os.path.dirname(path) if os.path.dirname(path) else ".", exist_ok=True)
            joblib.dump(state, path)

            logger.info("✅ Model saved to %s (%.1f KB)",
                        path, os.path.getsize(path) / 1024)
            return True

        except Exception as e:
            logger.error("Failed to save model: %s", e)
            return False

    def load_model(self, path: str) -> bool:
        """
        Load a previously saved model from disk.
        Returns True if loaded successfully.
        """
        try:
            if not os.path.exists(path):
                logger.info("No saved model at %s", path)
                return False

            import joblib
            state = joblib.load(path)

            # Validate saved feature set matches current
            saved_features = state.get("feature_names", [])
            if saved_features != FEATURE_NAMES:
                logger.warning(
                    "Saved model has different features: %s vs %s — discarding",
                    saved_features, FEATURE_NAMES
                )
                return False

            self.model = state["model"]
            self.scaler = state["scaler"]
            self.baseline_data = state["baseline_data"]
            self.contamination = state.get("contamination", self.contamination)
            self.anomaly_threshold = state.get("anomaly_threshold", self.anomaly_threshold)
            self.is_trained = True

            # Restore Z-score state
            self.zscore.samples = state.get("zscore_samples", self.baseline_data)
            self.zscore._means = state.get("zscore_means")
            self.zscore._stds = state.get("zscore_stds")

            # Restore MTTD history
            self._detection_times = state.get("detection_times", [])

            # Feed baseline into LSTM for warmup
            for sample in self.baseline_data[-self.lstm.window_size:]:
                self.lstm.update(sample)

            logger.info(
                "✅ Model loaded from %s (%d baseline samples, %d features)",
                path, len(self.baseline_data), len(FEATURE_NAMES)
            )
            return True

        except Exception as e:
            logger.error("Failed to load model: %s", e)
            return False

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------
    def get_status(self) -> dict:
        """Return comprehensive model status for the API."""
        return {
            "is_trained": self.is_trained,
            "baseline_samples": len(self.baseline_data),
            "required_samples": self.baseline_size,
            "contamination": self.contamination,
            "threshold": self.anomaly_threshold,
            "feature_count": NUM_FEATURES,
            "feature_names": FEATURE_NAMES,
            "models": {
                "isolation_forest": self.is_trained,
                "zscore": self.zscore.is_ready,
                "lstm_sequence": self.lstm.is_ready,
            },
            "ensemble_weights": {
                "isolation_forest": self.WEIGHT_IF,
                "zscore": self.WEIGHT_ZSCORE,
                "lstm": self.WEIGHT_LSTM,
            },
            "mttd": self.get_mttd_stats(),
        }


# ========================================================================
# Helpers
# ========================================================================
def _score_to_severity(score: float, threshold: float = -0.3) -> str:
    """
    Map an anomaly score to a severity level.

    Score ranges (lower = more anomalous):
        score >= 0.0                  → normal
        threshold <= score < 0.0      → warning
        threshold*2 <= score < thresh → critical
        score < threshold*2           → emergency
    """
    if score >= 0.0:
        return SEVERITY_NORMAL
    if score >= threshold:
        return SEVERITY_WARNING
    if score >= threshold * 2:
        return SEVERITY_CRITICAL
    return SEVERITY_EMERGENCY
