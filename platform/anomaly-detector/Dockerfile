FROM python:3.11-slim

WORKDIR /app

COPY anomaly-detector/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY anomaly-detector/detector.py .
COPY anomaly-detector/model.py .
COPY anomaly-detector/metrics_client.py .
COPY state_model.py .
COPY ml_engine.py .
COPY failure_analyzer.py .
COPY action_generator.py .
COPY simulation_engine.py .
COPY optimizer.py .
COPY confidence_engine.py .
COPY execution_engine.py .
COPY learning_engine.py .
COPY orchestrator.py .

ENV PORT=8080
EXPOSE 8080

# Start detector: gunicorn serves Flask, monitoring thread spawns on import
CMD ["python", "detector.py"]
