import logging
from database import SessionLocal
from models import Restaurant, MenuItem

logger = logging.getLogger("restaurant-service")

SEED_DATA = [
    {
        "name": "Pizza Palace",
        "address": "100 Food Street",
        "cuisine_type": "Italian",
        "rating": 4.5,
        "menu": [
            {"name": "Margherita Pizza", "description": "Classic tomato and mozzarella", "price": 12.99, "category": "Pizza"},
            {"name": "Pepperoni Pizza", "description": "Loaded with pepperoni", "price": 14.99, "category": "Pizza"},
            {"name": "Caesar Salad", "description": "Fresh romaine with caesar dressing", "price": 8.99, "category": "Salad"},
            {"name": "Garlic Bread", "description": "Toasted with garlic butter", "price": 5.99, "category": "Sides"},
        ],
    },
    {
        "name": "Burger Barn",
        "address": "200 Grill Avenue",
        "cuisine_type": "American",
        "rating": 4.2,
        "menu": [
            {"name": "Classic Burger", "description": "Beef patty with lettuce and tomato", "price": 10.99, "category": "Burgers"},
            {"name": "Cheese Burger", "description": "With cheddar cheese", "price": 11.99, "category": "Burgers"},
            {"name": "French Fries", "description": "Crispy golden fries", "price": 4.99, "category": "Sides"},
            {"name": "Milkshake", "description": "Vanilla milkshake", "price": 5.99, "category": "Drinks"},
        ],
    },
    {
        "name": "Sushi Spot",
        "address": "300 Ocean Drive",
        "cuisine_type": "Japanese",
        "rating": 4.7,
        "menu": [
            {"name": "California Roll", "description": "Crab, avocado, cucumber", "price": 9.99, "category": "Rolls"},
            {"name": "Salmon Nigiri", "description": "Fresh salmon over rice", "price": 7.99, "category": "Nigiri"},
            {"name": "Miso Soup", "description": "Traditional miso soup", "price": 3.99, "category": "Soup"},
            {"name": "Edamame", "description": "Steamed soy beans", "price": 4.99, "category": "Appetizer"},
        ],
    },
]


def seed():
    db = SessionLocal()
    try:
        if db.query(Restaurant).count() > 0:
            logger.info("Restaurants already seeded, skipping")
            return
        for rdata in SEED_DATA:
            restaurant = Restaurant(
                name=rdata["name"], address=rdata["address"],
                cuisine_type=rdata["cuisine_type"], rating=rdata["rating"],
            )
            db.add(restaurant)
            db.flush()
            for item in rdata["menu"]:
                db.add(MenuItem(
                    restaurant_id=restaurant.id, name=item["name"],
                    description=item["description"], price=item["price"],
                    category=item["category"],
                ))
        db.commit()
        logger.info(f"Seeded {len(SEED_DATA)} restaurants with menu items")
    finally:
        db.close()
