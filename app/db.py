"""База: схема, з'єднання, транзакції.

Усі суми зберігаються цілим числом копійок, щоб не втрачати копійки на float.
"""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    login TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('manager', 'owner')),
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    manager_id INTEGER NOT NULL REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    description TEXT NOT NULL DEFAULT '',
    amount INTEGER NOT NULL CHECK (amount > 0),
    issued_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    -- вручну ставляться лише ці два статуси, решта рахується у invoice_view
    manual_status TEXT NOT NULL DEFAULT 'issued'
        CHECK (manual_status IN ('issued', 'waiting')),
    refunded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS payments (
    -- AUTOINCREMENT: номер видаленої оплати не дістанеться новій, тож стара вкладка не видалить чужу
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount INTEGER NOT NULL CHECK (amount > 0),
    paid_on TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES users(id),
    -- ключ форми: подвійний тап по кнопці не створить два платежі
    form_key TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_clients_manager ON clients(manager_id);
CREATE INDEX IF NOT EXISTS idx_invoices_client ON invoices(client_id);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id);

-- Єдине місце, де рахуються статус і залишок. Менеджер рахунку = менеджер клієнта.
DROP VIEW IF EXISTS invoice_view;
CREATE VIEW invoice_view AS
SELECT t.*,
       c.name AS client_name, c.phone AS client_phone,
       c.manager_id, u.name AS manager_name,
       CASE WHEN t.refunded THEN 'refund'
            WHEN t.paid >= t.amount THEN 'paid'
            WHEN t.paid > 0 THEN 'partial'
            ELSE t.manual_status END AS status,
       CASE WHEN t.refunded THEN 0 ELSE t.amount - t.paid END AS remaining
FROM (SELECT i.*, COALESCE((SELECT SUM(p.amount) FROM payments p
                            WHERE p.invoice_id = i.id), 0) AS paid
      FROM invoices i) t
JOIN clients c ON c.id = t.client_id
JOIN users u ON u.id = c.manager_id;
"""


def connect() -> sqlite3.Connection:
    path = os.environ.get("DB_PATH", "crm.sqlite3")
    # check_same_thread=False: FastAPI може віддати один запит різним потокам пулу,
    # але саме з'єднання живе лише в межах одного запиту.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write(conn: sqlite3.Connection):
    """Транзакція запису. IMMEDIATE одразу бере блокування, тож між перевіркою
    залишку і записом платежу ніхто інший не встигне внести свій."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init() -> None:
    conn = connect()
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    conn.close()
