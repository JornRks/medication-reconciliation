"""Password verification and database-backed login sessions.

Every protected operation in this project calls ``require_user`` with the
caller's session token. Hiding buttons in the UI is NOT the security control;
this check is.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

ROLES = ("staff", "psychiatrist")
SESSION_HOURS = 8
DEFAULT_ITERATIONS = 600_000
HASH_SCHEME = "pbkdf2_sha256"


class AuthError(PermissionError):
    """Raised when a caller is not logged in or lacks the required role."""


@dataclass(frozen=True)
class User:
    username: str
    role: str


def hash_password(password, iterations=DEFAULT_ITERATIONS, salt=None):
    """Return 'pbkdf2_sha256:<iterations>:<salt hex>:<hash hex>'."""
    if not password:
        raise ValueError("Password must not be empty.")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{HASH_SCHEME}:{iterations}:{salt.hex()}:{digest.hex()}"


def verify_password(password, stored_hash):
    """Check a password against a stored hash. Malformed hashes never match."""
    try:
        scheme, iterations, salt_hex, digest_hex = stored_hash.split(":")
        if scheme != HASH_SCHEME:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        iterations = int(iterations)
    except (AttributeError, ValueError):
        return False

    actual = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _now():
    return datetime.now(timezone.utc)


def _token_hash(token):
    # Only a hash of the token is stored, so a copied database file
    # does not contain usable session tokens.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def login(conn, accounts, username, password):
    """Verify credentials and return a new session token.

    ``accounts`` maps username -> {"role": ..., "password_hash": ...}
    and comes from local configuration (see config.py).
    """
    account = accounts.get((username or "").strip())
    if account is None or not verify_password(password, account["password_hash"]):
        raise AuthError("Invalid username or password.")

    token = secrets.token_urlsafe(32)
    now = _now()
    with conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, username, role, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                _token_hash(token),
                username.strip(),
                account["role"],
                now.isoformat(),
                (now + timedelta(hours=SESSION_HOURS)).isoformat(),
            ),
        )
    return token


def logout(conn, token):
    if token:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def require_user(conn, token, allowed_roles=ROLES):
    """Return the logged-in User for ``token`` or raise AuthError."""
    if not token or not isinstance(token, str):
        raise AuthError("You must be logged in.")

    row = conn.execute(
        "SELECT username, role, expires_at FROM sessions WHERE token_hash = ?",
        (_token_hash(token),),
    ).fetchone()
    if row is None:
        raise AuthError("Session is invalid or has been logged out.")
    if datetime.fromisoformat(row["expires_at"]) <= _now():
        logout(conn, token)
        raise AuthError("Session has expired. Please log in again.")
    if row["role"] not in allowed_roles:
        raise AuthError(f"The {row['role']} role is not allowed to do this.")

    return User(username=row["username"], role=row["role"])
