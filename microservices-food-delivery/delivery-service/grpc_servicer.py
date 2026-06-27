import grpc
from concurrent import futures
import logging
from database import SessionLocal
from service import DeliveryService
import delivery_pb2
import delivery_pb2_grpc

logger = logging.getLogger("delivery-service")


class DeliveryGrpcServicer(delivery_pb2_grpc.DeliveryGrpcServicer):
    def AssignDelivery(self, request, context):
        logger.info(f"gRPC AssignDelivery: order={request.order_id}")
        db = SessionLocal()
        try:
            delivery = DeliveryService.assign_delivery(
                db, request.order_id, request.restaurant_id,
                request.delivery_address, request.user_id,
            )
            return delivery_pb2.DeliveryResponse(
                success=True,
                delivery_id=str(delivery.id),
                estimated_minutes=delivery.estimated_minutes,
                error="",
            )
        except Exception as e:
            logger.error(f"gRPC error: {e}")
            context.set_code(grpc.StatusCode.INTERNAL)
            context.set_details(str(e))
            return delivery_pb2.DeliveryResponse(success=False, error=str(e))
        finally:
            db.close()


def serve_grpc(port=50055):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    delivery_pb2_grpc.add_DeliveryGrpcServicer_to_server(DeliveryGrpcServicer(), server)
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    logger.info(f"gRPC server started on port {port}")
    return server
