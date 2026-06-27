import logging
from database import SessionLocal
from models import User
from passlib.context import CryptContext

logger = logging.getLogger("user-service")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

SEED_USERS = [
    {"email": "john@example.com", "password": "CHANGEME_PASSWORD",
     "name": "John Doe", "phone": "+1234567890", "address": "123 Main St"},
    {"email": "jane@example.com", "password": "CHANGEME_PASSWORD",
     "name": "Jane Smith", "phone": "+0987654321", "address": "456 Oak Ave"},
    {"email": "bob@example.com", "password": "CHANGEME_PASSWORD",
     "name": "Bob Wilson", "phone": "+1122334455", "address": "789 Pine Rd"},
]


def seed():
    db = SessionLocal()
    try:
        if db.query(User).count() > 0:
            logger.info("Users already seeded, skipping")
            return
        for data in SEED_USERS:
            user = User(
                email=data["email"],
                hashed_password=pwd_context.hash(data["password"]),
                name=data["name"],
                phone=data["phone"],
                address=data["address"],
            )
            db.add(user)
        db.commit()
        logger.info(f"Seeded {len(SEED_USERS)} users")
    finally:
        db.close()
