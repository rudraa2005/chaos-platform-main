FROM python:3.11-slim

WORKDIR /app

COPY orchestrator/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# All source files are copied from build context (platform/ directory)
COPY orchestrator/orchestrator.py .
COPY orchestrator/pipeline_api.py .
COPY orchestrator/rca_engine.py .
COPY orchestrator/learning_memory.py .
COPY orchestrator/nl_explainer.py .
COPY anomaly-detector/metrics_client.py .
COPY anomaly-detector/model.py .
COPY healer-service/decision_engine.py .
COPY healer-service/k8s_healer.py .
COPY healer-service/k8s_actions.py .
COPY state_model.py .
COPY failure_analyzer.py .
COPY action_generator.py .
COPY simulation_engine.py .
COPY optimizer.py .
COPY confidence_engine.py .
COPY learning_engine.py .

ENV PORT=8090
EXPOSE 8090

CMD ["python", "pipeline_api.py"]
