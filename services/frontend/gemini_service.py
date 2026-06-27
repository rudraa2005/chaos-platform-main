"""
Gemini AI Service — Human-Readable Summaries via Google's Gemini API
===================================================================
Translates raw ARC++ pipeline data into plain English so anyone
can understand what the system is doing at a glance.
"""

import os
import time
import json
import logging
from typing import Dict, Any, Optional

logger = logging.getLogger("frontend.gemini")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_API_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"

# Simple in-memory cache  {cache_key: (timestamp, response)}
_cache: Dict[str, tuple] = {}
CACHE_TTL = 12  # seconds

last_gemini_error = None

def _call_gemini(system_prompt: str, user_prompt: str, max_tokens: int = 512) -> Optional[str]:
    """Low-level call to Google Gemini REST API."""
    global last_gemini_error
    if not GEMINI_API_KEY:
        last_gemini_error = "GEMINI_API_KEY not set"
        logger.warning("GEMINI_API_KEY not set — skipping LLM call")
        return None

    import requests as _requests  # lazy import to keep module light

    headers = {
        "Content-Type": "application/json",
    }
    
    payload = {
        "systemInstruction": {
            "parts": [{"text": system_prompt}]
        },
        "contents": [{
            "parts": [{"text": user_prompt}]
        }],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": max_tokens,
            "thinkingConfig": {
                "thinkingBudget": 0
            }
        }
    }

    try:
        resp = _requests.post(GEMINI_API_URL, headers=headers, json=payload, timeout=15)
        if not resp.ok:
            err_data = resp.json()
            err_msg = err_data.get("error", {}).get("message", f"HTTP {resp.status_code}")
            last_gemini_error = f"API Error: {err_msg}"
            return None
            
        data = resp.json()
        content = data["candidates"][0]["content"]["parts"][0]["text"]
        last_gemini_error = None
        return content.strip()
    except Exception as exc:
        last_gemini_error = str(exc)
        logger.error("Gemini API call failed: %s", exc)
        return None


# ── System Prompt ────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are the AI narrator for ARC++, an autonomous self-healing Kubernetes platform.
Your job is to explain what the system is doing in plain, simple English so that anyone — even non-technical people — can understand.

Rules:
- Be concise: 2-4 sentences max for quick summaries, 4-8 sentences for detailed explanations.
- Use simple language. Avoid jargon unless you explain it in parentheses.
- Be specific about numbers and actions — don't be vague.
- Use a confident, professional but friendly tone.
- When things go wrong, explain what happened, what the system decided to do, and why.
- When the system learns, explain what it learned and how it will behave differently next time.
- Do not use emoji or decorative symbols.
- Never use markdown formatting — just plain text.
"""


# ── Public API ───────────────────────────────────────────────────────

def summarize_system_status(metrics: Dict[str, Any], status: Optional[Dict] = None) -> Dict[str, Any]:
    """Generate a plain-English summary of the current system state."""
    error_rate = float(metrics.get("error_rate", 0)) * 100
    latency = float(metrics.get("p95_latency_ms", 0))
    cpu = float(metrics.get("cpu_pct", 0))
    memory = float(metrics.get("memory_pct", 0))
    pods = int(float(metrics.get("pod_count", 0)))
    backend_status = metrics.get("backend_status", "unknown")

    model_phase = "unknown"
    ml_ready = False
    if status:
        model_info = status.get("model", {})
        model_phase = model_info.get("phase", "unknown")
        ml_ready = status.get("ml_ready", False)

    user_prompt = f"""Here is the current state of our Kubernetes microservice platform:

- Backend status: {backend_status}
- Error rate: {error_rate:.2f}%
- P95 latency: {latency:.0f}ms
- CPU usage: {cpu:.0f}%
- Memory usage: {memory:.0f}%
- Active pods: {pods}
- ML detection engine: {'ready and monitoring' if ml_ready else 'warming up (phase: ' + model_phase + ')'}

Give me a quick 2-3 sentence summary of how the system is doing right now. If everything looks healthy, say so. If something looks concerning, flag it."""

    summary = _cached_call("status", SYSTEM_PROMPT, user_prompt, max_tokens=200)

    if not summary:
        global last_gemini_error
        if last_gemini_error:
            summary = f"Gemini API connection error: {last_gemini_error}"
        elif error_rate < 1 and latency < 500 and cpu < 70:
            summary = f"All systems healthy. Backend is running with {pods} pod(s), error rate is {error_rate:.2f}%, and P95 latency is {latency:.0f}ms. The ML detection engine is {'actively monitoring for anomalies' if ml_ready else 'still warming up'}."
        elif error_rate > 5 or latency > 2000:
            summary = f"System is under stress. Error rate has spiked to {error_rate:.1f}% and latency is at {latency:.0f}ms. The autonomous healing system is evaluating recovery options."
        else:
            summary = f"System is showing some degradation. Error rate: {error_rate:.2f}%, latency: {latency:.0f}ms, CPU: {cpu:.0f}%. Monitoring closely."

    return {
        "summary": summary,
        "generated_at": time.time(),
        "source": "gemini" if _cache.get("status") else "template",
    }


def explain_incident(prediction: Dict[str, Any], metrics: Optional[Dict] = None, chaos_kind: Optional[str] = None) -> Dict[str, Any]:
    """Generate a narrative explanation of what happened during an incident."""
    is_anomaly = prediction.get("anomaly", False)
    failure_type = prediction.get("failure_type", "none")
    root_cause = prediction.get("root_cause", "unknown")
    best_action = prediction.get("best_action", "observe")
    confidence = float(prediction.get("confidence", 0))
    severity = prediction.get("severity", "normal")

    trace = prediction.get("trace", {})
    ml_trace = trace.get("ml", {})
    ml_score = float(ml_trace.get("score", 0))
    model_used = ml_trace.get("model_used", "ensemble")
    sub_scores = ml_trace.get("sub_scores", {})

    simulation = trace.get("simulation", [])
    sim_count = len(simulation) if isinstance(simulation, list) else 0

    execution = prediction.get("execution", {})
    exec_status = execution.get("status", "unknown")

    timing = prediction.get("timing", {})
    detect_time = timing.get("time_to_detect_ms", 0)
    recover_time = timing.get("time_to_recover_ms", 0)

    metrics_ctx = ""
    if metrics:
        metrics_ctx = f"""
Current metrics:
- Error rate: {float(metrics.get('error_rate', 0)) * 100:.2f}%
- P95 latency: {float(metrics.get('p95_latency_ms', 0)):.0f}ms
- CPU: {float(metrics.get('cpu_pct', 0)):.0f}%
- Memory: {float(metrics.get('memory_pct', 0)):.0f}%
"""

    user_prompt = f"""A chaos experiment just ran on our Kubernetes platform. Here's what happened:

Chaos type injected: {chaos_kind or 'unknown'}
Anomaly detected: {is_anomaly}
ML detection score: {ml_score:.3f} (using {model_used})
Sub-model scores: Isolation Forest={sub_scores.get('isolation_forest', 'n/a')}, LSTM={sub_scores.get('lstm', 'n/a')}, Z-Score={sub_scores.get('zscore', 'n/a')}
Severity: {severity}
Failure classification: {failure_type.replace('_', ' ')}
Root cause service: {root_cause}
Number of recovery options evaluated: {sim_count}
Best action chosen: {best_action.replace('_', ' ')}
Confidence in decision: {confidence:.0%}
Execution result: {exec_status}
Time to detect: {detect_time:.0f}ms
Time to recover: {recover_time:.0f}ms
{metrics_ctx}

Explain what just happened in 4-6 sentences. Cover: what went wrong, how the AI detected it, what it decided to do, and the result. Make it understandable to a non-technical person watching a demo."""

    narrative = _cached_call(
        f"incident-{chaos_kind or 'unknown'}-{ml_score:.2f}",
        SYSTEM_PROMPT,
        user_prompt,
        max_tokens=400,
    )

    if not narrative:
        global last_gemini_error
        action_name = best_action.replace("_", " ").title()
        if last_gemini_error:
            narrative = f"Gemini API connection error: {last_gemini_error}"
        elif is_anomaly:
            narrative = (
                f"The system detected a {failure_type.replace('_', ' ')} originating from the {root_cause} service. "
                f"The AI ensemble scored this as a {severity}-level anomaly (score: {ml_score:.3f}). "
                f"After evaluating {sim_count} possible recovery strategies, it chose to {action_name} "
                f"with {confidence:.0%} confidence. "
                f"The action was {exec_status}."
            )
        else:
            narrative = (
                f"The chaos experiment ({chaos_kind or 'unknown'}) was injected but the system handled it gracefully. "
                f"The ML models did not flag it as anomalous (score: {ml_score:.3f}). No healing action was needed."
            )

    return {
        "narrative": narrative,
        "is_anomaly": is_anomaly,
        "chaos_kind": chaos_kind,
        "generated_at": time.time(),
        "source": "gemini" if narrative and "gemini" in str(_cache) else "template",
    }


def explain_learning(
    learning_data: Optional[Dict] = None,
    incidents_data: Optional[Dict] = None,
    status: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Explain what the feedback loop has learned from recent incidents."""
    adaptation = {}
    if learning_data:
        adaptation = learning_data.get("adaptation", learning_data.get("last_adaptation", {}))

    recent_actions = []
    total_incidents = 0
    if incidents_data:
        recent_actions = incidents_data.get("recent_actions", [])[:5]
        stats = incidents_data.get("stats", {})
        total_incidents = stats.get("total_incidents", 0)

    action_history = ""
    for a in recent_actions:
        action_history += f"  - {a.get('action_taken', 'unknown')}: {'succeeded' if a.get('success') else 'failed'} ({a.get('failure_type', 'unknown')})\n"

    weight_delta = adaptation.get("weight_delta", {})
    optimizer_weights = adaptation.get("optimizer_weights", {})
    reward = adaptation.get("reward_signal", 0)
    penalty = adaptation.get("penalty_signal", 0)
    success_rate = adaptation.get("success_rate", 0)
    sim_refinement = adaptation.get("sim_refinement", 0)

    user_prompt = f"""The ARC++ self-healing system has a feedback loop that learns from every incident. Here's the latest learning state:

Total incidents in memory: {total_incidents}
Recent action history:
{action_history or '  (no actions recorded yet)'}

Latest adaptation signals:
- Reward signal: {reward:.3f} (positive = good outcome)
- Penalty signal: {penalty:.3f} (positive = bad outcome)
- Action success rate: {success_rate:.0%}
- Simulation model refinement: {sim_refinement:.3f}
- Optimizer weight changes: {json.dumps(weight_delta)}
- Current optimizer weights: {json.dumps(optimizer_weights)}

Explain in 3-5 sentences what the system has learned so far and how it's adapting its behavior. Focus on whether the system is getting smarter and what specifically changed. Make it understandable to anyone."""

    insight = _cached_call("learning", SYSTEM_PROMPT, user_prompt, max_tokens=350)

    if not insight:
        global last_gemini_error
        if last_gemini_error:
            insight = f"Gemini API connection error: {last_gemini_error}"
        elif total_incidents == 0:
            insight = "The learning engine hasn't encountered any incidents yet. Once the system handles its first anomaly, it will start building knowledge about which recovery strategies work best for different types of failures."
        elif success_rate > 0.8:
            insight = f"The system has handled {total_incidents} incident(s) with a {success_rate:.0%} success rate. It's building strong confidence in its recovery strategies and fine-tuning its prediction models based on real outcomes."
        else:
            insight = f"After {total_incidents} incident(s), the system is still calibrating. Current success rate is {success_rate:.0%}. The optimizer weights are shifting to prioritize strategies that have worked better in practice."

    return {
        "insight": insight,
        "total_incidents": total_incidents,
        "generated_at": time.time(),
        "source": "gemini" if insight and "learning" in _cache else "template",
    }


def _cached_call(cache_key: str, system_prompt: str, user_prompt: str, max_tokens: int = 512) -> Optional[str]:
    """Gemini call with simple TTL cache."""
    now = time.time()
    if cache_key in _cache:
        ts, cached_resp = _cache[cache_key]
        if now - ts < CACHE_TTL:
            return cached_resp

    result = _call_gemini(system_prompt, user_prompt, max_tokens)
    if result:
        _cache[cache_key] = (now, result)
    return result
