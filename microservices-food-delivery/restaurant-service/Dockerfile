FROM python:3.11-slim

WORKDIR /app
COPY restaurant-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY proto/ /app/proto/
RUN python -m grpc_tools.protoc -I/app/proto --python_out=/app --grpc_python_out=/app /app/proto/restaurant.proto

COPY restaurant-service/ .

EXPOSE 8002 50052
CMD ["python", "main.py"]
