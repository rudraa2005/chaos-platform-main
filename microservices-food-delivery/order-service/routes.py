from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import List, Optional
from database import get_db
from service import OrderService

router = APIRouter()


class CreateOrderRequest(BaseModel):
    user_id: str
    restaurant_id: str
    item_ids: List[str]
    delivery_address: str
    payment_method: Optional[str] = "credit_card"


class UpdateStatusRequest(BaseModel):
    status: str


def _order_to_dict(order):
    return {
        "id": str(order.id), "user_id": order.user_id,
        "restaurant_id": order.restaurant_id, "items": order.items,
        "total_price": order.total_price, "status": order.status,
        "delivery_address": order.delivery_address,
        "payment_id": order.payment_id, "delivery_id": order.delivery_id,
        "created_at": str(order.created_at),
    }


@router.post("/")
def create_order(req: CreateOrderRequest, db: Session = Depends(get_db)):
    try:
        order = OrderService.create_order(
            db, req.user_id, req.restaurant_id, req.item_ids,
            req.delivery_address, req.payment_method,
        )
        return _order_to_dict(order)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{order_id}")
def get_order(order_id: str, db: Session = Depends(get_db)):
    order = OrderService.get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return _order_to_dict(order)


@router.get("/user/{user_id}")
def get_user_orders(user_id: str, db: Session = Depends(get_db)):
    orders = OrderService.get_user_orders(db, user_id)
    return [_order_to_dict(o) for o in orders]


@router.put("/{order_id}/status")
def update_status(order_id: str, req: UpdateStatusRequest, db: Session = Depends(get_db)):
    order = OrderService.update_status(db, order_id, req.status)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return _order_to_dict(order)
