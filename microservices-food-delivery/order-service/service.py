import os
import json
import logging
import redis
from sqlalchemy.orm import Session
from models import Order
from grpc_clients import validate_menu_items, process_payment, assign_delivery

logger = logging.getLogger("order-service")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/2")
redis_client = redis.from_url(REDIS_URL, decode_responses=True)


class OrderService:
    @staticmethod
    def create_order(db: Session, user_id: str, restaurant_id: str,
                     item_ids: list, delivery_address: str,
                     payment_method: str = "credit_card"):
        # Step 1: Validate menu items via gRPC
        logger.info(f"Validating menu items for restaurant {restaurant_id}")
        validation = validate_menu_items(restaurant_id, item_ids)
        if not validation["valid"]:
            raise ValueError(f"Menu validation failed: {validation['error']}")

        # Step 2: Create order record
        order = Order(
            user_id=user_id, restaurant_id=restaurant_id,
            items=validation["items"], total_price=validation["total_price"],
            delivery_address=delivery_address, status="confirmed",
        )
        db.add(order)
        db.flush()
        order_id = str(order.id)

        # Step 3: Process payment via gRPC
        logger.info(f"Processing payment for order {order_id}")
        payment = process_payment(order_id, user_id, validation["total_price"], payment_method)
        if not payment["success"]:
            order.status = "payment_failed"
            db.commit()
            raise ValueError(f"Payment failed: {payment['error']}")
        order.payment_id = payment["payment_id"]

        # Step 4: Assign delivery via gRPC
        logger.info(f"Assigning delivery for order {order_id}")
        delivery = assign_delivery(order_id, restaurant_id, delivery_address, user_id)
        if not delivery["success"]:
            order.status = "delivery_failed"
            db.commit()
            raise ValueError(f"Delivery assignment failed: {delivery['error']}")
        order.delivery_id = delivery["delivery_id"]
        order.status = "confirmed"

        db.commit()
        db.refresh(order)

        # Publish event to Redis
        try:
            redis_client.publish("order_events", json.dumps({
                "event": "order_created", "order_id": order_id,
                "user_id": user_id, "status": order.status,
            }))
        except Exception:
            pass

        logger.info(f"Order {order_id} created successfully")
        return order

    @staticmethod
    def get_order(db: Session, order_id: str):
        return db.query(Order).filter(Order.id == order_id).first()

    @staticmethod
    def get_user_orders(db: Session, user_id: str):
        return db.query(Order).filter(Order.user_id == user_id).all()

    @staticmethod
    def update_status(db: Session, order_id: str, status: str):
        order = db.query(Order).filter(Order.id == order_id).first()
        if not order:
            return None
        order.status = status
        db.commit()
        db.refresh(order)
        try:
            redis_client.publish("order_events", json.dumps({
                "event": "order_updated", "order_id": str(order.id), "status": status,
            }))
        except Exception:
            pass
        return order
