import logging
import random
from sqlalchemy.orm import Session
from models import Payment

logger = logging.getLogger("payment-service")


class PaymentService:
    @staticmethod
    def process_payment(db: Session, order_id: str, user_id: str,
                        amount: float, payment_method: str = "credit_card"):
        """Simulate payment processing with 90% success rate."""
        payment = Payment(
            order_id=order_id, user_id=user_id,
            amount=amount, payment_method=payment_method,
        )
        db.add(payment)
        db.flush()

        # Simulate processing (90% success)
        success = random.random() < 0.9
        payment.status = "completed" if success else "failed"
        db.commit()
        db.refresh(payment)

        logger.info(f"Payment {payment.id}: {payment.status} for order {order_id}")
        return payment, success

    @staticmethod
    def get_payment(db: Session, payment_id: str):
        return db.query(Payment).filter(Payment.id == payment_id).first()

    @staticmethod
    def get_order_payments(db: Session, order_id: str):
        return db.query(Payment).filter(Payment.order_id == order_id).all()
