import binascii
import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import ACCESS_TOKEN_MINUTES, JWT_SECRET
from app.database import get_db
from app.models import User

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, digest_hex = stored_hash.split(":", 1)
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def create_access_token(user: User) -> str:
    now = int(time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(
        json.dumps(
            {
                "sub": user.id,
                "role": user.role,
                "exp": now + ACCESS_TOKEN_MINUTES * 60,
                "iat": now,
            },
            separators=(",", ":"),
        ).encode()
    )
    message = f"{header}.{payload}".encode()
    signature = hmac.new(JWT_SECRET.encode(), message, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64(signature)}"


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid bearer token required",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if credentials is None:
        raise unauthorized

    try:
        parts = credentials.credentials.split(".")
        if len(parts) != 3:
            raise unauthorized

        header, payload, signature = parts

        message = f"{header}.{payload}".encode()
        expected = _b64(
            hmac.new(
                JWT_SECRET.encode(),
                message,
                hashlib.sha256,
            ).digest()
        )

        if not hmac.compare_digest(signature, expected):
            raise unauthorized

        def decode_segment(segment: str):
            padded = segment + "=" * (-len(segment) % 4)
            decoded = base64.b64decode(
                padded,
                altchars=b"-_",
                validate=True,
            )
            return json.loads(decoded)

        decoded_header = decode_segment(header)
        decoded = decode_segment(payload)

        if not isinstance(decoded_header, dict):
            raise unauthorized

        if (
            decoded_header.get("alg") != "HS256"
            or decoded_header.get("typ") != "JWT"
        ):
            raise unauthorized

        if not isinstance(decoded, dict):
            raise unauthorized

        subject = decoded.get("sub")
        role = decoded.get("role")
        exp = decoded.get("exp")
        issued_at = decoded.get("iat")

        if (
            not isinstance(subject, str)
            or not subject
            or not isinstance(role, str)
            or not role
            or isinstance(exp, bool)
            or not isinstance(exp, int)
            or isinstance(issued_at, bool)
            or not isinstance(issued_at, int)
        ):
            raise unauthorized

        now = int(time.time())

        if exp <= now or issued_at > now or exp <= issued_at:
            raise unauthorized

        user = db.get(User, subject)

        if user is None or user.role != role:
            raise unauthorized

        return user

    except (
        ValueError,
        TypeError,
        json.JSONDecodeError,
        binascii.Error,
        UnicodeDecodeError,
    ):
        raise unauthorized


def accessible_facility_id(user: User, requested_facility_id: str | None = None) -> str | None:
    if user.role == "network_administrator":
        return requested_facility_id
    if not user.facility_id:
        raise HTTPException(status_code=403, detail="User is not assigned to a facility")
    if requested_facility_id and requested_facility_id != user.facility_id:
        raise HTTPException(status_code=403, detail="Cannot access another facility")
    return user.facility_id



def require_roles(*roles: str):
    def role_dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="Insufficient role for this action")
        return user

    return role_dependency
