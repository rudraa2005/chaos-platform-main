import grpc
from concurrent import futures
import logging
from database import SessionLocal
from service import PaymentService
import payment_pb2
import payment_pb2_grpc

logger = logging.getLogger("payment-service")


class PaymentGrpcServicer(payment_pb2_grpc.PaymentGrpcServicer):
    def ProcessPayment(self, request, context):
        logger.info(f"gRPC ProcessPayment: order={request.order_id}")
        db = SessionLocal()
        try:
            payment, success = PaymentService.process_payment(
                db, request.order_id, request.user_id,
                request.amount, request.payment_method,
            )
            return payment_pb2.PaymentResponse(
                success=success,
                payment_id=str(payment.id),
                error="" if success else "Payment declined",
            )
        except Exception as e:
            logger.error(f"gRPC error: {e}")
            context.set_code(grpc.StatusCode.INTERNAL)
            context.set_details(str(e))
            return payment_pb2.PaymentResponse(success=False, error=str(e))
        finally:
            db.close()


def serve_grpc(port=50054):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    payment_pb2_grpc.add_PaymentGrpcServicer_to_server(PaymentGrpcServicer(), server)
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    logger.info(f"gRPC server started on port {port}")
    return server
