"""Схема БД, подключение и начальные данные."""
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import date, datetime

DB_PATH = os.environ.get("SALES_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "data.db"))

# Общая часть (основная база): пользователи, сессии и список проектов.
# Данные каждого проекта (номенклатура, цены, контрагенты, документы, настройки) — в отдельной базе по SCHEMA.
CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('sales','supply','director')),
  pw_hash TEXT NOT NULL, salt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created TEXT);
CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, created_at TEXT, created_by INTEGER);
"""
CORE_MIGRATIONS = [("sessions", "project_id", "INTEGER"), ("users", "last_project_id", "INTEGER"),
                   ("sessions", "impersonator_id", "INTEGER"),   # руководитель, вошедший в аккаунт менеджера
                   ("users", "perms", "TEXT"),                   # JSON-список прав; пусто — все права
                   ("users", "projects", "TEXT"),                # JSON-список доступных проектов; пусто — все
                   ("users", "deleted_at", "TEXT")]
MAIN_PROJECT_NAME = "Основной проект"

SCHEMA = """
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

# Таблицы доработок (ТЗ Project2): создаются и в новых, и в существующих базах.
NEW_TABLES = """
CREATE TABLE IF NOT EXISTS inventories(
  id INTEGER PRIMARY KEY, number TEXT, warehouse_id INTEGER NOT NULL, date TEXT NOT NULL, at TEXT NOT NULL,
  user_id INTEGER, comment TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS inventory_lines(
  id INTEGER PRIMARY KEY, inventory_id INTEGER NOT NULL, product_id INTEGER NOT NULL, qty_before REAL, qty REAL NOT NULL);
CREATE TABLE IF NOT EXISTS stock_snap(warehouse_id INTEGER PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transfers(
  id INTEGER PRIMARY KEY, number TEXT UNIQUE NOT NULL, date TEXT NOT NULL,
  from_wh INTEGER NOT NULL, to_wh INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'transit' CHECK(status IN ('transit','received','cancelled')),
  received_date TEXT, received_at TEXT, delivery_cost REAL DEFAULT 0, ttn_no TEXT DEFAULT '', ttn_date TEXT,
  order_id INTEGER, comment TEXT DEFAULT '', created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS transfer_lines(
  id INTEGER PRIMARY KEY, transfer_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
  qty REAL NOT NULL, qty_received REAL);
CREATE TABLE IF NOT EXISTS expenses(
  id INTEGER PRIMARY KEY, date TEXT NOT NULL, type TEXT NOT NULL, amount REAL NOT NULL,
  warehouse_id INTEGER, order_id INTEGER, doc_no TEXT DEFAULT '', doc_date TEXT,
  comment TEXT DEFAULT '', created_by INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_tl_t ON transfer_lines(transfer_id);
"""

# Новые колонки существующих таблиц: (таблица, колонка, определение).
MIGRATIONS = [
    ("orders", "curator", "TEXT DEFAULT ''"),
    ("orders", "contractor_id", "INTEGER"),
    ("shipments", "proxy_no", "TEXT DEFAULT ''"),
    ("shipments", "proxy_date", "TEXT"),
    ("shipments", "ttn_no", "TEXT DEFAULT ''"),
    ("shipments", "ttn_date", "TEXT"),
    ("shipments", "invoice_no", "TEXT DEFAULT ''"),
    ("shipments", "invoice_date", "TEXT"),
    ("shipments", "esf_no", "TEXT DEFAULT ''"),
    ("shipments", "esf_date", "TEXT"),
    ("shipments", "source", "TEXT DEFAULT '1c'"),
    ("shipments", "comment", "TEXT DEFAULT ''"),
    ("shipments", "created_by", "INTEGER"),
    ("shipments", "created_at", "TEXT"),
    ("receipts", "source", "TEXT DEFAULT '1c'"),
    ("receipts", "comment", "TEXT DEFAULT ''"),
    ("receipts", "created_by", "INTEGER"),
    ("receipts", "created_at", "TEXT"),
    ("specs", "signed_date", "TEXT"),
    ("specs", "original_date", "TEXT"),
    ("transfers", "received_at", "TEXT"),
    ("counterparties", "is_contractor", "INTEGER DEFAULT 0"),
    ("history", "by_user_id", "INTEGER"),          # руководитель, действовавший от имени менеджера
]

DEFAULT_SETTINGS = {
    "threshold_receivable_soon": 3,     # дебиторка скоро, дней
    "threshold_payable_week": 7,        # оплаты поставщикам на неделе, дней
    "threshold_stale_order": 1,         # заявка без движения, дней
    "threshold_spec_expiring": 14,      # истекает спецификация, дней
    "threshold_import_stale": 1,        # импорт устарел, рабочих дней
    "threshold_esf_days": 10,           # ЭСФ не позднее N дней с отгрузки
    "threshold_esf_warn": 3,            # предупреждать за N дней до срока ЭСФ
    "threshold_spec_original": 14,      # ждать оригинал спецификации, дней
    "auto_reserve_on_receipt": 1,       # приход и перемещение закрывают дефицит
    "docs_control_from": None,          # с какой даты контролировать документы (при первом запуске — сегодня)
    "order_prefix": "З-",
    "po_prefix": "ЗП-",
    "transfer_prefix": "ПМ-",
    "shipment_prefix": "ОТ-",
    "receipt_prefix": "ПР-",
    "product_prefix": "Т-",
    "inventory_prefix": "ИНВ-",             # код новой позиции, если менеджер его не указал
    "default_markup": 0,                # наценка по умолчанию для новых позиций, %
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


def today_iso():
    t = os.environ.get("APP_TODAY")
    return t[:10] if t else date.today().isoformat()


def now_ts():
    """Метка времени «сегодня + текущее время» (APP_TODAY учитывается для тестов)."""
    # с долями секунды: порядок «документ внесён до / после загрузки остатков» однозначен даже в пределах одной секунды
    return today_iso() + "T" + datetime.now().strftime("%H:%M:%S.%f")


def migrate(con):
    """Обновляет существующую базу: новые таблицы и колонки. Повторный запуск безопасен."""
    con.executescript(NEW_TABLES)
    for table, col, ddl in MIGRATIONS:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    # снимки остатков для баз, где остатки уже загружались
    if not con.execute("SELECT 1 FROM stock_snap").fetchone():
        last = con.execute("SELECT MAX(at) FROM imports WHERE kind='stock'").fetchone()[0]
        if last:
            for (w,) in con.execute("SELECT DISTINCT warehouse_id FROM stock").fetchall():
                con.execute("INSERT OR IGNORE INTO stock_snap(warehouse_id, at) VALUES(?, ?)", (w, last))


def init_project(con, default_warehouses=True):
    """Схема и настройки по умолчанию для базы одного проекта (без пользователей и сессий)."""
    con.executescript(SCHEMA)
    migrate(con)
    for k, v in DEFAULT_SETTINGS.items():
        if k == "docs_control_from":
            v = today_iso()
        con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, json.dumps(v, ensure_ascii=False)))
    if default_warehouses and not con.execute("SELECT 1 FROM warehouses").fetchone():
        for n in ("Склад 1", "Склад 2", "Склад 3"):
            con.execute("INSERT INTO warehouses(name) VALUES(?)", (n,))
    con.commit()


def init(con, with_users=True, password_file=None):
    """Основная база: пользователи, сессии, проекты и данные первого проекта.
    password_file: если задан, начальные пароли генерируются случайно и записываются в этот файл
    (для размещения в интернете), иначе используется DEFAULT_PASSWORD."""
    con.executescript(CORE_SCHEMA)
    for table, col, ddl in CORE_MIGRATIONS:
        if col not in {r[1] for r in con.execute(f"PRAGMA main.table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    if not con.execute("SELECT 1 FROM projects").fetchone():
        con.execute("INSERT INTO projects(id, name, created_at) VALUES(1, ?, ?)", (MAIN_PROJECT_NAME, now_ts()))
    init_project(con, default_warehouses=False)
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
