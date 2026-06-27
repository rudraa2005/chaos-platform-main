/*
 * k6 Baseline Traffic Generator
 * ==============================
 * Sends controlled, reproducible traffic to the backend service for ~10 minutes.
 * Run this BEFORE chaos injection to establish a clean "normal" baseline.
 *
 * Usage:
 *   k6 run scripts/k6-baseline.js
 *
 * With custom backend URL:
 *   k6 run -e BACKEND_URL=http://localhost:30501 scripts/k6-baseline.js
 *
 * With custom duration:
 *   k6 run -e DURATION=15m scripts/k6-baseline.js
 *
 * Options:
 *   BACKEND_URL  - Backend service URL (default: http://backend-svc:5001)
 *   DURATION     - Test duration (default: 10m)
 *   VUS          - Virtual Users (default: 5)
 */

import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate, Trend } from 'k6/metrics';

// ── Configuration ──────────────────────────────────────────────────
const BACKEND_URL = __ENV.BACKEND_URL || 'http://backend-svc:5001';
const DURATION = __ENV.DURATION || '10m';
const VUS = parseInt(__ENV.VUS || '5');

// ── Custom metrics ─────────────────────────────────────────────────
const errorRate = new Rate('baseline_errors');
const dataLatency = new Trend('data_endpoint_latency', true);
const ordersLatency = new Trend('orders_endpoint_latency', true);

// ── k6 options ─────────────────────────────────────────────────────
export const options = {
    stages: [
        { duration: '30s', target: VUS },       // ramp up
        { duration: DURATION, target: VUS },     // sustained
        { duration: '30s', target: 0 },          // ramp down
    ],
    thresholds: {
        http_req_duration: ['p(95)<2000'],       // p95 < 2s
        baseline_errors: ['rate<0.05'],          // < 5% errors
    },
    noConnectionReuse: false,
    userAgent: 'k6-baseline-traffic/1.0',
};

// ── Realistic traffic patterns ─────────────────────────────────────

// Simulates a user browsing inventory
function browseInventory() {
    const res = http.get(`${BACKEND_URL}/data`, {
        tags: { name: 'GET /data' },
    });

    check(res, {
        'data: status 200': (r) => r.status === 200,
        'data: has items': (r) => {
            try {
                return JSON.parse(r.body).items.length > 0;
            } catch {
                return false;
            }
        },
    });

    errorRate.add(res.status >= 400);
    dataLatency.add(res.timings.duration);

    // Think time: 1-3 seconds (realistic browsing)
    sleep(Math.random() * 2 + 1);
}

// Simulates checking recent orders
function checkOrders() {
    const res = http.get(`${BACKEND_URL}/orders`, {
        tags: { name: 'GET /orders' },
    });

    check(res, {
        'orders: status 200': (r) => r.status === 200,
    });

    errorRate.add(res.status >= 400);
    ordersLatency.add(res.timings.duration);

    sleep(Math.random() * 2 + 1);
}

// Simulates placing an order
function placeOrder() {
    const items = ['Widget A', 'Widget B', 'Gadget X', 'Gadget Y', 'Tool Z'];
    const item = items[Math.floor(Math.random() * items.length)];

    const payload = JSON.stringify({
        item_name: item,
        quantity: Math.floor(Math.random() * 3) + 1,
    });

    const res = http.post(`${BACKEND_URL}/orders`, payload, {
        headers: { 'Content-Type': 'application/json' },
        tags: { name: 'POST /orders' },
    });

    // 201 = created, 404/409 = expected (item not found / out of stock)
    check(res, {
        'order: valid response': (r) => [201, 404, 409].includes(r.status),
    });

    errorRate.add(res.status >= 500);

    sleep(Math.random() * 3 + 2);
}

// Health check (lightweight, frequent)
function healthCheck() {
    const res = http.get(`${BACKEND_URL}/health`, {
        tags: { name: 'GET /health' },
    });

    check(res, {
        'health: status 200': (r) => r.status === 200,
    });

    sleep(0.5);
}

// ── Main scenario ──────────────────────────────────────────────────
export default function () {
    // Weighted traffic distribution (realistic user behavior)
    const rand = Math.random();

    if (rand < 0.50) {
        // 50% — browse inventory (most common action)
        browseInventory();
    } else if (rand < 0.75) {
        // 25% — check orders
        checkOrders();
    } else if (rand < 0.90) {
        // 15% — place order
        placeOrder();
    } else {
        // 10% — health check
        healthCheck();
    }
}

// ── Summary handler ────────────────────────────────────────────────
export function handleSummary(data) {
    const duration = data.metrics.http_req_duration;
    const reqs = data.metrics.http_reqs;

    console.log('\n╔══════════════════════════════════════════╗');
    console.log('║     BASELINE TRAFFIC SUMMARY             ║');
    console.log('╠══════════════════════════════════════════╣');
    console.log(`║  Total Requests:  ${reqs ? reqs.values.count : 'N/A'}`);
    console.log(`║  Avg Latency:     ${duration ? duration.values.avg.toFixed(1) : 'N/A'} ms`);
    console.log(`║  P95 Latency:     ${duration ? duration.values['p(95)'].toFixed(1) : 'N/A'} ms`);
    console.log(`║  Error Rate:      ${data.metrics.baseline_errors ? (data.metrics.baseline_errors.values.rate * 100).toFixed(2) : '0'}%`);
    console.log('╚══════════════════════════════════════════╝');
    console.log('\n✅ Baseline traffic complete. The anomaly detector');
    console.log('   should now have a stable normal profile.\n');

    return {};
}
