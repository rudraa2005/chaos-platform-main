import logging
from fastapi import FastAPI
import uvicorn
from database import engine, Base
from routes import router
from seed import seed

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("user-service")

app = FastAPI(title="User Service", version="1.0.0")
app.include_router(router)


@app.on_event("startup")
def startup():
    logger.info("Starting User Service...")
    Base.metadata.create_all(bind=engine)
    seed()
    logger.info("User Service ready")


@app.get("/health")
def health():
    return {"status": "healthy", "service": "user-service"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)
