"""Маршрути. Доступ до даних завжди йде через scope(), find_client() і find_invoice()."""
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path as FilePath
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, db, domain, seed
from .auth import current_user, owner_only
from .db import get_db, write
from .domain import FormError

HERE = FilePath(__file__).parent
DEMO_TOOLS = os.environ.get("DEMO_TOOLS", "1") == "1"  # кнопки «повернути тестові дані» та «очистити»
MAX_BODY = 64 * 1024
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]  # більше число SQLite не приймає


@asynccontextmanager
async def lifespan(_app):
    db.init()
    seed.run_if_empty()
    yield


app = FastAPI(lifespan=lifespan, redirect_slashes=False, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters.update(money=domain.money, days=domain.days, date=domain.human_date,
                             initials=domain.initials)
templates.env.globals.update(STATUSES=domain.STATUSES, overdue_days=domain.overdue_days)

NOTICES = {
    "client": "Клієнта збережено",
    "invoice": "Рахунок збережено",
    "payment": "Оплату внесено",
    "status": "Статус змінено",
    "deleted": "Оплату видалено",
    "demo": "Тестові дані повернуто",
    "cleared": "Усі клієнти, рахунки й оплати видалено",
}


def page(request, name, user=None, status_code=200, **context):
    notice = NOTICES.get(request.query_params.get("ok", ""))
    return templates.TemplateResponse(
        request, name, {"user": user, "notice": notice, **context}, status_code=status_code)


def go(url):
    return RedirectResponse(url, status_code=303)


class BodyLimit:
    """Форми тут маленькі, тож великі запити обриваємо, не читаючи їх у пам'ять."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"0")
        if not declared.isdigit() or int(declared) > MAX_BODY:
            return await PlainTextResponse("Запит завеликий", 413)(scope, receive, send)
        received = 0

        async def limited():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY:
                raise HTTPException(413, "Запит завеликий")
            return message

        await self.app(scope, limited, send)


def same_site(request: Request) -> bool:
    """CSRF: чи форму надіслано з нашого ж сайту (плюс SameSite=Lax у cookie)."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site in ("same-origin", "none")
    origin = request.headers.get("origin")  # старі браузери без Sec-Fetch-Site
    return origin is None or urlsplit(origin).hostname == urlsplit("//" + request.headers.get("host", "")).hostname


def secure_headers(response, path="/"):
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
        "font-src 'self'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if auth.SECURE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if not path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.method not in ("GET", "HEAD") and not same_site(request):
        return secure_headers(PlainTextResponse("Запит з іншого сайту відхилено", 403))
    return secure_headers(await call_next(request), request.url.path)


app.add_middleware(BodyLimit)


@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    if exc.status_code == 303:
        return go(exc.headers["Location"])
    text = {404: "Такої сторінки немає або вона вам недоступна",
            405: "Цю сторінку не можна відкрити напряму"}.get(exc.status_code, exc.detail)
    return page(request, "error.html", status_code=exc.status_code, text=text)


@app.exception_handler(RequestValidationError)
async def bad_input(request, exc):
    in_path = any(e["loc"][0] == "path" for e in exc.errors())
    return await http_error(request, HTTPException(404) if in_path else HTTPException(400, "Не вдалося прочитати форму"))


@app.exception_handler(Exception)
async def crash(request, exc):  # сама помилка потрапляє в журнал сервера
    return secure_headers(page(request, "error.html", status_code=500, text="Сталася помилка, спробуйте ще раз"))


# ---------- доступ ----------

def scope(user) -> tuple[str, list]:
    """Умова SQL: власник бачить усе, менеджер лише своє."""
    if user["role"] == "owner":
        return "1 = 1", []
    return "manager_id = ?", [user["id"]]


def find(conn, user, table, row_id):
    where, params = scope(user)
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ? AND {where}", [row_id, *params]).fetchone()
    if not row:
        raise HTTPException(404)  # чужий запис виглядає так само, як неіснуючий
    return row


def find_client(conn, user, client_id):
    return find(conn, user, "clients", client_id)


def find_invoice(conn, user, invoice_id):
    return find(conn, user, "invoice_view", invoice_id)


def managers(conn):
    return conn.execute("SELECT id, name FROM users WHERE role = 'manager' ORDER BY name").fetchall()


# ---------- вхід ----------

@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    return {"ok": True}


@app.get("/login")
def login_form(request: Request):
    return page(request, "login.html")


@app.post("/login")
def login(request: Request, login: str = Form(""), password: str = Form(""), conn=Depends(get_db)):
    login, ip = login.strip().lower()[:100], auth.client_ip(request)
    if not auth.login_limit.start(ip, login):
        return page(request, "login.html", status_code=429, login=login,
                    error="Забагато невдалих спроб. Спробуйте за 15 хвилин")
    token = auth.log_in(conn, login, password)
    if not token:
        return page(request, "login.html", status_code=401, login=login,
                    error="Невірний логін або пароль")
    auth.login_limit.success(ip, login)
    response = go("/")
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_SECONDS,
                        httponly=True, samesite="lax", secure=auth.SECURE)
    return response


@app.post("/logout")
def logout(request: Request, conn=Depends(get_db)):
    auth.log_out(conn, request.cookies.get(auth.COOKIE, ""))
    response = go("/login")
    response.delete_cookie(auth.COOKIE, httponly=True, samesite="lax", secure=auth.SECURE)
    return response


# ---------- хто не оплатив ----------

@app.get("/")
def debtors(request: Request, manager: str = "", user=Depends(current_user), conn=Depends(get_db)):
    where, params = scope(user)
    people = managers(conn) if user["role"] == "owner" else []
    selected = next((m["id"] for m in people if str(m["id"]) == manager), None)
    if selected:
        where, params = "manager_id = ?", [selected]
    rows = conn.execute(
        f"SELECT * FROM invoice_view WHERE remaining > 0 AND {where} ORDER BY due_on, id", params).fetchall()
    today = domain.today().isoformat()
    return page(request, "debtors.html", user, tab="debtors",
                overdue=[r for r in rows if r["due_on"] < today],
                upcoming=[r for r in rows if r["due_on"] >= today],
                total=sum(r["remaining"] for r in rows),
                late_total=sum(r["remaining"] for r in rows if r["due_on"] < today),
                managers=people, selected=selected,
                demo_tools=DEMO_TOOLS and user["role"] == "owner")


# ---------- клієнти ----------

@app.get("/clients")
def clients(request: Request, user=Depends(current_user), conn=Depends(get_db)):
    where, params = scope(user)
    rows = conn.execute(
        f"""SELECT c.*, u.name AS manager_name,
                   (SELECT COUNT(*) FROM invoices i WHERE i.client_id = c.id) AS invoice_count,
                   (SELECT COALESCE(SUM(v.remaining), 0) FROM invoice_view v WHERE v.client_id = c.id) AS debt
            FROM clients c JOIN users u ON u.id = c.manager_id
            WHERE {where} ORDER BY c.id DESC""", params).fetchall()
    return page(request, "clients.html", user, tab="clients", rows=rows,
                picking=request.query_params.get("for") == "invoice")


def client_form(request, user, conn, values, client=None, error=None):
    return page(request, "client_form.html", user, tab="clients", client=client, values=values, error=error,
                managers=managers(conn), status_code=422 if error else 200)


def read_client_form(conn, user, name, phone, manager_id) -> tuple:
    name, phone = domain.clean_text(name), domain.clean_text(phone)
    if not name:
        raise FormError("Вкажіть назву або ім'я клієнта")
    if len(name) > 120 or len(phone) > 40:
        raise FormError("Назва до 120 символів, телефон до 40")
    if user["role"] == "manager":
        return name, phone, user["id"]  # менеджер не може віддати чи забрати клієнта
    if manager_id not in {str(m["id"]) for m in managers(conn)}:
        raise FormError("Оберіть менеджера")
    return name, phone, int(manager_id)


@app.get("/clients/new")
def client_new(request: Request, user=Depends(current_user), conn=Depends(get_db)):
    return client_form(request, user, conn, {})


@app.post("/clients/new")
def client_create(request: Request, name: str = Form(""), phone: str = Form(""), manager_id: str = Form(""),
                  user=Depends(current_user), conn=Depends(get_db)):
    try:
        values = read_client_form(conn, user, name, phone, manager_id)
    except FormError as e:
        return client_form(request, user, conn, dict(name=name, phone=phone, manager_id=manager_id), error=str(e))
    with write(conn):
        client_id = conn.execute(
            "INSERT INTO clients (name, phone, manager_id) VALUES (?, ?, ?)", values).lastrowid
    return go(f"/clients/{client_id}?ok=client")


@app.get("/clients/{client_id}")
def client_view(request: Request, client_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    client = find_client(conn, user, client_id)
    rows = conn.execute("SELECT * FROM invoice_view WHERE client_id = ? ORDER BY id DESC", (client_id,)).fetchall()
    manager = conn.execute("SELECT name FROM users WHERE id = ?", (client["manager_id"],)).fetchone()["name"]
    return page(request, "client.html", user, tab="clients", client=client, rows=rows, manager=manager)


@app.get("/clients/{client_id}/edit")
def client_edit(request: Request, client_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    client = find_client(conn, user, client_id)
    return client_form(request, user, conn, dict(client), client)


@app.post("/clients/{client_id}/edit")
def client_update(request: Request, client_id: Id, name: str = Form(""), phone: str = Form(""),
                  manager_id: str = Form(""), user=Depends(current_user), conn=Depends(get_db)):
    client = find_client(conn, user, client_id)
    try:
        values = read_client_form(conn, user, name, phone, manager_id)
    except FormError as e:
        return client_form(request, user, conn, dict(name=name, phone=phone, manager_id=manager_id), client, str(e))
    with write(conn):
        find_client(conn, user, client_id)  # права могли змінитися, поки форма була відкрита
        conn.execute("UPDATE clients SET name = ?, phone = ?, manager_id = ? WHERE id = ?", (*values, client_id))
    return go(f"/clients/{client_id}?ok=client")


# ---------- рахунки ----------

@app.get("/invoices")
def invoices(request: Request, user=Depends(current_user), conn=Depends(get_db)):
    where, params = scope(user)
    rows = conn.execute(f"SELECT * FROM invoice_view WHERE {where} ORDER BY id DESC", params).fetchall()
    return page(request, "invoices.html", user, tab="invoices", rows=rows)


def invoice_form(request, user, client, values, invoice=None, error=None):
    return page(request, "invoice_form.html", user, tab="invoices", client=client, values=values,
                invoice=invoice, error=error, status_code=422 if error else 200)


def read_invoice_form(amount, issued_on, due_on, description) -> tuple:
    kopecks = domain.parse_money(amount)
    issued = domain.parse_date(issued_on, "коли виставлено")
    due = domain.parse_date(due_on, "оплатити до")
    if due < issued:
        raise FormError("Строк оплати не може бути раніше дати рахунку")
    description = domain.clean_text(description)
    if len(description) > 200:
        raise FormError("Опис до 200 символів")
    return kopecks, issued.isoformat(), due.isoformat(), description


@app.get("/clients/{client_id}/invoices/new")
def invoice_new(request: Request, client_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    client = find_client(conn, user, client_id)
    today = domain.today()
    return invoice_form(request, user, client,
                        dict(issued_on=today.isoformat(), due_on=(today + timedelta(days=7)).isoformat()))


@app.post("/clients/{client_id}/invoices/new")
def invoice_create(request: Request, client_id: Id, amount: str = Form(""), issued_on: str = Form(""),
                   due_on: str = Form(""), description: str = Form(""),
                   user=Depends(current_user), conn=Depends(get_db)):
    client = find_client(conn, user, client_id)
    try:
        values = read_invoice_form(amount, issued_on, due_on, description)
    except FormError as e:
        return invoice_form(request, user, client, dict(
            amount=amount, issued_on=issued_on, due_on=due_on, description=description), error=str(e))
    with write(conn):
        find_client(conn, user, client_id)
        invoice_id = conn.execute(
            "INSERT INTO invoices (amount, issued_on, due_on, description, client_id) VALUES (?, ?, ?, ?, ?)",
            (*values, client_id)).lastrowid
    return go(f"/invoices/{invoice_id}?ok=invoice")


def invoice_page(request, user, conn, invoice, error=None, values=None):
    payments = conn.execute(
        """SELECT p.*, u.name AS author FROM payments p JOIN users u ON u.id = p.created_by
           WHERE invoice_id = ? ORDER BY paid_on DESC, p.id DESC""", (invoice["id"],)).fetchall()
    return page(request, "invoice.html", user, tab="invoices", inv=invoice, payments=payments, error=error,
                values=values or dict(paid_on=domain.today().isoformat()),
                today=domain.today().isoformat(), form_key=secrets.token_hex(16),
                status_code=422 if error else 200)


@app.get("/invoices/{invoice_id}")
def invoice_view(request: Request, invoice_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    return invoice_page(request, user, conn, find_invoice(conn, user, invoice_id))


@app.get("/invoices/{invoice_id}/edit")
def invoice_edit(request: Request, invoice_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    invoice = find_invoice(conn, user, invoice_id)
    return invoice_form(request, user, find_client(conn, user, invoice["client_id"]),
                        {**dict(invoice), "amount": domain.money_input(invoice["amount"])}, invoice)


@app.post("/invoices/{invoice_id}/edit")
def invoice_update(request: Request, invoice_id: Id, amount: str = Form(""), issued_on: str = Form(""),
                   due_on: str = Form(""), description: str = Form(""),
                   user=Depends(current_user), conn=Depends(get_db)):
    invoice = find_invoice(conn, user, invoice_id)
    try:
        values = read_invoice_form(amount, issued_on, due_on, description)
        with write(conn):
            fresh = find_invoice(conn, user, invoice_id)
            if fresh["refunded"]:
                raise FormError("Рахунок з поверненням змінити не можна")
            if values[0] < fresh["paid"]:
                raise FormError(f"Уже сплачено {domain.money(fresh['paid'])}, сума не може бути меншою")
            first = conn.execute("SELECT MIN(paid_on) FROM payments WHERE invoice_id = ?", (invoice_id,)).fetchone()[0]
            if first and values[1] > first:
                raise FormError(f"Перша оплата була {domain.human_date(first)}, рахунок не може бути пізнішим")
            conn.execute("UPDATE invoices SET amount = ?, issued_on = ?, due_on = ?, description = ? WHERE id = ?",
                         (*values, invoice_id))
    except FormError as e:
        return invoice_form(request, user, find_client(conn, user, invoice["client_id"]), dict(
            amount=amount, issued_on=issued_on, due_on=due_on, description=description), invoice, str(e))
    return go(f"/invoices/{invoice_id}?ok=invoice")


@app.post("/invoices/{invoice_id}/payments")
def payment_create(request: Request, invoice_id: Id, amount: str = Form(""), paid_on: str = Form(""),
                   form_key: str = Form(""), user=Depends(current_user), conn=Depends(get_db)):
    find_invoice(conn, user, invoice_id)
    try:
        kopecks = domain.parse_money(amount)
        day = domain.parse_date(paid_on, "коли сплачено")
        if day > domain.today():
            raise FormError("Дата оплати ще не настала")
        with write(conn):
            invoice = find_invoice(conn, user, invoice_id)
            key = form_key[:64] or secrets.token_hex(16)
            same = conn.execute("SELECT * FROM payments WHERE form_key = ?", (key,)).fetchone()
            if same:
                if (same["invoice_id"], same["amount"], same["paid_on"]) == (invoice_id, kopecks, day.isoformat()):
                    return go(f"/invoices/{invoice_id}?ok=payment")  # подвійний тап: оплата вже записана
                raise FormError("Попередню оплату вже внесено. Перевірте суму і натисніть ще раз")
            if day.isoformat() < invoice["issued_on"]:
                raise FormError(f"Рахунок виставлено {domain.human_date(invoice['issued_on'])}, оплата не може бути раніше")
            if invoice["remaining"] <= 0:
                raise FormError("За цим рахунком уже нічого сплачувати")
            if kopecks > invoice["remaining"]:
                raise FormError(f"Більше за залишок. Можна внести до {domain.money(invoice['remaining'])}")
            conn.execute(
                "INSERT INTO payments (invoice_id, amount, paid_on, created_by, form_key) VALUES (?, ?, ?, ?, ?)",
                (invoice_id, kopecks, day.isoformat(), user["id"], key))
    except FormError as e:
        return invoice_page(request, user, conn, find_invoice(conn, user, invoice_id), str(e),
                            dict(amount=amount, paid_on=paid_on))
    return go(f"/invoices/{invoice_id}?ok=payment")


@app.post("/invoices/{invoice_id}/payments/{payment_id}/delete")
def payment_delete(invoice_id: Id, payment_id: Id, user=Depends(current_user), conn=Depends(get_db)):
    with write(conn):
        if find_invoice(conn, user, invoice_id)["refunded"]:
            raise HTTPException(409, "За рахунком оформлено повернення, оплати змінити не можна")
        conn.execute("DELETE FROM payments WHERE id = ? AND invoice_id = ?", (payment_id, invoice_id))
    return go(f"/invoices/{invoice_id}?ok=deleted")


@app.post("/invoices/{invoice_id}/status")
def status_update(invoice_id: Id, status: str = Form(""), user=Depends(current_user), conn=Depends(get_db)):
    """Ручні статуси до першої оплати. Далі статус веде сама система."""
    find_invoice(conn, user, invoice_id)
    if status == "refund" and user["role"] != "owner":
        raise HTTPException(403, "Статус «Повернення» ставить лише власник")
    if status == "refund":
        return refund(invoice_id, "1", user, conn)
    if status not in ("issued", "waiting"):
        raise HTTPException(400, "Цей статус визначається оплатами, вручну його не поставити")
    with write(conn):
        if find_invoice(conn, user, invoice_id)["status"] not in ("issued", "waiting"):
            raise HTTPException(409, "За рахунком уже є оплати, статус визначається автоматично")
        conn.execute("UPDATE invoices SET manual_status = ? WHERE id = ?", (status, invoice_id))
    return go(f"/invoices/{invoice_id}?ok=status")


@app.post("/invoices/{invoice_id}/refund")
def refund(invoice_id: Id, on: str = Form("1"), user=Depends(owner_only), conn=Depends(get_db)):
    if on not in ("0", "1"):
        raise HTTPException(400, "Невідома дія")
    with write(conn):
        invoice = find_invoice(conn, user, invoice_id)
        if on == "1" and invoice["paid"] == 0:
            raise HTTPException(409, "За рахунком ще не було оплат, повертати нічого")
        conn.execute("UPDATE invoices SET refunded = ? WHERE id = ?", (1 if on == "1" else 0, invoice_id))
    return go(f"/invoices/{invoice_id}?ok=status")


# Після помилки у формі адреса лишається такою ж. Якщо її відкрити ще раз, показуємо сам рахунок.
@app.get("/invoices/{invoice_id}/payments")
@app.get("/invoices/{invoice_id}/status")
@app.get("/invoices/{invoice_id}/refund")
@app.get("/invoices/{invoice_id}/payments/{payment_id}/delete")
def back_to_invoice(invoice_id: Id, user=Depends(current_user)):
    return go(f"/invoices/{invoice_id}")


# ---------- тестові дані ----------

@app.post("/demo")
def demo(action: str = Form(""), user=Depends(owner_only), conn=Depends(get_db)):
    if not DEMO_TOOLS:
        raise HTTPException(404)
    if action not in ("restore", "clear"):
        raise HTTPException(400, "Невідома дія")
    with write(conn):
        seed.clear(conn)
        if action == "restore":
            seed.fill_data(conn)
    return go("/?ok=demo" if action == "restore" else "/?ok=cleared")


@app.get("/demo")
@app.get("/logout")
def back_home():
    return go("/")
