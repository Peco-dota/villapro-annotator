"""Authentication for VisionQ server — JWT-based username/password login.

All protected endpoints use:
    current_user: dict = Depends(require_user)
    # or for admin-only:
    current_user: dict = Depends(require_admin)

The JWT is passed as:
    Authorization: Bearer <token>

---
NOTE: The original API token system has been commented out below.
      It can be re-enabled if programmatic/script access is needed in the future.
      See: app/config.py get_tokens() / validate_token() / create_token() / revoke_token()
      And: app/routers/system.py token management endpoints
---
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Query, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt

from app.db import get_user, verify_password

_bearer = HTTPBearer(auto_error=False)

_DEFAULT_SECRET = "visionq-dev-secret-change-in-production"
_SECRET = os.environ.get("VISIONQ_SECRET", _DEFAULT_SECRET)
_ALGORITHM = "HS256"

if _SECRET == _DEFAULT_SECRET:
    import logging as _logging
    _logging.getLogger("visionq").warning(
        "VISIONQ_SECRET is not set — using the default dev secret. "
        "Set VISIONQ_SECRET in your environment before deploying."
    )
_TOKEN_EXPIRE_HOURS = 24 * 7  # 1 week


def _password_version(hashed_password: str) -> str:
    # bcrypt re-salts on every change, so this changes with every new password
    return hashlib.sha256(hashed_password.encode()).hexdigest()[:16]


def create_access_token(username: str, role: str) -> str:
    user = get_user(username)
    expire = datetime.now(timezone.utc) + timedelta(hours=_TOKEN_EXPIRE_HOURS)
    return jwt.encode(
        {"sub": username, "role": role, "exp": expire,
         "pv": _password_version(user["hashed_password"]) if user else ""},
        _SECRET,
        algorithm=_ALGORITHM,
    )


def authenticate_user(username: str, password: str) -> Optional[dict]:
    user = get_user(username)
    if not user:
        return None
    if not verify_password(password, user["hashed_password"]):
        return None
    return user


# Permissions a non-admin user can be given (admins always have all of them).
PERMISSIONS = [
    "data",               # Annotate, Merge, Augment
    "train",              # Training + TensorRT conversion
    "detection_view",     # see services, live view, results
    "detection_control",  # start/stop services, recording, video controls, counter reset
    "detection_manage",   # create/edit/delete services, debug, dataset capture, TCP push
    "recordings",         # Recordings + Debug logs
    "files",              # Files module (rename, move, delete, download)
]


def user_from_token(raw: str) -> Optional[dict]:
    """Resolve a JWT or API token to the current user context, or None if invalid.

    JWT users are re-read from the database on every request, so a role or permission
    change, a deleted account or a new password takes effect immediately, not when the
    token expires.
    """
    try:
        payload = jwt.decode(raw, _SECRET, algorithms=[_ALGORITHM])
    except JWTError:
        payload = None
    if payload is not None:
        user = get_user(payload.get("sub", ""))
        if not user or payload.get("pv") != _password_version(user["hashed_password"]):
            return None
        perms = list(PERMISSIONS) if user["role"] == "admin" else user["permissions"]
        return {"username": user["username"], "role": user["role"], "permissions": perms}

    from app.config import get_config
    record = get_config().validate_token(raw)
    if record:
        return {
            "username": record["label"],
            "role": "api_token",
            "services": record.get("services", []),
            "permissions": record.get("permissions", ["stream", "results", "control"]),
        }
    return None


def require_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    token: Optional[str] = Query(default=None),
) -> dict:
    # Accept token from Authorization header or ?token= query param (for <img src> URLs)
    raw = token
    if not raw and credentials and credentials.scheme.lower() == "bearer":
        raw = credentials.credentials
    user = user_from_token(raw) if raw else None
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def has_perm(user: dict, perm: str) -> bool:
    role = user.get("role")
    if role == "admin":
        return True
    if role == "api_token":
        # API tokens only reach detection/counting; their per-service scopes are checked there.
        return perm in ("detection_view", "detection_control")
    return perm in user.get("permissions", [])


def require_perm(*perms: str):
    """Dependency: the user needs at least one of `perms`."""
    def dep(user: dict = Depends(require_user)) -> dict:
        if not any(has_perm(user, p) for p in perms):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="Your account does not have permission for this. Ask an administrator.")
        return user
    return dep


def require_admin(current_user: dict = Depends(require_user)) -> dict:
    if current_user["role"] != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required.")
    return current_user


def check_service_access(user: dict, service_name: str, permission: str) -> bool:
    """Return True if the user (JWT or API token) can access the service with the given permission.

    JWT admins always pass. API token users are checked against their services and permissions lists.
    An empty services list means access to all services.
    """
    if user.get("role") != "api_token":
        return True
    allowed_services: list = user.get("services", [])
    if allowed_services and service_name not in allowed_services:
        return False
    allowed_perms: list = user.get("permissions", ["stream", "results", "control"])
    return permission in allowed_perms


# Model files are unpickled when loaded, i.e. they can carry code. Only people trusted to pick
# models (Training, Detection create/edit) may put them on disk.
MODEL_EXTS = (".pt", ".pth", ".engine", ".onnx", ".pkl")


def data_root() -> str:
    return os.path.realpath(os.environ.get("VISIONQ_DATA", os.path.expanduser("~")))


def _within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def check_path(user: dict, path: str, write: bool = False) -> str:
    """Resolve `path` for a file operation by `user`; return the real path or raise 403.

    Admins may use any path. Everyone else stays inside the data folder and never reaches
    the account database, service configs or API-token store; writing model files needs
    Training or Detection create/edit.
    """
    real = os.path.realpath(os.path.abspath(path))
    if user.get("role") == "admin":
        return real
    from app.config import get_config
    from app.db import DB_PATH
    secrets_ = (os.path.realpath(DB_PATH.parent), os.path.realpath(get_config().path))
    if not _within(real, data_root()) or any(_within(real, s) for s in secrets_):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail=f"Access outside the data folder {data_root()} is not allowed.")
    if write and real.lower().endswith(MODEL_EXTS) and not (
            has_perm(user, "train") or has_perm(user, "detection_manage")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only Training or Detection create/edit users may add or replace model files.")
    return real


# ── Legacy API token system (commented out — keep for future re-enablement) ───
#
# from fastapi import Security
# from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
# from app.config import get_config
#
# _bearer = HTTPBearer(auto_error=False)
#
# def require_token(
#     credentials: Optional[HTTPAuthorizationCredentials] = Security(_bearer),
# ) -> str:
#     config = get_config()
#     if not config.get_tokens():
#         return "__bootstrap__"
#     token: Optional[str] = None
#     if credentials and credentials.scheme.lower() == "bearer":
#         token = credentials.credentials
#     if not token or not config.validate_token(token):
#         raise HTTPException(
#             status_code=status.HTTP_401_UNAUTHORIZED,
#             detail="Invalid or missing API token.",
#             headers={"WWW-Authenticate": "Bearer"},
#         )
#     return token
