"""Auth endpoints — login, me, change password, user management (admin)."""
import re
import sqlite3
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.auth import PERMISSIONS, authenticate_user, create_access_token, require_user, require_admin
from app.db import count_admins, create_user, delete_user, get_user, list_users, update_password, update_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/login")
def login(req: LoginRequest):
    user = authenticate_user(req.username, req.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password.",
        )
    token = create_access_token(user["username"], user["role"])
    perms = PERMISSIONS if user["role"] == "admin" else user["permissions"]
    return {"access_token": token, "token_type": "bearer", "role": user["role"],
            "username": user["username"], "permissions": perms}


@router.get("/me")
def me(current_user: dict = Depends(require_user)):
    return current_user


@router.post("/change-password")
def change_password(req: ChangePasswordRequest, current_user: dict = Depends(require_user)):
    user = authenticate_user(current_user["username"], req.current_password)
    if not user:
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    if len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters.")
    update_password(current_user["username"], req.new_password)
    # the new password ends every other session; this one continues with a fresh token
    return {"ok": True, "access_token": create_access_token(user["username"], user["role"])}


# ── User management (admin only) ──────────────────────────────────────────────

class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    permissions: List[str] = []


class UserUpdate(BaseModel):
    role: Optional[str] = None
    permissions: Optional[List[str]] = None
    password: Optional[str] = None


def _check_fields(role: Optional[str], permissions: Optional[List[str]], password: Optional[str]):
    if role is not None and role not in ("admin", "user"):
        raise HTTPException(status_code=400, detail="Role must be 'admin' or 'user'.")
    bad = set(permissions or []) - set(PERMISSIONS)
    if bad:
        raise HTTPException(status_code=400, detail=f"Unknown permission(s): {', '.join(sorted(bad))}.")
    if password is not None and len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")


def _user_or_404(username: str) -> dict:
    user = get_user(username)
    if not user:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found.")
    return user


@router.get("/permissions")
def get_permissions(_admin: dict = Depends(require_admin)):
    return PERMISSIONS


@router.get("/users")
def get_users(_admin: dict = Depends(require_admin)):
    return list_users()


@router.post("/users", status_code=201)
def add_user(req: UserCreate, _admin: dict = Depends(require_admin)):
    username = req.username.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{2,32}", username):
        raise HTTPException(status_code=400, detail="Username: 2–32 characters, letters, digits, . _ - only.")
    _check_fields(req.role, req.permissions, req.password)
    try:
        create_user(username, req.password, req.role, req.permissions)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail=f"User '{username}' already exists.")
    return {"ok": True}


@router.patch("/users/{username}")
def edit_user(username: str, req: UserUpdate, admin: dict = Depends(require_admin)):
    user = _user_or_404(username)
    _check_fields(req.role, req.permissions, req.password)
    if req.role == "user" and user["role"] == "admin" and count_admins() <= 1:
        raise HTTPException(status_code=400, detail="This is the last administrator — it cannot be demoted.")
    update_user(username, role=req.role, permissions=req.permissions)
    if req.password is not None:
        update_password(username, req.password)   # also logs that user out everywhere
        if username == admin["username"]:
            return {"ok": True, "access_token": create_access_token(username, admin["role"])}
    return {"ok": True}


@router.delete("/users/{username}")
def remove_user(username: str, admin: dict = Depends(require_admin)):
    user = _user_or_404(username)
    if username == admin["username"]:
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")
    if user["role"] == "admin" and count_admins() <= 1:
        raise HTTPException(status_code=400, detail="This is the last administrator — it cannot be deleted.")
    delete_user(username)
    return {"ok": True}
