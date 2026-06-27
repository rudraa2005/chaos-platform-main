import requests
import json

API_KEY = "YOUR_GROK_API_KEY"

models = ["grok-2-latest", "grok-2", "grok-3", "grok-4", "grok-4.20-reasoning", "grok-beta"]
log_entries = []
log_entries.append("Testing xAI API directly with requests...")

for m in models:
    try:
        r = requests.post(
            "https://api.x.ai/v1/chat/completions",
            headers={"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"},
            json={"model": m, "messages": [{"role": "user", "content": "Say hi"}], "max_tokens": 10},
            timeout=10
        )
        if r.status_code == 200:
            resp_data = r.json()
            content = resp_data["choices"][0]["message"]["content"].strip()
            log_entries.append("[SUCCESS] Model " + m + " works! Response: " + content)
        else:
            log_entries.append(f"[FAILED] /v1/chat/completions Model {m} returned {r.status_code}: {r.text}")
    except Exception as e:
        log_entries.append(f"[ERROR] /v1/chat/completions Model {m} exception: {e}")

log_entries.append("\nTesting /v1/responses endpoint instead...")
for m in models:
    try:
        r = requests.post(
            "https://api.x.ai/v1/responses",
            headers={"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"},
            json={"model": m, "input": [{"role": "user", "content": "Say hi"}], "max_tokens": 10},
            timeout=10
        )
        if r.status_code == 200:
            resp_data = r.json()
            content = resp_data["output_text"].strip()
            log_entries.append("[SUCCESS on Responses API] Model " + m + " works! Response: " + content)
        else:
            log_entries.append(f"[FAILED on Responses API] Model {m} returned {r.status_code}: {r.text}")
    except Exception as e:
        log_entries.append(f"[ERROR] /v1/responses Model {m} exception: {e}")

with open("api_test_log.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(log_entries))
