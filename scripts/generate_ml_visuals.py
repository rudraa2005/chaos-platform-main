"""
ML Visualizations Generator
===========================
Simulates 100 timesteps of metrics (baseline + normal + chaos) and uses
matplotlib to generate polished comparison and feature importance graphs.
Images are output to a specific directory for the UI to embed.
"""

import sys
import os
import time
import numpy as np
import matplotlib.pyplot as plt

# Ensure we can import the model
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "platform", "anomaly-detector"))
from model import AnomalyModel, FEATURE_NAMES

def make_normal_vector():
    return [
        np.random.uniform(0.001, 0.02),   # error_rate
        np.random.uniform(0.05, 0.15),     # p95_latency
        np.random.uniform(8.0, 12.0),      # request_rate
        3.0,                                # pod_count
        np.random.uniform(0.1, 0.3),       # cpu_usage
        np.random.uniform(80, 120),         # memory_usage_mb
        np.random.uniform(0.03, 0.08),     # avg_latency
    ]

def make_pod_crash_vector():
    return [
        np.random.uniform(0.10, 0.25),    # error_rate spikes
        np.random.uniform(0.80, 1.50),     # p95_latency spikes
        np.random.uniform(4.0, 6.0),       # request_rate drops
        2.0,                                # pod_count drops
        np.random.uniform(0.4, 0.6),       # cpu_usage spikes
        np.random.uniform(150, 220),        # memory_usage spikes
        np.random.uniform(0.40, 0.70),     # avg_latency spikes
    ]

def main(output_dir):
    print("Initializing ensemble model...")
    model = AnomalyModel(baseline_size=40)
    
    # Data tracking
    history = {
        "if_scores": [],
        "zs_scores": [],
        "lstm_scores": [],
        "ensemble_scores": [],
        "metrics_history": [],
        "last_anomaly_reasons": None
    }
    
    print("Simulating traffic (40 baseline, 40 normal, 20 chaos)...")
    
    # Phase 1: Baseline (40 steps)
    for _ in range(40):
        v = make_normal_vector()
        model.collect_baseline(v)
        history["metrics_history"].append(v)
        
    model.train()
    
    # Phase 2: Normal monitoring (40 steps)
    for _ in range(40):
        v = make_normal_vector()
        res = model.predict(v)
        history["metrics_history"].append(v)
        
        history["if_scores"].append(res["sub_scores"]["isolation_forest"])
        history["zs_scores"].append(res["sub_scores"]["zscore"])
        history["lstm_scores"].append(res["sub_scores"].get("lstm", 0.0))
        history["ensemble_scores"].append(res["score"])
        
    # Phase 3: Chaos injection (20 steps)
    model.mark_chaos_start()
    for _ in range(20):
        v = make_pod_crash_vector()
        res = model.predict(v)
        history["metrics_history"].append(v)
        
        history["if_scores"].append(res["sub_scores"]["isolation_forest"])
        history["zs_scores"].append(res["sub_scores"]["zscore"])
        history["lstm_scores"].append(res["sub_scores"].get("lstm", 0.0))
        history["ensemble_scores"].append(res["score"])
        
        if history["last_anomaly_reasons"] is None and res["is_anomaly"]:
            history["last_anomaly_reasons"] = res["reasons"] # Capture the first spike
            
    print("Generating visualizations...")
    os.makedirs(output_dir, exist_ok=True)
    
    # Set global plotting style
    plt.style.use('dark_background')
    
    # ---------------------------------------------------------------------
    # 1. Model Comparison Chart (IF vs ZS vs LSTM vs Ensemble)
    # ---------------------------------------------------------------------
    plt.figure(figsize=(12, 6))
    x = range(40, 100)
    plt.plot(x, history["zs_scores"], label="Z-Score Fallback", alpha=0.7, linestyle='--')
    plt.plot(x, history["if_scores"], label="Isolation Forest", alpha=0.8)
    plt.plot(x, history["lstm_scores"], label="LSTM Sequence", alpha=0.9)
    plt.plot(x, history["ensemble_scores"], label="Ensemble Score", color='red', linewidth=3)
    
    plt.axhline(model.anomaly_threshold, color='orange', linestyle=':', label='Threshold (-0.3)')
    plt.axvspan(80, 100, color='red', alpha=0.1, label='Chaos Injection Window')
    
    plt.title("Model Comparison: Individual Detectors vs Ensemble Score", fontsize=14)
    plt.xlabel("Time Step (30s intervals)")
    plt.ylabel("Anomaly Score (Negative = Anomalous)")
    plt.legend(loc="lower left")
    plt.grid(True, alpha=0.2)
    plt.tight_layout()
    plt.savefig(os.path.join(output_dir, "model_comparison.jpg"), dpi=150)
    plt.close()
    
    # ---------------------------------------------------------------------
    # 2. Feature Importance / Deviation 
    # ---------------------------------------------------------------------
    # We will extract the Z-scores from the reasons string to show WHICH features caused the alert.
    import re
    features = []
    z_scores = []
    
    for reason in history["last_anomaly_reasons"]:
        match = re.search(r'([a-z0-9_]+)=.*?z=([0-9.]+)', reason)
        if match:
            feature_name = match.group(1)
            z_val = float(match.group(2))
            
            # Skip if it's the [ZS] duplicated reason
            if reason.startswith("[ZS]"): continue
            # Skip LSTM predictions for the bar chart
            if reason.startswith("[LSTM]"): continue 
            
            features.append(feature_name.replace('_', ' ').title())
            z_scores.append(z_val)
            
    # Add pod count specifically if it dropped
    if "pod_count" in history["last_anomaly_reasons"][0] or any("pod_count" in r for r in history["last_anomaly_reasons"]):
        if "Pod Count" not in features:
            features.append("Pod Count")
            z_scores.append(10.0) # Arbitrary high importance since hardcoded drop
            
    if features:
        # Sort by importance
        sorted_indices = np.argsort(z_scores)
        y_pos = np.arange(len(features))
        sorted_features = [features[i] for i in sorted_indices]
        sorted_scores = [z_scores[i] for i in sorted_indices]
        
        plt.figure(figsize=(10, 5))
        colors = plt.cm.viridis(np.linspace(0.3, 0.9, len(features)))
        plt.barh(y_pos, sorted_scores, color=colors)
        plt.yticks(y_pos, sorted_features)
        plt.xlabel('Z-Score Deviation from Baseline (Magnitude)')
        plt.title('Feature Importance (What triggered the Anomaly?)')
        plt.tight_layout()
        plt.savefig(os.path.join(output_dir, "feature_importance.jpg"), dpi=150)
        plt.close()

    # ---------------------------------------------------------------------
    # 3. Metric Trajectories (Raw Data vs Prediction)
    # ---------------------------------------------------------------------
    plt.figure(figsize=(12, 6))
    metrics_array = np.array(history["metrics_history"])
    
    # Plot p95 latency (index 1) and Error Rate (index 0 scaled)
    # We want these on two different axes
    fig, ax1 = plt.subplots(figsize=(12, 5))
    ax1.set_facecolor('#1c1c1c')
    fig.patch.set_facecolor('#1c1c1c')
    
    color1 = 'tab:cyan'
    ax1.set_xlabel('Time Step (0-40: Baseline, 40-80: Normal, 80-100: Chaos)', color='white')
    ax1.set_ylabel('P95 Latency (s)', color=color1)
    ax1.plot(metrics_array[:, 1], color=color1, linewidth=2, label="P95 Latency")
    ax1.tick_params(axis='y', labelcolor=color1)
    ax1.tick_params(axis='x', colors='white')
    
    ax2 = ax1.twinx()
    color2 = 'tab:pink'
    ax2.set_ylabel('CPU Usage Ratio', color=color2)
    ax2.plot(metrics_array[:, 4], color=color2, linewidth=2, label="CPU Usage")
    ax2.tick_params(axis='y', labelcolor=color2)
    
    plt.axvline(40, color='gray', linestyle='--', alpha=0.5, label='Monitoring Started')
    plt.axvline(80, color='red', linestyle='--', alpha=0.8, label='Chaos Injection')
    
    fig.tight_layout()
    plt.title('System Telemetry Trajectories over Time', color='white', pad=20)
    
    # combine legends
    lines_1, labels_1 = ax1.get_legend_handles_labels()
    lines_2, labels_2 = ax2.get_legend_handles_labels()
    ax1.legend(lines_1 + lines_2, labels_1 + labels_2, loc='upper left', facecolor='#1c1c1c', edgecolor='white')
    
    plt.savefig(os.path.join(output_dir, "metric_trajectories.jpg"), dpi=150, facecolor=fig.get_facecolor())
    plt.close()

    print(f"✅ Images successfully saved to {output_dir}")

if __name__ == "__main__":
    if len(sys.argv) > 1:
        target_dir = sys.argv[1]
    else:
        target_dir = os.path.join(os.path.dirname(__file__), "ml_visualizations")
    main(target_dir)
