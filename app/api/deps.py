from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.auth import decode_access_token
from app.models import User

bearer = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Please log in again.",
                         headers={"WWW-Authenticate": "Bearer"})


def too_many_requests(retry_after_seconds: int) -> HTTPException:
    return HTTPException(status_code=429, detail="Too many requests. Please wait a moment.",
                         headers={"Retry-After": str(retry_after_seconds)})


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(get_db),
) -> User:
    """The ONLY place a user identity comes from: a verified token. Never a request field."""
    if credentials is None:
        raise unauthorized()
    user_id = decode_access_token(credentials.credentials)
    user = session.get(User, user_id) if user_id is not None else None
    if user is None:
        raise unauthorized()
    return user