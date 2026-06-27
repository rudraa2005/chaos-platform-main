"""
Backend Service — Order & Inventory API
Exposes /health, /data, /metrics, plus chaos simulation toggles.
"""

import os
import time
import random
import logging
import threading
from datetime import datetime

from flask import Flask, jsonify, request
import psycopg2
import psutil
from psycopg2.extras import RealDictCursor
from prometheus_client import (
    Counter, Histogram, Gauge, generate_latest, CONTENT_TYPE_LATEST
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("backend")

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "microserver")
DB_USER = os.getenv("DB_USER", "appuser")
DB_PASS = os.getenv("DB_PASS", "CHANGEME_PASSWORD")

# ---------------------------------------------------------------------------
# Chaos simulation state (toggled via API)
# ---------------------------------------------------------------------------
SIMULATE_LATENCY = False      # adds 2-5s random delay
LATENCY_MS_MIN = 2000
LATENCY_MS_MAX = 5000

SIMULATE_ERRORS = False       # returns 500 on ~50 % of requests
ERROR_RATE = 0.5

# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
REQUEST_COUNT = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status"]
)
REQUEST_LATENCY = Histogram(
    "request_latency_seconds",
    "Request latency in seconds",
    ["method", "endpoint"],
    buckets=[0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10]
)
ERROR_COUNT = Counter(
    "http_errors_total",
    "Total HTTP 5xx errors",
    ["method", "endpoint"]
)
CONTAINER_CPU_CORES = Gauge("container_cpu_usage_cores", "Approximate CPU cores consumed by all processes in the container")
CONTAINER_MEMORY_MB = Gauge("container_memory_usage_mb", "Approximate memory used by all processes in the container in MiB")
UP_GAUGE = Gauge("app_up", "Application liveness indicator")
UP_GAUGE.set(1)


def _sample_container_process_metrics():
    """Continuously publish container-wide process metrics for Prometheus."""
    for proc in psutil.process_iter():
        try:
            proc.cpu_percent(interval=None)
        except Exception:
            continue

    while True:
        total_cpu_percent = 0.0
        total_memory_mb = 0.0
        for proc in psutil.process_iter(["memory_info"]):
            try:
                total_cpu_percent += proc.cpu_percent(interval=None)
                mem_info = proc.info.get("memory_info")
                if mem_info:
                    total_memory_mb += float(mem_info.rss) / (1024 * 1024)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue

        CONTAINER_CPU_CORES.set(max(0.0, total_cpu_percent / 100.0))
        CONTAINER_MEMORY_MB.set(max(0.0, total_memory_mb))
        time.sleep(1.0)


threading.Thread(target=_sample_container_process_metrics, daemon=True).start()

# ---------------------------------------------------------------------------
# Database helper
# ---------------------------------------------------------------------------
def get_db_connection():
    """Return a new psycopg2 connection (short-lived per request)."""
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT,
        dbname=DB_NAME, user=DB_USER, password=DB_PASS,
        cursor_factory=RealDictCursor,
        connect_timeout=5
    )


def db_ready() -> bool:
    """Quick connection check for /health."""
    try:
        conn = get_db_connection()
        conn.close()
        return True
    except Exception:
        return False

# ---------------------------------------------------------------------------
# Middleware — inject latency / errors, record metrics
# ---------------------------------------------------------------------------
@app.before_request
def before():
    request._start_time = time.time()

    # Artificial latency
    if SIMULATE_LATENCY and request.path not in ("/metrics", "/health", "/chaos/config"):
        delay = random.randint(LATENCY_MS_MIN, LATENCY_MS_MAX) / 1000
        logger.warning("Injecting %.2fs artificial latency", delay)
        time.sleep(delay)

    # Error simulation
    if SIMULATE_ERRORS and request.path not in ("/metrics", "/health", "/chaos/config"):
        if random.random() < ERROR_RATE:
            # Let after_request record the HTTP 500 once; only increment the
            # dedicated error counter here to avoid double-counting requests.
            ERROR_COUNT.labels(method=request.method, endpoint=request.path).inc()
            logger.warning("Simulating 500 error on %s", request.path)
            return jsonify({"error": "simulated server error"}), 500


@app.after_request
def after(response):
    latency = time.time() - getattr(request, "_start_time", time.time())
    REQUEST_LATENCY.labels(method=request.method, endpoint=request.path).observe(latency)
    REQUEST_COUNT.labels(
        method=request.method, endpoint=request.path, status=str(response.status_code)
    ).inc()
    return response

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/health")
def health():
    """Liveness + readiness probe."""
    db_ok = db_ready()
    status = "healthy" if db_ok else "degraded"
    code = 200 if db_ok else 503
    return jsonify({
        "status": status,
        "service": "backend",
        "timestamp": datetime.utcnow().isoformat(),
        "checks": {
            "database": "up" if db_ok else "down"
        },
        "chaos": {
            "simulate_latency": SIMULATE_LATENCY,
            "simulate_errors": SIMULATE_ERRORS
        }
    }), code


@app.route("/data")
def get_data():
    """Return all inventory items (the primary data endpoint)."""
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, item_name, stock, price FROM inventory ORDER BY id")
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return jsonify({"items": [dict(r) for r in rows], "count": len(rows)})
    except Exception as e:
        logger.error("Database error: %s", e)
        ERROR_COUNT.labels(method="GET", endpoint="/data").inc()
        return jsonify({"error": "database error", "detail": str(e)}), 500


@app.route("/orders", methods=["POST"])
def create_order():
    """Create a new order. Body: { "item_name": "...", "quantity": N }"""
    body = request.get_json(silent=True) or {}
    item_name = body.get("item_name")
    quantity = body.get("quantity", 1)

    if not item_name:
        return jsonify({"error": "item_name is required"}), 400

    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Check stock
        cur.execute("SELECT stock FROM inventory WHERE item_name = %s", (item_name,))
        row = cur.fetchone()
        if not row:
            cur.close(); conn.close()
            return jsonify({"error": f"item '{item_name}' not found"}), 404
        if row["stock"] < quantity:
            cur.close(); conn.close()
            return jsonify({"error": "insufficient stock", "available": row["stock"]}), 409

        # Deduct stock & create order
        cur.execute("UPDATE inventory SET stock = stock - %s WHERE item_name = %s", (quantity, item_name))
        cur.execute(
            "INSERT INTO orders (item_name, quantity, status) VALUES (%s, %s, 'confirmed') RETURNING id, created_at",
            (item_name, quantity)
        )
        order = dict(cur.fetchone())
        conn.commit()
        cur.close()
        conn.close()

        return jsonify({
            "order_id": order["id"],
            "item_name": item_name,
            "quantity": quantity,
            "status": "confirmed",
            "created_at": order["created_at"].isoformat()
        }), 201

    except Exception as e:
        logger.error("Order error: %s", e)
        return jsonify({"error": "order failed", "detail": str(e)}), 500


@app.route("/orders", methods=["GET"])
def list_orders():
    """List recent orders."""
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, item_name, quantity, status, created_at FROM orders ORDER BY id DESC LIMIT 50")
        rows = cur.fetchall()
        cur.close()
        conn.close()
        result = []
        for r in rows:
            d = dict(r)
            d["created_at"] = d["created_at"].isoformat()
            result.append(d)
        return jsonify({"orders": result, "count": len(result)})
    except Exception as e:
        logger.error("List orders error: %s", e)
        return jsonify({"error": str(e)}), 500

# ---------------------------------------------------------------------------
# Chaos configuration endpoint
# ---------------------------------------------------------------------------
@app.route("/chaos/config", methods=["GET"])
def chaos_config_get():
    """Get current chaos simulation state."""
    return jsonify({
        "simulate_latency": SIMULATE_LATENCY,
        "latency_ms_range": [LATENCY_MS_MIN, LATENCY_MS_MAX],
        "simulate_errors": SIMULATE_ERRORS,
        "error_rate": ERROR_RATE
    })


@app.route("/chaos/config", methods=["POST"])
def chaos_config_set():
    """
    Toggle chaos simulation.
    Body: { "simulate_latency": true/false, "simulate_errors": true/false }
    """
    global SIMULATE_LATENCY, SIMULATE_ERRORS, ERROR_RATE, LATENCY_MS_MIN, LATENCY_MS_MAX

    body = request.get_json(silent=True) or {}

    if "simulate_latency" in body:
        SIMULATE_LATENCY = bool(body["simulate_latency"])
    if "simulate_errors" in body:
        SIMULATE_ERRORS = bool(body["simulate_errors"])
    if "error_rate" in body:
        ERROR_RATE = max(0.0, min(1.0, float(body["error_rate"])))
        # Preserve an explicit simulate_errors toggle when both fields are sent.
        if "simulate_errors" not in body:
            SIMULATE_ERRORS = ERROR_RATE > 0
    if "latency_ms" in body:
        ms = int(body["latency_ms"])
        if ms > 0:
            LATENCY_MS_MIN = ms
            LATENCY_MS_MAX = ms
            SIMULATE_LATENCY = True
        else:
            SIMULATE_LATENCY = False
    if "latency_ms_min" in body:
        LATENCY_MS_MIN = int(body["latency_ms_min"])
    if "latency_ms_max" in body:
        LATENCY_MS_MAX = int(body["latency_ms_max"])

    logger.info("Chaos config updated: latency=%s errors=%s rate=%.2f", SIMULATE_LATENCY, SIMULATE_ERRORS, ERROR_RATE)
    return jsonify({
        "simulate_latency": SIMULATE_LATENCY,
        "simulate_errors": SIMULATE_ERRORS,
        "error_rate": ERROR_RATE,
        "latency_ms_range": [LATENCY_MS_MIN, LATENCY_MS_MAX],
        "message": "chaos configuration updated"
    })

# ---------------------------------------------------------------------------
# Prometheus metrics endpoint
# ---------------------------------------------------------------------------
@app.route("/metrics")
def metrics():
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.getenv("PORT", "5001"))
    logger.info("Backend starting on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False)
