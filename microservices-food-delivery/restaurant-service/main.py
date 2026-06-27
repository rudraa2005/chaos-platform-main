import logging
from fastapi import FastAPI
import uvicorn
from database import engine, Base
from routes import router
from seed import seed
from grpc_servicer import serve_grpc

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("restaurant-service")

app = FastAPI(title="Restaurant Service", version="1.0.0")
app.include_router(router)

grpc_server = None


@app.on_event("startup")
def startup():
    global grpc_server
    logger.info("Starting Restaurant Service...")
    Base.metadata.create_all(bind=engine)
    seed()
    grpc_server = serve_grpc()
    logger.info("Restaurant Service ready")


@app.on_event("shutdown")
def shutdown():
    if grpc_server:
        grpc_server.stop(grace=5)


@app.get("/health")
def health():
    return {"status": "healthy", "service": "restaurant-service"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8002)
