"""Схема БД, подключение и начальные данные."""
import hashlib
import json
import os
import secrets
import sqlite3

DB_PATH = os.environ.get("SALES_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "data.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('sales','supply','director')),
  pw_hash TEXT NOT NULL, salt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS warehouses(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  unit TEXT DEFAULT 'шт', grp TEXT DEFAULT '', purchase_price REAL DEFAULT 0,
  markup REAL DEFAULT 0, min_stock REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS counterparties(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
  type TEXT NOT NULL CHECK(type IN ('customer','supplier','both')),
  deferral_days INTEGER DEFAULT 0, contact TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS aliases(kind TEXT NOT NULL, ext TEXT NOT NULL, target_id INTEGER NOT NULL, PRIMARY KEY(kind, ext));
CREATE TABLE IF NOT EXISTS specs(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('customer','supplier')),
  counterparty_id INTEGER NOT NULL, number TEXT NOT NULL, date TEXT, valid_until TEXT,
  sign_deadline TEXT, status TEXT NOT NULL DEFAULT 'draft', comment TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY, number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
  customer_id INTEGER NOT NULL, warehouse_id INTEGER NOT NULL, desired_date TEXT,
  spec_id INTEGER, manager_id INTEGER, comment TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'new', status_changed_at TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS order_lines(
  id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, purchase_price REAL NOT NULL DEFAULT 0, sale_price REAL NOT NULL DEFAULT 0,
  reserved_qty REAL NOT NULL DEFAULT 0, pos INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS purchase_orders(
  id INTEGER PRIMARY KEY, number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
  supplier_id INTEGER NOT NULL, warehouse_id INTEGER NOT NULL, expected_date TEXT,
  prepay_date TEXT, prepay_amount REAL DEFAULT 0, spec_id INTEGER, manager_id INTEGER,
  comment TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'draft', status_changed_at TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS po_lines(
  id INTEGER PRIMARY KEY, po_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, price REAL NOT NULL DEFAULT 0, pos INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS shipments(
  id INTEGER PRIMARY KEY, doc_no TEXT NOT NULL, doc_date TEXT NOT NULL,
  counterparty_id INTEGER, warehouse_id INTEGER, order_id INTEGER, order_key TEXT DEFAULT '',
  imported_at TEXT, UNIQUE(doc_no, doc_date));
CREATE TABLE IF NOT EXISTS shipment_lines(
  id INTEGER PRIMARY KEY, shipment_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, price REAL DEFAULT 0, amount REAL DEFAULT 0, cost REAL);
CREATE TABLE IF NOT EXISTS receipts(
  id INTEGER PRIMARY KEY, doc_no TEXT NOT NULL, doc_date TEXT NOT NULL,
  counterparty_id INTEGER, warehouse_id INTEGER, po_id INTEGER, po_key TEXT DEFAULT '',
  imported_at TEXT, UNIQUE(doc_no, doc_date));
CREATE TABLE IF NOT EXISTS receipt_lines(
  id INTEGER PRIMARY KEY, receipt_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, price REAL DEFAULT 0, amount REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY, date TEXT NOT NULL, counterparty_id INTEGER NOT NULL,
  amount REAL NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('in','out')),
  basis TEXT DEFAULT '', doc_no TEXT DEFAULT '', source TEXT DEFAULT 'manual',
  target_type TEXT, target_id INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS stock(warehouse_id INTEGER NOT NULL, product_id INTEGER NOT NULL, qty REAL NOT NULL, PRIMARY KEY(warehouse_id, product_id));
CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY, kind TEXT, at TEXT, user_id INTEGER, filename TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, at TEXT, user_id INTEGER, entity TEXT, entity_id INTEGER, field TEXT, old TEXT, new TEXT);
CREATE INDEX IF NOT EXISTS ix_ol_order ON order_lines(order_id);
CREATE INDEX IF NOT EXISTS ix_pol_po ON po_lines(po_id);
CREATE INDEX IF NOT EXISTS ix_sl_sh ON shipment_lines(shipment_id);
CREATE INDEX IF NOT EXISTS ix_rl_r ON receipt_lines(receipt_id);
CREATE INDEX IF NOT EXISTS ix_hist ON history(entity, entity_id);
"""

DEFAULT_SETTINGS = {
    "threshold_receivable_soon": 3,     # дебиторка скоро, дней
    "threshold_payable_week": 7,        # оплаты поставщикам на неделе, дней
    "threshold_stale_order": 1,         # заявка без движения, дней
    "threshold_spec_expiring": 14,      # истекает спецификация, дней
    "threshold_import_stale": 1,        # импорт устарел, рабочих дней
    "order_prefix": "З-",
    "po_prefix": "ЗП-",
}

DEFAULT_USERS = [
    ("sales", "Менеджер по продажам", "sales"),
    ("supply", "Менеджер по снабжению", "supply"),
    ("director", "Руководитель", "director"),
]
DEFAULT_PASSWORD = "changeme"


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100_000).hex()


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    if not os.environ.get("SALES_NO_WAL"):
        con.execute("PRAGMA journal_mode=WAL")
    return con


def init(con, with_users=True, password_file=None):
    """password_file: если задан, начальные пароли генерируются случайно и записываются в этот файл
    (для размещения в интернете), иначе используется DEFAULT_PASSWORD."""
    con.executescript(SCHEMA)
    for k, v in DEFAULT_SETTINGS.items():
        con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, json.dumps(v)))
    if with_users and not con.execute("SELECT 1 FROM users").fetchone():
        lines = []
        for login, name, role in DEFAULT_USERS:
            pw = secrets.token_urlsafe(9) if password_file else DEFAULT_PASSWORD
            salt = secrets.token_hex(8)
            con.execute("INSERT INTO users(login, name, role, pw_hash, salt) VALUES(?,?,?,?,?)",
                        (login, name, role, hash_pw(pw, salt), salt))
            lines.append(f"{login}\t{pw}\t{name}")
        if password_file:
            with open(password_file, "w", encoding="utf-8") as f:
                f.write("Начальные пароли. Войдите, смените пароли в «Настройках» и удалите этот файл.\n\n")
                f.write("\n".join(lines) + "\n")
            os.chmod(password_file, 0o600)
    if not con.execute("SELECT 1 FROM warehouses").fetchone():
        for n in ("Склад 1", "Склад 2", "Склад 3"):
            con.execute("INSERT INTO warehouses(name) VALUES(?)", (n,))
    con.commit()


def get_settings(con):
    return {r["key"]: json.loads(r["value"]) for r in con.execute("SELECT key, value FROM settings")}


def set_setting(con, key, value):
    con.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def row(con, sql, args=()):
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None
