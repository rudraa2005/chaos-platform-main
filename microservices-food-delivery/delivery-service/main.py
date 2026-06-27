import logging
from fastapi import FastAPI
import uvicorn
from database import engine, Base
from routes import router
from grpc_servicer import serve_grpc

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("delivery-service")

app = FastAPI(title="Delivery Service", version="1.0.0")
app.include_router(router)

grpc_server = None


@app.on_event("startup")
def startup():
    global grpc_server
    logger.info("Starting Delivery Service...")
    Base.metadata.create_all(bind=engine)
    grpc_server = serve_grpc()
    logger.info("Delivery Service ready")


@app.on_event("shutdown")
def shutdown():
    if grpc_server:
        grpc_server.stop(grace=5)


@app.get("/health")
def health():
    return {"status": "healthy", "service": "delivery-service"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8005)
