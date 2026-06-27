FROM python:3.11-slim

WORKDIR /app
COPY user-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY user-service/ .

EXPOSE 8001
CMD ["python", "main.py"]
