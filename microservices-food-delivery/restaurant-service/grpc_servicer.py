import grpc
from concurrent import futures
import logging
from database import SessionLocal
from service import RestaurantService
import restaurant_pb2
import restaurant_pb2_grpc

logger = logging.getLogger("restaurant-service")


class RestaurantGrpcServicer(restaurant_pb2_grpc.RestaurantGrpcServicer):
    def ValidateMenuItems(self, request, context):
        logger.info(f"gRPC ValidateMenuItems: restaurant={request.restaurant_id}")
        db = SessionLocal()
        try:
            valid, total, error, items = RestaurantService.validate_menu_items(
                db, request.restaurant_id, list(request.item_ids)
            )
            return restaurant_pb2.ValidateResponse(
                valid=valid,
                total_price=total,
                error=error,
                items=[
                    restaurant_pb2.ItemDetail(id=i["id"], name=i["name"], price=i["price"])
                    for i in items
                ],
            )
        except Exception as e:
            logger.error(f"gRPC error: {e}")
            context.set_code(grpc.StatusCode.INTERNAL)
            context.set_details(str(e))
            return restaurant_pb2.ValidateResponse(valid=False, error=str(e))
        finally:
            db.close()


def serve_grpc(port=50052):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    restaurant_pb2_grpc.add_RestaurantGrpcServicer_to_server(
        RestaurantGrpcServicer(), server
    )
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    logger.info(f"gRPC server started on port {port}")
    return server
