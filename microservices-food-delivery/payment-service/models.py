import uuid
from datetime import datetime
from sqlalchemy import Column, String, Float, DateTime
from sqlalchemy.dialects.postgresql import UUID
from database import Base


class Payment(Base):
    __tablename__ = "payments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(String, nullable=False)
    user_id = Column(String, nullable=False)
    amount = Column(Float, nullable=False)
    payment_method = Column(String, default="credit_card")
    status = Column(String, default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)
