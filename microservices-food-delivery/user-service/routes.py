from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional
from database import get_db
from service import UserService

router = APIRouter()


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: str
    phone: Optional[str] = None
    address: Optional[str] = None


class LoginRequest(BaseModel):
    email: str
    password: str


class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    phone: Optional[str] = None
    address: Optional[str] = None


@router.post("/register")
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    try:
        user = UserService.create_user(
            db, req.email, req.password, req.name, req.phone, req.address
        )
        token = UserService.create_token(user.id, user.email)
        return {"user_id": str(user.id), "token": token}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = UserService.authenticate(db, req.email, req.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = UserService.create_token(user.id, user.email)
    return {"user_id": str(user.id), "token": token}


@router.get("/profile/{user_id}")
def get_profile(user_id: str, db: Session = Depends(get_db)):
    user = UserService.get_user(db, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return UserResponse(
        id=str(user.id), email=user.email, name=user.name,
        phone=user.phone, address=user.address,
    )


@router.get("/")
def list_users(db: Session = Depends(get_db)):
    users = UserService.get_all_users(db)
    return [
        UserResponse(
            id=str(u.id), email=u.email, name=u.name,
            phone=u.phone, address=u.address,
        )
        for u in users
    ]
