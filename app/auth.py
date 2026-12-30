"""Паролі, сесії та поточний користувач."""
import hashlib
import hmac
import os
import secrets
import threading
import time

from fastapi import Depends, HTTPException, Request

from .db import get_db, write

SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
# префікс __Host- не дає сусіднім піддоменам підкинути свою cookie, працює лише з HTTPS
COOKIE = "__Host-crm_session" if SECURE else "crm_session"
SESSION_SECONDS = 7 * 24 * 3600


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


DUMMY_HASH = hash_password("немає такого користувача")


class LoginLimit:
    """Захист від підбору пароля: 10 невдалих спроб на логін і 40 на адресу за 15 хвилин."""
    WINDOW = 15 * 60

    def __init__(self):
        self.lock = threading.Lock()
        self.fails: dict[tuple, list[float]] = {}

    def start(self, ip: str, login: str) -> bool:
        """Записує спробу наперед, щоб паралельні запити не обійшли ліміт."""
        now = time.monotonic()
        with self.lock:
            self.fails = {k: fresh for k, v in self.fails.items()
                          if (fresh := [t for t in v if now - t < self.WINDOW])}
            keys = [((ip, login), 10), ((ip,), 40)]
            if any(len(self.fails.get(k, ())) >= limit for k, limit in keys):
                return False
            for k, _ in keys:
                self.fails.setdefault(k, []).append(now)
            return True

    def success(self, ip: str, login: str) -> None:
        with self.lock:
            self.fails.pop((ip, login), None)
            if self.fails.get((ip,)):
                self.fails[(ip,)].pop()


login_limit = LoginLimit()
hashing = threading.BoundedSemaphore(4)  # scrypt їсть 16 МБ на перевірку, багато одразу не запускаємо


def client_ip(request: Request) -> str:
    # За проксі справжня адреса стоїть останньою в X-Forwarded-For: її дописує сам проксі
    # Якщо перед сервером Cloudflare (як на Render), адресу дає його власний заголовок
    header = os.environ.get("CLIENT_IP_HEADER", "")
    if header and request.headers.get(header):
        return request.headers[header].strip()
    forwarded = request.headers.get("x-forwarded-for", "")
    if os.environ.get("TRUST_PROXY") == "1" and forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else ""


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def log_in(conn, login: str, password: str) -> str | None:
    """Повертає токен сесії або None. У базі лежить лише хеш токена."""
    user = conn.execute("SELECT * FROM users WHERE login = ?", (login,)).fetchone()
    # хеш рахуємо завжди: за часом відповіді не видно, чи існує логін
    with hashing:
        valid = check_password(password, user["password_hash"] if user else DUMMY_HASH)
    if not user or not valid:
        return None
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with write(conn):
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                     (_token_hash(token), user["id"], now + SESSION_SECONDS))
    return token


def log_out(conn, token: str) -> None:
    with write(conn):
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def current_user(request: Request, conn=Depends(get_db)):
    user = conn.execute(
        """SELECT u.id, u.name, u.role FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ? AND s.expires_at > ?""",
        (_token_hash(request.cookies.get(COOKIE, "")), int(time.time())),
    ).fetchone()
    if not user:
        raise HTTPException(303, headers={"Location": "/login"})
    return user


def owner_only(user=Depends(current_user)):
    if user["role"] != "owner":
        raise HTTPException(403, "Це може зробити лише власник")
    return user
