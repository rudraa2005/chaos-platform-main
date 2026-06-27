"""
Unit tests for the anomaly detection ML pipeline.
Run: python -m pytest test_model.py -v
"""

import os
import sys
import tempfile
import numpy as np
import pytest

# Add parent dir to path
sys.path.insert(0, os.path.dirname(__file__))

from model import (
    AnomalyModel, ZScoreFallback, LSTMSequenceDetector,
    FEATURE_NAMES, NUM_FEATURES,
    SEVERITY_NORMAL, SEVERITY_WARNING, SEVERITY_CRITICAL, SEVERITY_EMERGENCY,
    _score_to_severity,
)


# ── Helpers ──────────────────────────────────────────────────────────

def make_normal_vector():
    """Generate a realistic 'normal' metric vector."""
    return [
        np.random.uniform(0.001, 0.02),   # error_rate
        np.random.uniform(0.05, 0.15),     # p95_latency
        np.random.uniform(8.0, 12.0),      # request_rate
        3.0,                                # pod_count
        np.random.uniform(0.1, 0.3),       # cpu_usage
        np.random.uniform(80, 120),         # memory_usage_mb
        np.random.uniform(0.03, 0.08),     # avg_latency
    ]

def make_anomalous_vector():
    """Generate a clearly anomalous metric vector."""
    return [
        0.85,     # error_rate: extremely high
        5.5,      # p95_latency: very high
        1.0,      # request_rate: very low
        1.0,      # pod_count: pod down
        0.95,     # cpu_usage: near 100%
        450.0,    # memory_usage_mb: very high
        3.2,      # avg_latency: very high
    ]


# ── Feature Vector Tests ────────────────────────────────────────────

class TestFeatureVector:
    def test_feature_count(self):
        """Feature vector has 7 features."""
        assert NUM_FEATURES == 7

    def test_feature_names(self):
        """All expected feature names are present."""
        expected = ["error_rate", "p95_latency", "request_rate", "pod_count",
                    "cpu_usage", "memory_usage_mb", "avg_latency"]
        assert FEATURE_NAMES == expected

    def test_normal_vector_size(self):
        """Normal vector has correct number of features."""
        v = make_normal_vector()
        assert len(v) == NUM_FEATURES


# ── Data Validation Tests ────────────────────────────────────────────

class TestDataValidation:
    def test_valid_vector(self):
        model = AnomalyModel()
        valid, reason = model.validate_vector(make_normal_vector())
        assert valid
        assert reason == "ok"

    def test_wrong_length(self):
        model = AnomalyModel()
        valid, reason = model.validate_vector([1.0, 2.0, 3.0])
        assert not valid
        assert "expected 7" in reason

    def test_nan_value(self):
        model = AnomalyModel()
        v = make_normal_vector()
        v[2] = float('nan')
        valid, reason = model.validate_vector(v)
        assert not valid
        assert "NaN" in reason

    def test_inf_value(self):
        model = AnomalyModel()
        v = make_normal_vector()
        v[1] = float('inf')
        valid, reason = model.validate_vector(v)
        assert not valid
        assert "Inf" in reason


# ── Z-Score Fallback Tests ───────────────────────────────────────────

class TestZScoreFallback:
    def test_not_ready_initially(self):
        zs = ZScoreFallback(min_samples=5)
        assert not zs.is_ready

    def test_ready_after_min_samples(self):
        zs = ZScoreFallback(min_samples=5)
        for _ in range(5):
            zs.update(make_normal_vector())
        assert zs.is_ready

    def test_normal_not_anomalous(self):
        zs = ZScoreFallback(min_samples=5)
        for _ in range(20):
            zs.update(make_normal_vector())

        result = zs.predict(make_normal_vector())
        assert not result["is_anomaly"]
        assert result["model_used"] == "zscore"

    def test_anomalous_detected(self):
        zs = ZScoreFallback(min_samples=5, z_threshold=3.0)
        for _ in range(20):
            zs.update(make_normal_vector())

        result = zs.predict(make_anomalous_vector())
        assert result["is_anomaly"]
        assert len(result["reasons"]) > 0
        assert result["model_used"] == "zscore"

    def test_severity_in_result(self):
        zs = ZScoreFallback(min_samples=5)
        for _ in range(10):
            zs.update(make_normal_vector())

        result = zs.predict(make_anomalous_vector())
        assert "severity" in result


# ── LSTM Sequence Detector Tests ─────────────────────────────────────

class TestLSTMSequenceDetector:
    def test_not_ready_initially(self):
        lstm = LSTMSequenceDetector(window_size=5)
        assert not lstm.is_ready

    def test_ready_after_window(self):
        lstm = LSTMSequenceDetector(window_size=5)
        for _ in range(5):
            lstm.update(make_normal_vector())
        assert lstm.is_ready

    def test_stable_sequence_no_anomaly(self):
        lstm = LSTMSequenceDetector(window_size=5, error_threshold=3.0)
        # Build history with normal data
        for _ in range(20):
            v = make_normal_vector()
            lstm.update(v)

        result = lstm.predict(make_normal_vector())
        assert not result["is_anomaly"]
        assert result["model_used"] == "lstm_sequence"

    def test_sudden_spike_detected(self):
        lstm = LSTMSequenceDetector(window_size=10, error_threshold=2.0)
        # Build stable baseline
        for _ in range(30):
            lstm.update(make_normal_vector())
            lstm.predict(make_normal_vector())  # build error history

        result = lstm.predict(make_anomalous_vector())
        assert result["is_anomaly"]


# ── Isolation Forest (Main Model) Tests ──────────────────────────────

class TestAnomalyModel:
    def _trained_model(self, n_samples=50):
        """Create and train a model with normal data."""
        model = AnomalyModel(baseline_size=n_samples, contamination=0.1)
        for _ in range(n_samples):
            model.collect_baseline(make_normal_vector())
        assert model.train()
        return model

    def test_baseline_collection(self):
        model = AnomalyModel(baseline_size=10)
        for i in range(10):
            count = model.collect_baseline(make_normal_vector())
            assert count == i + 1
        assert model.has_enough_baseline()

    def test_invalid_baseline_skipped(self):
        model = AnomalyModel(baseline_size=5)
        v = make_normal_vector()
        v[0] = float('nan')
        count = model.collect_baseline(v)
        assert count == 0  # skipped

    def test_training(self):
        model = self._trained_model(30)
        assert model.is_trained

    def test_predict_normal(self):
        model = self._trained_model(50)
        result = model.predict(make_normal_vector())
        assert not result["is_anomaly"]
        assert "score" in result
        assert "severity" in result
        assert "sub_scores" in result
        assert result["model_used"].startswith("ensemble")

    def test_predict_anomaly(self):
        model = self._trained_model(50)
        result = model.predict(make_anomalous_vector())
        assert result["is_anomaly"]
        assert result["score"] < 0
        assert len(result["reasons"]) > 0
        assert result["severity"] in (SEVERITY_WARNING, SEVERITY_CRITICAL, SEVERITY_EMERGENCY)

    def test_predict_untrained_zscore_fallback(self):
        """When IF not trained but Z-score ready, should use Z-score."""
        model = AnomalyModel(baseline_size=100)  # won't reach
        for _ in range(10):
            model.collect_baseline(make_normal_vector())
        # Not enough for IF, but Z-score is ready
        assert not model.is_trained
        assert model.zscore.is_ready

        result = model.predict(make_anomalous_vector())
        assert result["model_used"] == "zscore"
        assert result["is_anomaly"]

    def test_predict_nothing_ready(self):
        """When nothing trained, should return safe default."""
        model = AnomalyModel(baseline_size=100)
        result = model.predict(make_normal_vector())
        assert not result["is_anomaly"]
        assert result["model_used"] == "none"

    def test_ensemble_sub_scores(self):
        model = self._trained_model(50)
        result = model.predict(make_anomalous_vector())
        assert "sub_scores" in result
        assert "isolation_forest" in result["sub_scores"]
        assert "zscore" in result["sub_scores"]

    def test_severity_levels(self):
        assert _score_to_severity(0.5) == SEVERITY_NORMAL
        assert _score_to_severity(-0.1) == SEVERITY_WARNING
        assert _score_to_severity(-0.4) == SEVERITY_CRITICAL
        assert _score_to_severity(-0.8) == SEVERITY_EMERGENCY


# ── Model Persistence Tests ──────────────────────────────────────────

class TestModelPersistence:
    def test_save_and_load(self):
        # Train original model
        model1 = AnomalyModel(baseline_size=30)
        for _ in range(30):
            model1.collect_baseline(make_normal_vector())
        model1.train()

        # Save
        with tempfile.NamedTemporaryFile(suffix=".joblib", delete=False) as f:
            path = f.name

        try:
            assert model1.save_model(path)
            assert os.path.exists(path)

            # Load into new model
            model2 = AnomalyModel(baseline_size=30)
            assert not model2.is_trained
            assert model2.load_model(path)
            assert model2.is_trained

            # Predictions should be similar
            test_vec = make_normal_vector()
            r1 = model1.predict(test_vec)
            r2 = model2.predict(test_vec)

            assert r1["is_anomaly"] == r2["is_anomaly"]
            # Scores should be close (LSTM state may differ slightly)
            assert abs(r1["sub_scores"]["isolation_forest"] -
                      r2["sub_scores"]["isolation_forest"]) < 0.01
        finally:
            os.unlink(path)

    def test_save_untrained_fails(self):
        model = AnomalyModel()
        assert not model.save_model("/tmp/should_not_exist.joblib")

    def test_load_nonexistent(self):
        model = AnomalyModel()
        assert not model.load_model("/tmp/nonexistent_model.joblib")


# ── MTTD Tests ───────────────────────────────────────────────────────

class TestMTTD:
    def test_mttd_tracking(self):
        model = AnomalyModel(baseline_size=30)
        for _ in range(30):
            model.collect_baseline(make_normal_vector())
        model.train()

        # Mark chaos start
        model.mark_chaos_start()
        import time
        time.sleep(0.1)

        # Trigger detection
        mttd = model.mark_detection()
        assert mttd is not None
        assert mttd >= 0.1

        stats = model.get_mttd_stats()
        assert stats["total_detections"] == 1
        assert stats["mean_mttd"] >= 0.1

    def test_mttd_no_chaos(self):
        model = AnomalyModel()
        mttd = model.mark_detection()
        assert mttd is None


# ── Retraining Tests ──────────────────────────────────────────────────

class TestRetraining:
    def test_retrain_with_recent(self):
        model = AnomalyModel(baseline_size=30)
        for _ in range(30):
            model.collect_baseline(make_normal_vector())
        model.train()

        # Collect "recent normal" samples
        recent = [make_normal_vector() for _ in range(20)]
        assert model.retrain_with_recent(recent)

    def test_retrain_untrained_fails(self):
        model = AnomalyModel(baseline_size=100)
        recent = [make_normal_vector() for _ in range(20)]
        assert not model.retrain_with_recent(recent)


# ── Integration Test ──────────────────────────────────────────────────

class TestEndToEnd:
    def test_full_lifecycle(self):
        """Test complete lifecycle: baseline → train → predict → save → load."""
        model = AnomalyModel(baseline_size=20, contamination=0.1)

        # Phase 1: Collect baseline
        for _ in range(20):
            model.collect_baseline(make_normal_vector())

        # Z-score should be ready before IF
        assert model.zscore.is_ready
        assert not model.is_trained

        # Phase 2: Train
        assert model.train()
        assert model.is_trained

        # Phase 3: Predict normal
        normal_result = model.predict(make_normal_vector())
        assert not normal_result["is_anomaly"]
        assert normal_result["severity"] == SEVERITY_NORMAL

        # Phase 4: Predict anomaly
        anomaly_result = model.predict(make_anomalous_vector())
        assert anomaly_result["is_anomaly"]
        assert anomaly_result["severity"] != SEVERITY_NORMAL
        assert len(anomaly_result["reasons"]) > 0

        # Phase 5: Save and load
        with tempfile.NamedTemporaryFile(suffix=".joblib", delete=False) as f:
            path = f.name
        try:
            model.save_model(path)

            model2 = AnomalyModel(baseline_size=20)
            model2.load_model(path)

            result2 = model2.predict(make_anomalous_vector())
            assert result2["is_anomaly"]
        finally:
            os.unlink(path)

        # Phase 6: Status check
        status = model.get_status()
        assert status["is_trained"]
        assert status["feature_count"] == 7
        assert status["models"]["isolation_forest"]
        assert status["models"]["zscore"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
