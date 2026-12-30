import re
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import auth, domain
from app.main import app

TODAY = domain.today()


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "login_limit", auth.LoginLimit())
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.sqlite3"))
    with TestClient(app):  # створює базу і демо-дані
        def enter(login, password):
            c = TestClient(app)
            assert c.post("/login", data=dict(login=login, password=password)).status_code == 200
            return c
        yield {
            "owner": enter("owner", "Owner-2026"),
            "olena": enter("manager", "Manager-2026"),
            "taras": enter("manager2", "Manager2-2026"),
            "db": tmp_path / "t.sqlite3",
        }


def row(web, invoice_id):
    c = sqlite3.connect(web["db"])
    c.row_factory = sqlite3.Row
    return c.execute("SELECT * FROM invoice_view WHERE id = ?", (invoice_id,)).fetchone()


def new_invoice(c, amount="1000", due=7, client="Тест"):
    url = str(c.post("/clients/new", data=dict(name=client)).url)
    client_id = re.search(r"/clients/(\d+)", url)[1]
    r = c.post(f"/clients/{client_id}/invoices/new", data=dict(
        amount=amount, issued_on=str(TODAY - timedelta(days=60)), due_on=str(TODAY + timedelta(days=due))))
    return int(client_id), int(re.search(r"/invoices/(\d+)", str(r.url))[1])


def pay(c, invoice_id, amount, day=TODAY, **extra):
    return c.post(f"/invoices/{invoice_id}/payments", data=dict(amount=amount, paid_on=str(day), **extra))


def test_anonymous_goes_to_login(web):
    for path in ("/", "/clients", "/invoices", "/clients/1", "/invoices/1"):
        r = TestClient(app).get(path, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, "/login")


def test_wrong_password(web):
    assert TestClient(app).post("/login", data=dict(login="owner", password="x")).status_code == 401


def test_several_partial_payments_until_paid(web):
    _, inv = new_invoice(web["olena"], "1000,50")
    assert row(web, inv)["status"] == "issued"
    pay(web["olena"], inv, "300")
    pay(web["olena"], inv, "200.25")
    r = row(web, inv)
    assert (r["status"], r["remaining"]) == ("partial", 50025)
    pay(web["olena"], inv, "500,25")
    r = row(web, inv)
    assert (r["status"], r["remaining"]) == ("paid", 0)
    assert pay(web["olena"], inv, "1").status_code == 422


@pytest.mark.parametrize("amount", ["1000.01", "0", "-5", "abc", "", "1.234", "1e3", "NaN"])
def test_bad_payment_amount(web, amount):
    _, inv = new_invoice(web["olena"])
    assert pay(web["olena"], inv, amount).status_code == 422
    assert row(web, inv)["paid"] == 0


def test_future_payment_rejected(web):
    _, inv = new_invoice(web["olena"])
    assert pay(web["olena"], inv, "10", TODAY + timedelta(days=1)).status_code == 422


def test_double_tap_makes_one_payment(web):
    _, inv = new_invoice(web["olena"])
    pay(web["olena"], inv, "100", form_key="same")
    pay(web["olena"], inv, "100", form_key="same")
    assert row(web, inv)["paid"] == 10000


def test_manager_has_no_access_to_foreign_records(web):
    client, inv = new_invoice(web["taras"], client="Чужий клієнт")
    olena = web["olena"]
    for path in (f"/clients/{client}", f"/clients/{client}/edit", f"/clients/{client}/invoices/new",
                 f"/invoices/{inv}", f"/invoices/{inv}/edit"):
        assert olena.get(path).status_code == 404
    for path in (f"/clients/{client}/edit", f"/clients/{client}/invoices/new", f"/invoices/{inv}/edit",
                 f"/invoices/{inv}/payments", f"/invoices/{inv}/status"):
        assert olena.post(path, data=dict(name="x", amount="1", paid_on=str(TODAY), status="waiting")).status_code == 404
    taras_id = row(web, inv)["manager_id"]
    for path in ("/", "/clients", "/invoices", f"/?manager={taras_id}"):
        assert "Чужий клієнт" not in olena.get(path).text
        assert "Чужий клієнт" in web["owner"].get(path).text


def test_manager_cannot_reassign_client(web):
    client, inv = new_invoice(web["olena"])
    mine = row(web, inv)["manager_id"]
    web["olena"].post(f"/clients/{client}/edit", data=dict(name="Нова назва", manager_id="3"))
    r = row(web, inv)
    assert (r["manager_id"], r["client_name"]) == (mine, "Нова назва")


def test_owner_reassigns_client_with_invoices(web):
    client, inv = new_invoice(web["olena"])
    web["owner"].post(f"/clients/{client}/edit", data=dict(name="Тест", manager_id="3"))
    assert web["olena"].get(f"/invoices/{inv}").status_code == 404
    assert web["taras"].get(f"/invoices/{inv}").status_code == 200


def test_only_owner_refunds(web):
    _, inv = new_invoice(web["olena"], due=-5)
    pay(web["olena"], inv, "400")
    assert "Оформити повернення" not in web["olena"].get(f"/invoices/{inv}").text
    assert web["olena"].post(f"/invoices/{inv}/refund", data=dict(on="1")).status_code == 403
    assert web["olena"].post(f"/invoices/{inv}/status", data=dict(status="refund")).status_code == 403
    assert row(web, inv)["status"] == "partial"
    assert f'href="/invoices/{inv}"' in web["owner"].get("/").text

    assert web["owner"].post(f"/invoices/{inv}/refund", data=dict(on="1")).status_code == 200
    r = row(web, inv)
    assert (r["status"], r["remaining"], r["paid"]) == ("refund", 0, 40000)
    assert f'href="/invoices/{inv}"' not in web["owner"].get("/").text
    assert pay(web["olena"], inv, "1").status_code == 422
    assert web["olena"].post(f"/invoices/{inv}/refund", data=dict(on="0")).status_code == 403

    web["owner"].post(f"/invoices/{inv}/refund", data=dict(on="0"))
    assert row(web, inv)["status"] == "partial"


def test_refund_needs_payment(web):
    _, inv = new_invoice(web["olena"])
    assert web["owner"].post(f"/invoices/{inv}/refund", data=dict(on="1")).status_code == 409


def test_manual_status(web):
    _, inv = new_invoice(web["olena"])
    web["olena"].post(f"/invoices/{inv}/status", data=dict(status="waiting"))
    assert row(web, inv)["status"] == "waiting"
    assert web["olena"].post(f"/invoices/{inv}/status", data=dict(status="paid")).status_code == 400


def test_amount_cannot_drop_below_paid(web):
    _, inv = new_invoice(web["olena"])
    pay(web["olena"], inv, "400")
    form = dict(issued_on=str(TODAY), due_on=str(TODAY))
    assert web["olena"].post(f"/invoices/{inv}/edit", data=dict(amount="399", **form)).status_code == 422
    web["olena"].post(f"/invoices/{inv}/edit", data=dict(amount="400", **form))
    assert row(web, inv)["status"] == "paid"


def test_overdue_days():
    day = lambda n: (TODAY + timedelta(days=n)).isoformat()
    assert [domain.overdue_days(day(n), 100) for n in (1, 0, -1, -34)] == [0, 0, 1, 34]
    assert domain.overdue_days(day(-34), 0) == 0


def test_owner_filter(web):
    text = web["owner"].get("/?manager=2").text
    assert "Кав&#39;ярня «Зерно»" in text and "Автосервіс" not in text


def test_foreign_site_post_rejected(web):
    assert web["owner"].post("/logout", headers={"sec-fetch-site": "cross-site"}).status_code == 403


def test_formats():
    assert domain.parse_money("12 500,5") == 1250050
    assert domain.money(1250050) == "12\u00a0500,50\u00a0₴"
    assert [domain.days(n) for n in (1, 3, 5, 11, 12, 21, 22, 111)] == \
        ["день", "дні", "днів", "днів", "днів", "день", "дні", "днів"]


def test_new_invoice_starts_from_client_choice(web):
    assert "/clients/1/invoices/new" in web["olena"].get("/clients?for=invoice").text
    assert "/clients/1/invoices/new" not in web["olena"].get("/clients").text


# ---------- знайдене під час перевірки безпеки ----------

@pytest.mark.parametrize("path", ["/invoices/" + "9" * 25, "/clients/abc", "/clients/-1", "/clients/0", "/clients/", "/xyz"])
def test_strange_addresses_are_404(web, path):
    r = web["owner"].get(path)
    assert r.status_code == 404 and "недоступна" in r.text


@pytest.mark.parametrize("value", ["9" * 25, "abc", "", "999", "1"])
def test_strange_filter_shows_everything(web, value):
    r = web["owner"].get("/", params=dict(manager=value))
    assert r.status_code == 200 and "Автосервіс" in r.text


def test_old_form_with_new_amount_is_not_lost_silently(web):
    _, inv = new_invoice(web["olena"])
    pay(web["olena"], inv, "100", form_key="same")
    r = pay(web["olena"], inv, "500", form_key="same")
    assert r.status_code == 422 and "вже внесено" in r.text
    assert row(web, inv)["paid"] == 10000


def test_payment_before_invoice_date(web):
    _, inv = new_invoice(web["olena"])
    issued = TODAY - timedelta(days=60)
    assert pay(web["olena"], inv, "10", issued - timedelta(days=1)).status_code == 422
    assert pay(web["olena"], inv, "10", issued).status_code == 200
    late = dict(amount="1000", issued_on=str(issued + timedelta(days=1)), due_on=str(TODAY))
    assert web["olena"].post(f"/invoices/{inv}/edit", data=late).status_code == 422


def payment_id(web, inv):
    return sqlite3.connect(web["db"]).execute("SELECT MAX(id) FROM payments WHERE invoice_id = ?", (inv,)).fetchone()[0]


def test_delete_payment(web):
    _, inv = new_invoice(web["olena"])
    _, other = new_invoice(web["olena"])
    pay(web["olena"], inv, "1000")
    pid = payment_id(web, inv)
    assert web["taras"].post(f"/invoices/{inv}/payments/{pid}/delete").status_code == 404
    web["olena"].post(f"/invoices/{other}/payments/{pid}/delete")  # оплата не цього рахунку
    assert row(web, inv)["status"] == "paid"
    web["olena"].post(f"/invoices/{inv}/payments/{pid}/delete")
    assert (row(web, inv)["status"], row(web, inv)["remaining"]) == ("issued", 100000)
    pay(web["olena"], inv, "5")
    assert payment_id(web, inv) > pid  # номер не використано повторно


def test_payments_locked_after_refund(web):
    _, inv = new_invoice(web["olena"])
    pay(web["olena"], inv, "100")
    web["owner"].post(f"/invoices/{inv}/refund", data=dict(on="1"))
    assert web["owner"].post(f"/invoices/{inv}/refund", data=dict(on="zzz")).status_code == 400
    assert web["olena"].post(f"/invoices/{inv}/payments/{payment_id(web, inv)}/delete").status_code == 409
    assert row(web, inv)["status"] == "refund" and row(web, inv)["paid"] == 10000


def test_password_guessing_is_limited(web):
    c = TestClient(app)
    codes = [c.post("/login", data=dict(login="owner", password=str(i))).status_code for i in range(12)]
    assert codes == [401] * 10 + [429] * 2
    assert c.post("/login", data=dict(login="owner", password="Owner-2026")).status_code == 429
    assert c.post("/login", data=dict(login="manager", password="Manager-2026")).status_code == 200


def test_successful_logins_are_not_limited(web):
    for _ in range(45):
        assert TestClient(app).post("/login", data=dict(login="owner", password="Owner-2026"),
                                    follow_redirects=False).status_code == 303


def test_client_ip_cannot_be_spoofed(monkeypatch):
    class R:
        headers = {"x-forwarded-for": "1.1.1.1, 9.9.9.9"}
        class client: host = "172.18.0.1"
    assert auth.client_ip(R) == "172.18.0.1"
    monkeypatch.setenv("TRUST_PROXY", "1")
    assert auth.client_ip(R) == "9.9.9.9"


def test_foreign_origin_rejected_without_fetch_metadata(web):
    for origin in ("https://evil.com", "null", "https://testserver.evil.com"):
        assert web["owner"].post("/clients/new", data=dict(name="x"), headers={"origin": origin}).status_code == 403
    assert web["olena"].post("/clients/new", data=dict(name="x"), headers={"origin": "http://testserver"}).status_code == 200


def test_big_request_rejected(web):
    assert web["owner"].post("/clients/new", data=dict(name="a" * 100_000)).status_code == 413
    chunks = (b"name=" + b"a" * 50_000 for _ in range(3))
    r = web["owner"].post("/clients/new", content=chunks, headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code in (400, 413)


def test_file_instead_of_text(web):
    r = web["owner"].post("/clients/new", files={"name": ("x.txt", b"abc")})
    assert r.status_code == 400 and "text/html" in r.headers["content-type"]


@pytest.mark.parametrize("name", ["\u200b", "\x00", " \n ", "\u202e"])
def test_invisible_name_rejected(web, name):
    assert web["olena"].post("/clients/new", data=dict(name=name)).status_code == 422


@pytest.mark.parametrize("bad", ["0001-01-01", "9999-12-31", "20261201", "2026-W01-1", "2026-02-30", ""])
def test_bad_dates(web, bad):
    r = web["olena"].post("/clients/1/invoices/new", data=dict(amount="1", issued_on=bad, due_on=bad))
    assert r.status_code == 422


def test_html_is_escaped_everywhere(web):
    evil = "<script>alert(1)</script>\"'><img src=x onerror=alert(1)>"
    client, inv = new_invoice(web["olena"], client=evil)
    web["olena"].post(f"/clients/{client}/edit", data=dict(name=evil, phone="\"><svg onload=1>"))
    web["olena"].post(f"/invoices/{inv}/edit", data=dict(amount="5", description=evil, issued_on=str(TODAY), due_on=str(TODAY)))
    for path in ("/", "/clients", "/invoices", f"/clients/{client}", f"/clients/{client}/edit", f"/invoices/{inv}", f"/invoices/{inv}/edit"):
        text = web["owner"].get(path).text
        assert "<script>alert" not in text and "<img src=x" not in text and "<svg onload" not in text


def test_security_headers(web):
    for r in (web["owner"].get("/"), TestClient(app).get("/login"), web["owner"].get("/nope")):
        assert "script-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["cache-control"] == "no-store"
        assert "<script>" not in r.text and "onclick" not in r.text


def test_reopening_action_address_returns_to_invoice(web):
    for path in ("payments", "status", "refund"):
        assert str(web["olena"].get(f"/invoices/3/{path}").url).endswith("/invoices/3")


def test_demo_buttons(web):
    assert "Тестові дані" not in web["olena"].get("/").text
    assert web["olena"].post("/demo", data=dict(action="clear")).status_code == 403
    assert web["owner"].post("/demo", data=dict(action="x")).status_code == 400
    web["owner"].post("/demo", data=dict(action="clear"))
    assert "Клієнтів ще немає" in web["olena"].get("/clients").text  # сесія менеджера жива
    for _ in range(2):
        web["owner"].post("/demo", data=dict(action="restore"))
    assert web["olena"].get("/clients").text.count('class="card item') == 4


def test_logout_kills_session(web):
    token = web["olena"].cookies.get(auth.COOKIE)
    web["olena"].post("/logout")
    c = TestClient(app, cookies={auth.COOKIE: token})
    assert str(c.get("/").url).endswith("/login")


def test_health_answers_monitoring():
    c = TestClient(app)
    assert c.get("/health").status_code == c.head("/health").status_code == 200


def test_client_ip_from_hosting_header(monkeypatch):
    class R:
        headers = {"cf-connecting-ip": "9.9.9.9", "x-forwarded-for": "9.9.9.9, 10.0.0.1"}
        class client: host = "10.0.0.2"
    monkeypatch.setenv("CLIENT_IP_HEADER", "cf-connecting-ip")
    assert auth.client_ip(R) == "9.9.9.9"
