FROM python:3.11-slim

WORKDIR /app

# Install stress tool for CPU experiments (optional fallback)
RUN apt-get update && apt-get install -y --no-install-recommends stress && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=8081
EXPOSE 8081

# Default: run as HTTP server. Override CMD for CLI/CronJob mode.
CMD ["gunicorn", "--bind", "0.0.0.0:8081", "--workers", "1", "--timeout", "60", "injector:app"]
