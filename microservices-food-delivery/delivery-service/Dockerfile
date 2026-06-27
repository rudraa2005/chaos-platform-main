FROM python:3.11-slim

WORKDIR /app
COPY delivery-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY proto/ /app/proto/
RUN python -m grpc_tools.protoc -I/app/proto --python_out=/app --grpc_python_out=/app /app/proto/delivery.proto

COPY delivery-service/ .

EXPOSE 8005 50055
CMD ["python", "main.py"]
