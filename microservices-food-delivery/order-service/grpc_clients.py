import os
import time
import grpc
import logging

import restaurant_pb2
import restaurant_pb2_grpc
import payment_pb2
import payment_pb2_grpc
import delivery_pb2
import delivery_pb2_grpc

logger = logging.getLogger("order-service")

RESTAURANT_GRPC = os.getenv("RESTAURANT_GRPC_HOST", "localhost:50052")
PAYMENT_GRPC = os.getenv("PAYMENT_GRPC_HOST", "localhost:50054")
DELIVERY_GRPC = os.getenv("DELIVERY_GRPC_HOST", "localhost:50055")


def _retry(func, max_retries=3, delay=1):
    """Simple retry wrapper for gRPC calls."""
    for attempt in range(max_retries):
        try:
            return func()
        except grpc.RpcError as e:
            logger.warning(f"gRPC attempt {attempt + 1}/{max_retries} failed: {e}")
            if attempt == max_retries - 1:
                raise
            time.sleep(delay * (attempt + 1))


def validate_menu_items(restaurant_id: str, item_ids: list):
    def call():
        channel = grpc.insecure_channel(RESTAURANT_GRPC)
        stub = restaurant_pb2_grpc.RestaurantGrpcStub(channel)
        resp = stub.ValidateMenuItems(
            restaurant_pb2.ValidateRequest(
                restaurant_id=restaurant_id, item_ids=item_ids
            ),
            timeout=10,
        )
        channel.close()
        return {
            "valid": resp.valid,
            "total_price": resp.total_price,
            "error": resp.error,
            "items": [{"id": i.id, "name": i.name, "price": i.price} for i in resp.items],
        }
    return _retry(call)


def process_payment(order_id: str, user_id: str, amount: float,
                    payment_method: str = "credit_card"):
    def call():
        channel = grpc.insecure_channel(PAYMENT_GRPC)
        stub = payment_pb2_grpc.PaymentGrpcStub(channel)
        resp = stub.ProcessPayment(
            payment_pb2.PaymentRequest(
                order_id=order_id, user_id=user_id,
                amount=amount, payment_method=payment_method,
            ),
            timeout=10,
        )
        channel.close()
        return {"success": resp.success, "payment_id": resp.payment_id, "error": resp.error}
    return _retry(call)


def assign_delivery(order_id: str, restaurant_id: str, delivery_address: str, user_id: str):
    def call():
        channel = grpc.insecure_channel(DELIVERY_GRPC)
        stub = delivery_pb2_grpc.DeliveryGrpcStub(channel)
        resp = stub.AssignDelivery(
            delivery_pb2.DeliveryRequest(
                order_id=order_id, restaurant_id=restaurant_id,
                delivery_address=delivery_address, user_id=user_id,
            ),
            timeout=10,
        )
        channel.close()
        return {
            "success": resp.success, "delivery_id": resp.delivery_id,
            "estimated_minutes": resp.estimated_minutes, "error": resp.error,
        }
    return _retry(call)
