import logging
from fastapi import FastAPI
import uvicorn
from database import engine, Base
from routes import router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("order-service")

app = FastAPI(title="Order Service", version="1.0.0")
app.include_router(router)


@app.on_event("startup")
def startup():
    logger.info("Starting Order Service...")
    Base.metadata.create_all(bind=engine)
    logger.info("Order Service ready")


@app.get("/health")
def health():
    return {"status": "healthy", "service": "order-service"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8003)
