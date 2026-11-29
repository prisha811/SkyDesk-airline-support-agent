from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_db, too_many_requests
from app.api.schemas import LoginRequest, RegisterRequest, TokenOut, UserOut
from app.auth import TOKEN_TTL_SECONDS, create_access_token
from app.models import User
from app.security import hash_password, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])

# Checked when the email is unknown, so "unknown email" takes as long as "wrong password".
DUMMY_HASH = hash_password("not-a-real-password")


@router.post("/register", response_model=UserOut, status_code=201)
def register(body: RegisterRequest, session: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if session.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="That email is already registered.")
    user = User(email=email, full_name=body.full_name.strip(),
                password_hash=hash_password(body.password))
    session.add(user)
    try:
        session.commit()
    except IntegrityError:  # two people registering the same email at the same moment
        session.rollback()
        raise HTTPException(status_code=409, detail="That email is already registered.")
    return user


@router.post("/login", response_model=TokenOut)
def login(body: LoginRequest, request: Request, session: Session = Depends(get_db)):
    email = body.email.strip().lower()
    if not request.app.state.login_limiter.allow(email):
        raise too_many_requests(300)

    user = session.scalar(select(User).where(User.email == email))
    password_ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if user is None or not password_ok:
        # One generic message: don't reveal whether the email exists.
        raise HTTPException(status_code=401, detail="Invalid email or password.",
                            headers={"WWW-Authenticate": "Bearer"})
    return TokenOut(access_token=create_access_token(user.id), expires_in=TOKEN_TTL_SECONDS)