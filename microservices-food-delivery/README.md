# Food Delivery Microservices Platform

A production-grade microservices backend for a food delivery system built with **FastAPI**, **gRPC**, **PostgreSQL**, and **Redis**.

## Architecture

```
┌─────────────────┐
│   API Gateway   │  ← HTTP REST (port 8000)
│   (FastAPI)     │
└────────┬────────┘
         │ HTTP proxy
    ┌────┴────┬──────────┬──────────┬──────────┐
    │         │          │          │          │
┌───┴───┐ ┌──┴───┐ ┌────┴───┐ ┌───┴────┐ ┌───┴─────┐
│ User  │ │Rest- │ │ Order  │ │Payment │ │Delivery │
│Service│ │aurant│ │Service │ │Service │ │Service  │
│:8001  │ │:8002 │ │:8003   │ │:8004   │ │:8005    │
└───────┘ └──────┘ └────┬───┘ └────────┘ └─────────┘
                        │ gRPC calls
              ┌─────────┼─────────┐
              │         │         │
         Restaurant  Payment  Delivery
         :50052      :50054   :50055
```

### Inter-Service Communication
- **HTTP REST** → External API via API Gateway
- **gRPC** → Internal service-to-service:
  - Order → Restaurant: Validate menu items
  - Order → Payment: Process payment
  - Order → Delivery: Assign delivery

## Tech Stack

| Component | Technology |
|-----------|-----------|
| Backend   | Python FastAPI |
| Internal Comms | gRPC |
| External API | HTTP REST |
| Database  | PostgreSQL 15 (separate DB per service) |
| Caching/Pub-Sub | Redis 7 |
| Containerization | Docker + Docker Compose |

## Quick Start

### Prerequisites
- Docker & Docker Compose

### Run Everything

```bash
cd microservices-food-delivery
docker-compose up --build
```

This starts all 7 containers:
- PostgreSQL (with 5 databases auto-created)
- Redis
- 5 microservices + API Gateway

### Test the APIs

**List restaurants:**
```bash
curl http://localhost:8000/api/restaurants/
```

**Get restaurant menu:**
```bash
# Use a restaurant ID from the list above
curl http://localhost:8000/api/restaurants/{restaurant_id}/menu
```

**Register a user:**
```bash
curl -X POST http://localhost:8000/api/users/register \
  -H "Content-Type: application/json" \
  -d '{"email":"test@test.com","password":"pass123","name":"Test User","address":"123 Test St"}'
```

**Place an order (full flow - validates menu → processes payment → assigns delivery):**
```bash
curl -X POST http://localhost:8000/api/orders/ \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "<user_id>",
    "restaurant_id": "<restaurant_id>",
    "item_ids": ["<menu_item_id_1>", "<menu_item_id_2>"],
    "delivery_address": "123 Test St",
    "payment_method": "credit_card"
  }'
```

**Check order status:**
```bash
curl http://localhost:8000/api/orders/{order_id}
```

**Check delivery status:**
```bash
curl http://localhost:8000/api/deliveries/order/{order_id}
```

## Service Ports

| Service | HTTP | gRPC |
|---------|------|------|
| API Gateway | 8000 | - |
| User Service | 8001 | - |
| Restaurant Service | 8002 | 50052 |
| Order Service | 8003 | - |
| Payment Service | 8004 | 50054 |
| Delivery Service | 8005 | 50055 |

## Project Structure

```
microservices-food-delivery/
├── docker-compose.yml
├── proto/                    # Shared protobuf definitions
│   ├── restaurant.proto
│   ├── payment.proto
│   └── delivery.proto
├── scripts/
│   └── init-db.sh           # Creates per-service databases
├── api-gateway/              # HTTP proxy to all services
├── user-service/             # Auth, profiles, JWT
├── restaurant-service/       # Restaurants, menus, Redis cache
├── order-service/            # Order orchestration via gRPC
├── payment-service/          # Payment simulation
└── delivery-service/         # Delivery assignment & tracking
```

Each service follows the same structure:
```
service-name/
├── Dockerfile
├── requirements.txt
├── main.py          # FastAPI app + startup
├── database.py      # SQLAlchemy setup
├── models.py        # ORM models
├── routes.py        # REST endpoints
├── service.py       # Business logic
├── grpc_servicer.py # gRPC server (if applicable)
├── grpc_clients.py  # gRPC clients (order-service)
└── seed.py          # Seed data (user/restaurant)
```

## Seed Data

Pre-loaded on startup:
- **3 Users**: john@example.com, jane@example.com, bob@example.com (password: `password123`)
- **3 Restaurants**: Pizza Palace, Burger Barn, Sushi Spot (4 menu items each)
