"""Демо-дані. Запуск вручну з повним очищенням: python -m app.seed --reset"""
import sys
from datetime import timedelta

from . import db, domain
from .auth import hash_password

USERS = [  # логін, ім'я, роль, пароль
    ("owner", "Ірина Савчук", "owner", "Owner-2026"),
    ("manager", "Олена Коваль", "manager", "Manager-2026"),
    ("manager2", "Тарас Бондар", "manager", "Manager2-2026"),
]
# менеджер, клієнт, рахунки: (опис, сума грн, строк через N днів від сьогодні, статус, оплати [(сума, днів тому)], повернення)
CLIENTS = [
    ("manager", "Кав'ярня «Зерно»", [
        ("Сайт з онлайн-меню", 48000, -34, "waiting", [(15000, 40), (9500, 12)], 0),
        ("Підтримка сайту, січень", 6500, 9, "issued", [], 0)]),
    ("manager", "ФОП Гриценко А. В.", [
        ("Налаштування обліку", 22400, -11, "waiting", [], 0)]),
    ("manager", "Студія йоги «Подих»", [
        ("Чат-бот для запису", 18000, -20, "waiting", [(9000, 30), (9000, 21)], 0)]),
    ("manager", "ТОВ «Північний склад»", [
        ("Інтеграція з CRM", 73250.50, 4, "waiting", [(20000, 3)], 0)]),
    ("manager2", "Клініка «Усмішка плюс»", [
        ("Впровадження CRM", 96000, -57, "waiting", [(30000, 70)], 0),
        ("Навчання персоналу", 12000, -45, "waiting", [(12000, 50)], 1)]),
    ("manager2", "Автосервіс «Гальмо»", [
        ("Телефонія та запис дзвінків", 14800, -1, "issued", [], 0)]),
    ("manager2", "Школа англійської Lingo Hub", [
        ("Лендінг курсу", 27000, 12, "issued", [], 0)]),
]


def fill_users(conn):
    for login, name, role, password in USERS:
        conn.execute("INSERT INTO users (login, name, role, password_hash) VALUES (?, ?, ?, ?)",
                     (login, name, role, hash_password(password)))


def clear(conn):
    """Прибирає клієнтів, рахунки й оплати. Користувачі та їхні сесії лишаються."""
    for table in ("payments", "invoices", "clients"):
        conn.execute(f"DELETE FROM {table}")


def fill_data(conn):
    today = domain.today()
    day = lambda shift: (today + timedelta(days=shift)).isoformat()
    ids = {u["login"]: u["id"] for u in conn.execute("SELECT id, login FROM users")}
    for n, (manager, client, invoices) in enumerate(CLIENTS, 1):
        client_id = conn.execute("INSERT INTO clients (name, phone, manager_id) VALUES (?, ?, ?)",
                                 (client, f"+380 00 000 00 {n:02d}", ids[manager])).lastrowid
        for description, amount, due, status, payments, refunded in invoices:
            issued = min([due - 14, 0] + [-ago for _, ago in payments])
            invoice_id = conn.execute(
                """INSERT INTO invoices (client_id, description, amount, issued_on, due_on, manual_status, refunded)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (client_id, description, round(amount * 100), day(issued), day(due), status, refunded)).lastrowid
            for i, (paid, ago) in enumerate(payments):
                conn.execute(
                    "INSERT INTO payments (invoice_id, amount, paid_on, created_by, form_key) VALUES (?, ?, ?, ?, ?)",
                    (invoice_id, paid * 100, day(-ago), ids[manager], f"seed-{invoice_id}-{i}"))


def run_if_empty(reset: bool = False):
    conn = db.connect()
    with db.write(conn):
        if reset:
            clear(conn)
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM users")
        if not conn.execute("SELECT 1 FROM users").fetchone():
            fill_users(conn)
            fill_data(conn)
    conn.close()


if __name__ == "__main__":
    db.init()
    run_if_empty(reset="--reset" in sys.argv)
    print("Готово")
