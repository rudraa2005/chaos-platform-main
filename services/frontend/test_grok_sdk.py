import os
from openai import OpenAI

API_KEY = "YOUR_GROK_API_KEY"

client = OpenAI(
    api_key=API_KEY,
    base_url="https://api.x.ai/v1"
)

models = ["grok-2-latest", "grok-beta", "grok-2", "grok-4.20-reasoning"]

for model in models:
    try:
        print(f"Testing {model}...")
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Say hello!"}
            ],
            max_tokens=10
        )
        print("Success!", completion.choices[0].message.content)
    except Exception as e:
        print("Failed:", str(e))
