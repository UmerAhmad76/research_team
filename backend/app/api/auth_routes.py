"""POST /auth/register and POST /auth/login."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.logging import get_logger
from app.core.security import (
    BCRYPT_MAX_BYTES,
    create_access_token,
    hash_password,
    verify_password,
)
from app.db.pool import get_pool
from app.db.repositories import UserRepository

logger = get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: EmailStr
    password: str = Field(min_length=8, max_length=BCRYPT_MAX_BYTES)

    @field_validator("password")
    @classmethod
    def _fits_bcrypt(cls, value: str) -> str:
        # max_length counts characters; bcrypt's limit is in bytes.
        if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
            raise ValueError(f"Password must be at most {BCRYPT_MAX_BYTES} bytes")
        if "\x00" in value:
            raise ValueError("Password must not contain NUL characters")
        return value


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


def get_user_repository() -> UserRepository:
    return UserRepository(get_pool())


UserRepo = Annotated[UserRepository, Depends(get_user_repository)]

_dummy_hash: str | None = None


async def _get_dummy_hash() -> str:
    """Unknown emails still cost one bcrypt check, so timing hides which accounts exist."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = await hash_password(uuid.uuid4().hex)
    return _dummy_hash


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, users: UserRepo) -> UserResponse:
    password_hash = await hash_password(body.password)
    user = await users.create(body.email.lower(), password_hash)
    if user is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email is already registered")
    logger.info("user_registered", extra={"user_id": user["id"]})
    return UserResponse(**user)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, users: UserRepo) -> TokenResponse:
    # The dummy hash is prepared on every path so the first requests time alike.
    dummy_hash = await _get_dummy_hash()
    user = await users.get_by_email(body.email.lower())
    password_ok = await verify_password(
        body.password, user["password_hash"] if user else dummy_hash
    )
    if user is None or not password_ok:
        logger.warning("login_failed")
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token, expires_in = create_access_token(user["id"])
    return TokenResponse(access_token=token, expires_in=expires_in)
