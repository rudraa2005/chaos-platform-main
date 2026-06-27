from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from database import get_db
from service import PaymentService

router = APIRouter()


def _payment_to_dict(p):
    return {
        "id": str(p.id), "order_id": p.order_id, "user_id": p.user_id,
        "amount": p.amount, "payment_method": p.payment_method,
        "status": p.status, "created_at": str(p.created_at),
    }


@router.get("/{payment_id}")
def get_payment(payment_id: str, db: Session = Depends(get_db)):
    p = PaymentService.get_payment(db, payment_id)
    if not p:
        raise HTTPException(status_code=404, detail="Payment not found")
    return _payment_to_dict(p)


@router.get("/order/{order_id}")
def get_order_payments(order_id: str, db: Session = Depends(get_db)):
    payments = PaymentService.get_order_payments(db, order_id)
    return [_payment_to_dict(p) for p in payments]
