import os
import json
import logging
import redis
from sqlalchemy.orm import Session
from models import Restaurant, MenuItem

logger = logging.getLogger("restaurant-service")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/1")
redis_client = redis.from_url(REDIS_URL, decode_responses=True)
CACHE_TTL = 300


class RestaurantService:
    @staticmethod
    def get_all_restaurants(db: Session):
        try:
            cached = redis_client.get("restaurants:all")
            if cached:
                logger.info("Cache hit: restaurants:all")
                return json.loads(cached)
        except Exception:
            pass

        restaurants = db.query(Restaurant).filter(Restaurant.is_active == True).all()
        result = [
            {"id": str(r.id), "name": r.name, "address": r.address,
             "cuisine_type": r.cuisine_type, "rating": r.rating}
            for r in restaurants
        ]
        try:
            redis_client.setex("restaurants:all", CACHE_TTL, json.dumps(result))
        except Exception:
            pass
        return result

    @staticmethod
    def get_restaurant(db: Session, restaurant_id: str):
        return db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()

    @staticmethod
    def get_menu(db: Session, restaurant_id: str):
        cache_key = f"menu:{restaurant_id}"
        try:
            cached = redis_client.get(cache_key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass

        items = db.query(MenuItem).filter(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.is_available == True,
        ).all()
        result = [
            {"id": str(i.id), "name": i.name, "description": i.description,
             "price": i.price, "category": i.category}
            for i in items
        ]
        try:
            redis_client.setex(cache_key, CACHE_TTL, json.dumps(result))
        except Exception:
            pass
        return result

    @staticmethod
    def validate_menu_items(db: Session, restaurant_id: str, item_ids: list):
        restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
        if not restaurant:
            return False, 0, "Restaurant not found", []

        items = db.query(MenuItem).filter(
            MenuItem.id.in_(item_ids),
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.is_available == True,
        ).all()

        if len(items) != len(item_ids):
            found_ids = {str(i.id) for i in items}
            missing = [iid for iid in item_ids if iid not in found_ids]
            return False, 0, f"Items not found: {missing}", []

        total = sum(i.price for i in items)
        details = [{"id": str(i.id), "name": i.name, "price": i.price} for i in items]
        return True, total, "", details
