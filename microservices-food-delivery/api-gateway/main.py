import os
import logging
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
import httpx

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("api-gateway")

app = FastAPI(title="Food Delivery API Gateway", version="1.0.0")

SERVICES = {
    "users": os.getenv("USER_SERVICE_URL", "http://localhost:8001"),
    "restaurants": os.getenv("RESTAURANT_SERVICE_URL", "http://localhost:8002"),
    "orders": os.getenv("ORDER_SERVICE_URL", "http://localhost:8003"),
    "payments": os.getenv("PAYMENT_SERVICE_URL", "http://localhost:8004"),
    "deliveries": os.getenv("DELIVERY_SERVICE_URL", "http://localhost:8005"),
}


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "api-gateway"}


@app.get("/")
async def root():
    return {
        "service": "Food Delivery API Gateway",
        "endpoints": [f"/api/{s}/..." for s in SERVICES],
    }


@app.api_route(
    "/api/{service}/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
)
async def proxy(service: str, path: str, request: Request):
    if service not in SERVICES:
        raise HTTPException(status_code=404, detail=f"Service '{service}' not found")

    target_url = f"{SERVICES[service]}/{path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
    body = await request.body()

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.request(
                method=request.method,
                url=target_url,
                headers=headers,
                content=body,
                params=dict(request.query_params),
            )
            try:
                data = resp.json()
            except Exception:
                data = {"data": resp.text}
            return JSONResponse(content=data, status_code=resp.status_code)
    except httpx.ConnectError:
        logger.error(f"Cannot connect to {service} at {target_url}")
        raise HTTPException(status_code=503, detail=f"Service '{service}' unavailable")
    except httpx.TimeoutException:
        logger.error(f"Timeout connecting to {service}")
        raise HTTPException(status_code=504, detail=f"Service '{service}' timeout")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
