"""
Chaos Injector Service
Runs inside the K8s cluster and injects failures into the target namespace.
Exposes an HTTP API for on-demand experiments + a CronJob-compatible CLI mode.

Experiments:
  1. Pod Kill       — randomly delete a pod in the target namespace
  2. CPU Stress     — exec `stress` inside a pod to spike CPU
  3. Network Latency — toggle the backend's built-in latency simulation via its /chaos/config API
"""

import os
import shlex
import sys
import time
import random
import logging
import threading
from datetime import datetime

from flask import Flask, jsonify, request
from kubernetes import client, config
from kubernetes.stream import stream as k8s_stream
from prometheus_client import Counter, generate_latest, CONTENT_TYPE_LATEST
import requests as http_requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("chaos-injector")

TARGET_NAMESPACE = os.getenv("TARGET_NAMESPACE", "chaos-demo")
TARGET_LABELS = os.getenv("TARGET_LABELS", "app in (backend, frontend)")
BACKEND_SVC_URL = os.getenv("BACKEND_SVC_URL", "http://backend-svc.chaos-demo.svc.cluster.local:5001")

# Load K8s config — in-cluster when deployed, kubeconfig when running locally
try:
    config.load_incluster_config()
    logger.info("Loaded in-cluster K8s config")
except config.ConfigException:
    config.load_kube_config()
    logger.info("Loaded local kubeconfig")

v1 = client.CoreV1Api()
apps_v1 = client.AppsV1Api()

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
CHAOS_EVENTS = Counter(
    "chaos_experiments_total",
    "Total chaos experiments executed",
    ["experiment_type", "target", "status"]
)

# ---------------------------------------------------------------------------
# Experiment history (in-memory, last 50 events)
# ---------------------------------------------------------------------------
experiment_log = []
scheduled_resets = {}
scheduled_resets_lock = threading.Lock()

def log_event(exp_type, target, status, detail=""):
    entry = {
        "timestamp": datetime.utcnow().isoformat(),
        "experiment": exp_type,
        "target": target,
        "status": status,
        "detail": detail
    }
    experiment_log.insert(0, entry)
    if len(experiment_log) > 50:
        experiment_log.pop()
    CHAOS_EVENTS.labels(experiment_type=exp_type, target=target, status=status).inc()
    logger.info("CHAOS [%s] target=%s status=%s %s", exp_type, target, status, detail)
    return entry


def _run_scheduled_reset(reset_key, reset_fn):
    try:
        reset_fn()
    finally:
        with scheduled_resets_lock:
            scheduled_resets.pop(reset_key, None)


def _schedule_reset(reset_key, delay_seconds, reset_fn):
    if delay_seconds <= 0:
        return

    with scheduled_resets_lock:
        existing = scheduled_resets.pop(reset_key, None)
        if existing is not None:
            existing.cancel()

        timer = threading.Timer(delay_seconds, _run_scheduled_reset, args=(reset_key, reset_fn))
        timer.daemon = True
        scheduled_resets[reset_key] = timer

    timer.start()


def _cancel_scheduled_reset(reset_key):
    with scheduled_resets_lock:
        timer = scheduled_resets.pop(reset_key, None)
        if timer is not None:
            timer.cancel()

# ---------------------------------------------------------------------------
# Experiment 1: Pod Kill
# ---------------------------------------------------------------------------
def experiment_pod_kill(target_app=None):
    """
    Randomly selects a running pod in the target namespace and deletes it.
    The Deployment controller will automatically recreate it.

    Impact:
      - Temporary 503 errors if the killed pod was serving traffic
      - Request failures during pod restart (~10-30s)
      - Tests Kubernetes self-healing via Deployment replicas
    """
    try:
        # List running pods in target namespace
        if target_app:
            label_selector = f"app={target_app}"
        else:
            label_selector = TARGET_LABELS

        pods = v1.list_namespaced_pod(
            namespace=TARGET_NAMESPACE,
            label_selector=label_selector,
            field_selector="status.phase=Running"
        )

        if not pods.items:
            return log_event("pod_kill", "none", "skipped", "no running pods found")

        # Pick a random pod
        target_pod = random.choice(pods.items)
        pod_name = target_pod.metadata.name
        pod_app = target_pod.metadata.labels.get("app", "unknown")

        # Delete the pod immediately so the outage is observable by
        # Prometheus and the control loop instead of draining gracefully.
        v1.delete_namespaced_pod(
            name=pod_name,
            namespace=TARGET_NAMESPACE,
            grace_period_seconds=0
        )

        return log_event("pod_kill", f"{pod_app}/{pod_name}", "success",
                        "deleted pod immediately")

    except Exception as e:
        return log_event("pod_kill", "unknown", "error", str(e))


# ---------------------------------------------------------------------------
# Experiment 2: CPU Stress
# ---------------------------------------------------------------------------
def experiment_cpu_stress(target_app=None, duration_seconds=30, cpu_workers=2):
    """
    Exec into a running pod and run a CPU stress command.
    Falls back to a Python-based CPU burner if `stress` is not installed.

    Impact:
      - CPU usage spikes to near-limit on the target pod
      - Increased request latency as the pod becomes resource-starved
      - May trigger CPU throttling if resource limits are hit
      - Liveness probes may fail if the pod can't respond in time
    """
    try:
        if target_app:
            label_selector = f"app={target_app}"
        else:
            label_selector = "app=backend"

        pods = v1.list_namespaced_pod(
            namespace=TARGET_NAMESPACE,
            label_selector=label_selector,
            field_selector="status.phase=Running"
        )

        if not pods.items:
            return log_event("cpu_stress", "none", "skipped", "no running pods found")

        target_pod = random.choice(pods.items)
        pod_name = target_pod.metadata.name
        pod_app = target_pod.metadata.labels.get("app", "unknown")

        python_script = (
            "import multiprocessing,time\n"
            f"DURATION={int(duration_seconds)}\n"
            f"WORKERS={int(cpu_workers)}\n"
            "def burn():\n"
            "    end=time.time()+DURATION\n"
            "    x=0\n"
            "    while time.time()<end:\n"
            "        x=(x+sum(i*i for i in range(2500)))%1000003\n"
            "procs=[multiprocessing.Process(target=burn) for _ in range(WORKERS)]\n"
            "[p.start() for p in procs]\n"
            "[p.join() for p in procs]\n"
        )
        shell_cmd = f"nohup python -c {shlex.quote(python_script)} >/tmp/cpu_stress.log 2>&1 &"

        # Execute the command in the pod (non-blocking via background).
        resp = k8s_stream(
            v1.connect_get_namespaced_pod_exec,
            name=pod_name,
            namespace=TARGET_NAMESPACE,
            command=["/bin/sh", "-lc", shell_cmd],
            stderr=True, stdout=True, stdin=False, tty=False,
            _request_timeout=10
        )

        return log_event("cpu_stress", f"{pod_app}/{pod_name}", "success",
                        f"duration={duration_seconds}s workers={cpu_workers}")

    except Exception as e:
        return log_event("cpu_stress", str(target_app or "backend"), "error", str(e))


# ---------------------------------------------------------------------------
# Experiment 3: Network Latency Simulation
# ---------------------------------------------------------------------------
def experiment_network_latency(enable=True, latency_ms_min=2000, latency_ms_max=5000, duration_seconds=0):
    """
    Toggles the backend's built-in artificial latency via its /chaos/config API.
    This is simpler and more reliable than tc/netem in containers.

    Impact:
      - All requests to the backend will have 2-5s extra latency
      - Frontend will appear slow / may time out
      - p95 latency metric will spike dramatically
      - Anomaly detector should flag this as a latency anomaly
    """
    try:
        payload = {
            "simulate_latency": enable,
            "latency_ms_min": latency_ms_min,
            "latency_ms_max": latency_ms_max
        }

        resp = http_requests.post(
            f"{BACKEND_SVC_URL}/chaos/config",
            json=payload,
            timeout=5
        )

        action = "enabled" if enable else "disabled"
        if resp.ok:
            if enable and duration_seconds > 0:
                _schedule_reset(
                    "network_latency",
                    float(duration_seconds),
                    lambda: experiment_network_latency(enable=False, latency_ms_min=0, latency_ms_max=0, duration_seconds=0),
                )
            else:
                _cancel_scheduled_reset("network_latency")

            detail = f"{action} latency ({latency_ms_min}-{latency_ms_max}ms)"
            if enable and duration_seconds > 0:
                detail += f" for {float(duration_seconds):.0f}s"
            return log_event("network_latency", "backend", "success",
                           detail)
        else:
            return log_event("network_latency", "backend", "error",
                           f"HTTP {resp.status_code}: {resp.text}")

    except Exception as e:
        return log_event("network_latency", "backend", "error", str(e))


# ---------------------------------------------------------------------------
# Experiment 4: Error Injection
# ---------------------------------------------------------------------------
def experiment_error_injection(enable=True, error_rate=0.5, duration_seconds=0):
    """
    Toggles the backend's built-in error simulation via /chaos/config.

    Impact:
      - ~50% of requests to the backend will return HTTP 500
      - error_rate metric will spike
      - Frontend will show intermittent failures
    """
    try:
        payload = {
            "simulate_errors": enable,
            "error_rate": error_rate
        }

        resp = http_requests.post(
            f"{BACKEND_SVC_URL}/chaos/config",
            json=payload,
            timeout=5
        )

        action = "enabled" if enable else "disabled"
        if resp.ok:
            if enable and duration_seconds > 0:
                _schedule_reset(
                    "error_injection",
                    float(duration_seconds),
                    lambda: experiment_error_injection(enable=False, error_rate=0.0, duration_seconds=0),
                )
            else:
                _cancel_scheduled_reset("error_injection")

            detail = f"{action} errors (rate={error_rate})"
            if enable and duration_seconds > 0:
                detail += f" for {float(duration_seconds):.0f}s"
            return log_event("error_injection", "backend", "success",
                           detail)
        else:
            return log_event("error_injection", "backend", "error",
                           f"HTTP {resp.status_code}")

    except Exception as e:
        return log_event("error_injection", "backend", "error", str(e))


# ---------------------------------------------------------------------------
# Random chaos — pick one experiment and run it
# ---------------------------------------------------------------------------
def run_random_chaos():
    """Pick a random experiment and execute it."""
    experiments = [
        lambda: experiment_pod_kill(),
        lambda: experiment_cpu_stress(duration_seconds=30),
        lambda: experiment_network_latency(enable=True),
        lambda: experiment_error_injection(enable=True),
    ]
    chosen = random.choice(experiments)
    return chosen()


# ===========================================================================
# HTTP API Routes
# ===========================================================================

@app.route("/health")
def health():
    return jsonify({"status": "healthy", "service": "chaos-injector",
                    "timestamp": datetime.utcnow().isoformat()})


@app.route("/experiments", methods=["GET"])
def list_experiments():
    """List available experiments and recent history."""
    return jsonify({
        "available_experiments": [
            {"name": "pod_kill", "description": "Delete a random pod", "endpoint": "POST /inject/pod-kill"},
            {"name": "cpu_stress", "description": "CPU stress on a pod", "endpoint": "POST /inject/cpu-stress"},
            {"name": "network_latency", "description": "Add latency to backend", "endpoint": "POST /inject/network-latency"},
            {"name": "error_injection", "description": "Inject 500 errors", "endpoint": "POST /inject/error-injection"},
            {"name": "random", "description": "Run a random experiment", "endpoint": "POST /inject/random"},
        ],
        "recent_events": experiment_log[:10]
    })


@app.route("/inject/pod-kill", methods=["POST"])
def api_pod_kill():
    """Kill a random pod. Optional body: { "target_app": "backend" }"""
    body = request.get_json(silent=True) or {}
    result = experiment_pod_kill(target_app=body.get("target_app"))
    return jsonify(result), 200 if result["status"] == "success" else 500


@app.route("/inject/cpu-stress", methods=["POST"])
def api_cpu_stress():
    """CPU stress. Optional body: { "target_app": "backend", "duration_seconds": 30, "cpu_workers": 2 }"""
    body = request.get_json(silent=True) or {}
    result = experiment_cpu_stress(
        target_app=body.get("target_app"),
        duration_seconds=body.get("duration_seconds", 30),
        cpu_workers=body.get("cpu_workers", 2)
    )
    return jsonify(result), 200 if result["status"] == "success" else 500


@app.route("/inject/network-latency", methods=["POST"])
def api_network_latency():
    """Toggle latency. Optional body: { "enable": true, "latency_ms_min": 2000, "latency_ms_max": 5000, "duration_seconds": 15 }"""
    body = request.get_json(silent=True) or {}
    result = experiment_network_latency(
        enable=body.get("enable", True),
        latency_ms_min=body.get("latency_ms_min", 2000),
        latency_ms_max=body.get("latency_ms_max", 5000),
        duration_seconds=body.get("duration_seconds", 0),
    )
    return jsonify(result), 200 if result["status"] == "success" else 500


@app.route("/inject/error-injection", methods=["POST"])
def api_error_injection():
    """Toggle errors. Optional body: { "enable": true, "error_rate": 0.5, "duration_seconds": 15 }"""
    body = request.get_json(silent=True) or {}
    result = experiment_error_injection(
        enable=body.get("enable", True),
        error_rate=body.get("error_rate", 0.5),
        duration_seconds=body.get("duration_seconds", 0),
    )
    return jsonify(result), 200 if result["status"] == "success" else 500


@app.route("/inject/random", methods=["POST"])
def api_random():
    """Run a random chaos experiment."""
    result = run_random_chaos()
    return jsonify(result), 200 if result["status"] == "success" else 500


@app.route("/inject/stop-all", methods=["POST"])
def api_stop_all():
    """Disable all ongoing chaos (latency + errors)."""
    r1 = experiment_network_latency(enable=False)
    r2 = experiment_error_injection(enable=False)
    return jsonify({"stopped": [r1, r2]})


@app.route("/history", methods=["GET"])
def api_history():
    """Full experiment history."""
    return jsonify({"events": experiment_log, "count": len(experiment_log)})


@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


# ---------------------------------------------------------------------------
# CLI mode — run a single experiment then exit (for CronJob use)
# ---------------------------------------------------------------------------
def cli_mode():
    if len(sys.argv) < 2:
        print("Usage: python injector.py [serve|pod-kill|cpu-stress|latency-on|latency-off|errors-on|errors-off|random]")
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "serve":
        port = int(os.getenv("PORT", "8081"))
        logger.info("Chaos injector starting on port %d", port)
        app.run(host="0.0.0.0", port=port, debug=False)
    elif cmd == "pod-kill":
        target = sys.argv[2] if len(sys.argv) > 2 else None
        experiment_pod_kill(target_app=target)
    elif cmd == "cpu-stress":
        experiment_cpu_stress()
    elif cmd == "latency-on":
        experiment_network_latency(enable=True)
    elif cmd == "latency-off":
        experiment_network_latency(enable=False)
    elif cmd == "errors-on":
        experiment_error_injection(enable=True)
    elif cmd == "errors-off":
        experiment_error_injection(enable=False)
    elif cmd == "random":
        run_random_chaos()
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    if len(sys.argv) > 1:
        cli_mode()
    else:
        port = int(os.getenv("PORT", "8081"))
        logger.info("Chaos injector starting on port %d", port)
        app.run(host="0.0.0.0", port=port, debug=False)
