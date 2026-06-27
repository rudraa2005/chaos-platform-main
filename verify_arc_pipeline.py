import requests
import json
import time

BASE_URL = "http://localhost:8081" # Default for anomaly-detector

scenarios = ["high_latency", "cpu_spike", "pod_failure", "normal"]

def test_scenario(scenario):
    print(f"\n--- Testing Scenario: {scenario.upper()} ---")
    try:
        resp = requests.post(f"{BASE_URL}/simulate", json={"scenario": scenario}, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            pipeline = data.get("pipeline_result", {})
            print(f"Status: {pipeline.get('status', 'anomaly' if pipeline.get('anomaly') else 'normal')}")
            print(f"Anomaly: {pipeline.get('anomaly')}")
            if pipeline.get("anomaly"):
                print(f"Failure Type: {pipeline.get('failure_type')}")
                print(f"Best Action: {pipeline.get('best_action')}")
                print(f"Confidence: {pipeline.get('confidence')}")
                print(f"Mode: {pipeline.get('mode')}")
                print("Reasoning:")
                for r in pipeline.get("reasoning", []):
                    print(f"  - {r}")
            else:
                print("System is healthy.")
        else:
            print(f"Error {resp.status_code}: {resp.text}")
    except Exception as e:
        print(f"Failed to connect: {e}")

if __name__ == "__main__":
    print("ARC++ End-to-End Pipeline Verification")
    print("======================================")
    for s in scenarios:
        test_scenario(s)
        time.sleep(1)
