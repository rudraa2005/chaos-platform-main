from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from database import get_db
from service import RestaurantService

router = APIRouter()


@router.get("/")
def list_restaurants(db: Session = Depends(get_db)):
    return RestaurantService.get_all_restaurants(db)


@router.get("/{restaurant_id}")
def get_restaurant(restaurant_id: str, db: Session = Depends(get_db)):
    r = RestaurantService.get_restaurant(db, restaurant_id)
    if not r:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return {"id": str(r.id), "name": r.name, "address": r.address,
            "cuisine_type": r.cuisine_type, "rating": r.rating}


@router.get("/{restaurant_id}/menu")
def get_menu(restaurant_id: str, db: Session = Depends(get_db)):
    return RestaurantService.get_menu(db, restaurant_id)
