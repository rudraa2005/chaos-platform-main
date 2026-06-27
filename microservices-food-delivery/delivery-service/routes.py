from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel
from database import get_db
from service import DeliveryService

router = APIRouter()


class UpdateStatusRequest(BaseModel):
    status: str


def _delivery_to_dict(d):
    return {
        "id": str(d.id), "order_id": d.order_id,
        "restaurant_id": d.restaurant_id, "user_id": d.user_id,
        "delivery_address": d.delivery_address, "status": d.status,
        "driver_name": d.driver_name, "estimated_minutes": d.estimated_minutes,
        "created_at": str(d.created_at),
    }


@router.get("/{delivery_id}")
def get_delivery(delivery_id: str, db: Session = Depends(get_db)):
    d = DeliveryService.get_delivery(db, delivery_id)
    if not d:
        raise HTTPException(status_code=404, detail="Delivery not found")
    return _delivery_to_dict(d)


@router.get("/order/{order_id}")
def get_order_delivery(order_id: str, db: Session = Depends(get_db)):
    d = DeliveryService.get_order_delivery(db, order_id)
    if not d:
        raise HTTPException(status_code=404, detail="Delivery not found")
    return _delivery_to_dict(d)


@router.put("/{delivery_id}/status")
def update_status(delivery_id: str, req: UpdateStatusRequest, db: Session = Depends(get_db)):
    d = DeliveryService.update_status(db, delivery_id, req.status)
    if not d:
        raise HTTPException(status_code=404, detail="Delivery not found")
    return _delivery_to_dict(d)
