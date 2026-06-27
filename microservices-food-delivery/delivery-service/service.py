import logging
import random
from sqlalchemy.orm import Session
from models import Delivery

logger = logging.getLogger("delivery-service")

DRIVERS = ["Alex Johnson", "Maria Garcia", "David Kim", "Sarah Williams", "James Brown"]


class DeliveryService:
    @staticmethod
    def assign_delivery(db: Session, order_id: str, restaurant_id: str,
                        delivery_address: str, user_id: str):
        driver = random.choice(DRIVERS)
        estimated = random.randint(20, 45)

        delivery = Delivery(
            order_id=order_id, restaurant_id=restaurant_id,
            user_id=user_id, delivery_address=delivery_address,
            driver_name=driver, estimated_minutes=estimated,
            status="assigned",
        )
        db.add(delivery)
        db.commit()
        db.refresh(delivery)
        logger.info(f"Delivery {delivery.id} assigned to {driver} ({estimated} min)")
        return delivery

    @staticmethod
    def get_delivery(db: Session, delivery_id: str):
        return db.query(Delivery).filter(Delivery.id == delivery_id).first()

    @staticmethod
    def get_order_delivery(db: Session, order_id: str):
        return db.query(Delivery).filter(Delivery.order_id == order_id).first()

    @staticmethod
    def update_status(db: Session, delivery_id: str, status: str):
        delivery = db.query(Delivery).filter(Delivery.id == delivery_id).first()
        if not delivery:
            return None
        delivery.status = status
        db.commit()
        db.refresh(delivery)
        logger.info(f"Delivery {delivery_id} status -> {status}")
        return delivery
