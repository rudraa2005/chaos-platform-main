FROM python:3.11-slim

WORKDIR /app
COPY order-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY proto/ /app/proto/
RUN python -m grpc_tools.protoc -I/app/proto --python_out=/app --grpc_python_out=/app \
    /app/proto/restaurant.proto /app/proto/payment.proto /app/proto/delivery.proto

COPY order-service/ .

EXPOSE 8003
CMD ["python", "main.py"]
