"""HTTP-сервер: JSON API + статические файлы интерфейса. Только стандартная библиотека Python 3.8+.

Запуск:  python3 app/server.py [--port 8000] [--demo]
"""
import argparse
import base64
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import zipfile
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db  # noqa: E402
import importer  # noqa: E402
import logic  # noqa: E402
import xlsx_writer  # noqa: E402
from db import now_ts, row, rows  # noqa: E402

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LOCK = threading.RLock()
CON = None          # основная база: пользователи, сессии, проекты и данные проекта № 1
CORE_PATH = None
PROJECT_CONS = {}   # id проекта -> подключение к его базе (основная база подключена к ней как core)


class ApiError(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def now():
    return datetime.now().isoformat(timespec="seconds")


def log_history(con, user, entity, eid, field, old, new):
    if str(old) == str(new):
        return
    con.execute("INSERT INTO history(at, user_id, entity, entity_id, field, old, new, by_user_id) VALUES(?,?,?,?,?,?,?,?)",
                (now(), user["id"] if user else None, entity, eid, field, "" if old is None else str(old),
                 "" if new is None else str(new), (user or {}).get("impersonator_id")))


def need(cond, msg):
    if not cond:
        raise ApiError(msg)


def require_role(user, *roles):
    if user["role"] not in roles:
        raise ApiError("Недостаточно прав для этого действия", 403)


class Binary:
    """Двоичный ответ (например, файл xlsx) вместо JSON."""
    def __init__(self, data, ctype, filename):
        self.data, self.ctype, self.filename = data, ctype, filename


def next_number(con, table, prefix, col="number", only_prefix=False):
    nums = [r[0] for r in con.execute(f"SELECT {col} FROM {table}")]
    mx = 0
    for n in nums:
        if only_prefix and not (n or "").startswith(prefix):
            continue
        m = re.search(r"(\d+)\s*$", n or "")
        if m:
            mx = max(mx, int(m.group(1)))
    return f"{prefix}{mx + 1:04d}"


# ===================== ПРОЕКТЫ =====================
def project_path(pid):
    """Файл базы проекта: проект № 1 — основная база, остальные — рядом с ней (data_p2.db …)."""
    if pid == 1:
        return CORE_PATH
    base, ext = os.path.splitext(CORE_PATH)
    return f"{base}_p{pid}{ext or '.db'}"


def project_con(pid):
    """Подключение к базе проекта. Пользователи и сессии берутся из основной базы (ATTACH … AS core)."""
    if not pid or pid == 1:
        return CON
    if pid in PROJECT_CONS:
        return PROJECT_CONS[pid]
    if not row(CON, "SELECT id FROM projects WHERE id=?", (pid,)):
        return CON
    con = db.connect(project_path(pid))
    db.init_project(con, default_warehouses=False)
    con.execute("ATTACH DATABASE ? AS core", (CORE_PATH,))
    PROJECT_CONS[pid] = con
    return con


def projects_list():
    return rows(CON, "SELECT id, name, created_at FROM projects ORDER BY id")


def _projects_for(user):
    allowed = user_projects(user)
    return [p for p in projects_list() if allowed is None or p["id"] in allowed]


# ===================== ROUTES =====================
ROUTES = []


def route(method, pattern, auth=True, perm=None):
    """perm — право доступа (PERMS), без которого менеджер не может вызвать этот запрос; у руководителя есть все права."""
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, auth, perm))
        return fn
    return deco


# Права доступа менеджеров. Руководитель (role=director) имеет все права всегда.
PERMS = {
    "catalog": "Заводить и менять товары, контрагентов (поставщиков, заказчиков, подрядчиков) и склады",
    "prices": "Вносить и менять цены закупа и продажи",
    "inventory": "Вносить фактические остатки по инвентаризации",
    "import": "Импорт из 1С и перенос данных",
    "money": "Вносить и менять оплаты и расходы",
    "profit": "Видеть сводку руководителя и прибыль",
    "export": "Выгружать все данные в Excel",
}


def user_perms(u):
    """Набор прав пользователя. Пустое значение в базе — все права (как было до появления настроек прав)."""
    if u.get("role") == "director":
        return set(PERMS)
    raw = u.get("perms")
    if raw in (None, ""):
        return set(PERMS)
    try:
        return set(json.loads(raw)) & set(PERMS)
    except ValueError:
        return set()


def user_projects(u):
    """Список id доступных проектов или None — все проекты."""
    if u.get("role") == "director" or u.get("projects") in (None, ""):
        return None
    try:
        return [int(x) for x in json.loads(u["projects"])]
    except (ValueError, TypeError):
        return []


def require_perm(user, perm):
    if perm not in user_perms(user):
        raise ApiError(f"Нет права: {PERMS[perm].lower()}. Обратитесь к руководителю.", 403)


# ---------- auth ----------
FAILED_LOGINS = {}   # login -> [время неудачных попыток]
MAX_FAILS, FAIL_WINDOW = 5, 900


@route("POST", "/api/login", auth=False)
def api_login(con, user, body, q, h):
    login = (body.get("login") or "").strip()
    t = time.time()
    fails = [x for x in FAILED_LOGINS.get(login.lower(), []) if t - x < FAIL_WINDOW]
    if len(fails) >= MAX_FAILS:
        raise ApiError("Слишком много неудачных попыток. Попробуйте через 15 минут.", 429)
    u = row(CON, "SELECT * FROM users WHERE login=? AND deleted_at IS NULL", (login,))
    if not u or db.hash_pw(body.get("password") or "", u["salt"]) != u["pw_hash"]:
        FAILED_LOGINS[login.lower()] = fails + [t]
        raise ApiError("Неверный логин или пароль", 401)
    FAILED_LOGINS.pop(login.lower(), None)
    token = secrets.token_hex(24)
    pid = u.get("last_project_id") if row(CON, "SELECT 1 FROM projects WHERE id=?", (u.get("last_project_id") or 0,)) else 1
    con.execute("INSERT INTO sessions(token, user_id, created, project_id) VALUES(?,?,?,?)", (token, u["id"], now(), pid))
    con.commit()
    h.set_cookie = f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"
    return {"id": u["id"], "login": u["login"], "name": u["name"], "role": u["role"]}


@route("POST", "/api/logout")
def api_logout(con, user, body, q, h):
    con.execute("DELETE FROM sessions WHERE token=?", (h.token,))
    con.commit()
    h.set_cookie = "sid=; Path=/; Max-Age=0"
    return {"ok": True}


def user_out(user):
    """Пользователь для интерфейса: права списком, без служебных полей."""
    out = {k: user[k] for k in ("id", "login", "name", "role") if k in user}
    out["perms"] = sorted(user_perms(user))
    out["project_id"] = user.get("project_id")
    if user.get("impersonator_id"):
        imp = row(CON, "SELECT name FROM users WHERE id=?", (user["impersonator_id"],))
        out["impersonator"] = imp["name"] if imp else "руководитель"
    return out


@route("GET", "/api/me")
def api_me(con, user, body, q, h):
    return user_out(user)


@route("POST", "/api/password")
def api_password(con, user, body, q, h):
    need(not user.get("impersonator_id"), "В чужом аккаунте пароль не меняется — задайте его в «Настройках → Пользователи»")
    u = row(con, "SELECT * FROM users WHERE id=?", (user["id"],))
    need(db.hash_pw(body.get("old") or "", u["salt"]) == u["pw_hash"], "Текущий пароль указан неверно")
    new = body.get("new") or ""
    need(len(new) >= 6, "Пароль должен быть не короче 6 символов")
    salt = secrets.token_hex(8)
    con.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (db.hash_pw(new, salt), salt, user["id"]))
    con.commit()
    return {"ok": True}


# ---------- meta ----------
@route("GET", "/api/meta")
def api_meta(con, user, body, q, h):
    snap_today = logic.get_today()
    last = {k: (row(con, "SELECT MAX(at) AS at FROM imports WHERE kind=?", (k,)) or {}).get("at")
            for k in ("stock", "sales", "receipts", "payments")}
    projects = _projects_for(user)
    return dict(
        today=snap_today.isoformat(),
        user=user_out(user),
        perm_labels=PERMS,
        projects=projects,
        project=next((p for p in projects if p["id"] == user.get("project_id")), projects[0] if projects else None),
        order_statuses=logic.ORDER_STATUSES, order_manual=logic.ORDER_MANUAL,
        po_statuses=logic.PO_STATUSES, po_manual=logic.PO_MANUAL, spec_statuses=logic.SPEC_STATUSES,
        transfer_statuses=logic.TRANSFER_STATUSES, expense_types=logic.EXPENSE_TYPES,
        expense_manual=logic.EXPENSE_MANUAL, shipment_docs=dict(logic.SHIPMENT_DOCS),
        warehouses=rows(con, "SELECT * FROM warehouses ORDER BY name"),
        products=rows(con, "SELECT * FROM products ORDER BY name"),
        counterparties=rows(con, "SELECT * FROM counterparties ORDER BY name"),
        users=_users_out(user),
        specs=rows(con, "SELECT id, kind, counterparty_id, number, status, valid_until FROM specs ORDER BY date DESC, id DESC"),
        settings=db.get_settings(con),
        last_import=last,
        import_stale=_import_stale(con, snap_today),
    )


def _import_stale(con, today):
    st = db.get_settings(con)
    r = row(con, "SELECT MAX(at) AS at FROM imports WHERE kind IN ('stock','sales','receipts')")
    if not r or not r["at"]:
        return True
    return logic.business_days_between(logic.d(r["at"]), today) > int(st["threshold_import_stale"])


# ---------- справочники ----------
def _product_out(p):
    p = dict(p)
    p["sale_price"] = round(p["purchase_price"] * (1 + (p["markup"] or 0) / 100), 2)
    p["unit_profit"] = round(p["sale_price"] - p["purchase_price"], 2)
    return p


@route("GET", "/api/products")
def api_products(con, user, body, q, h):
    return [_product_out(p) for p in rows(con, "SELECT * FROM products ORDER BY name")]


def _product_vals(body, con=None):
    """Позицию заводит любой менеджер. Код необязателен (присвоится автоматически).
    Цену продажи можно задать напрямую — наценка пересчитается от закупа."""
    need((body.get("name") or "").strip(), "Укажите наименование")
    pp = float(body.get("purchase_price") or 0)
    need(pp >= 0, "Цена закупа не может быть отрицательной")
    markup = float(body.get("markup") or 0)
    sp = body.get("sale_price")
    if sp not in (None, ""):
        sp = float(sp)
        need(sp >= 0, "Цена продажи не может быть отрицательной")
        if pp > 0:
            markup = round((sp / pp - 1) * 100, 4)
        else:
            need(sp == 0, "Чтобы задать цену продажи, укажите цену закупа")
    code = (body.get("code") or "").strip()
    if not code and con is not None:
        code = next_number(con, "products", db.get_settings(con).get("product_prefix") or "Т-", "code", only_prefix=True)
    need(code, "Укажите код позиции")
    return dict(code=code, name=body["name"].strip(), unit=(body.get("unit") or "шт").strip(),
                grp=(body.get("grp") or "").strip(), purchase_price=pp,
                markup=markup, min_stock=float(body.get("min_stock") or 0))


@route("POST", "/api/products", perm="catalog")
def api_product_create(con, user, body, q, h):
    v = _product_vals(body, con)
    if v["purchase_price"] or v["markup"]:
        require_perm(user, "prices")
    need(not row(con, "SELECT id FROM products WHERE code=?", (v["code"],)), "Позиция с таким кодом уже есть")
    cur = con.execute("INSERT INTO products(code, name, unit, grp, purchase_price, markup, min_stock)"
                      " VALUES(:code,:name,:unit,:grp,:purchase_price,:markup,:min_stock)", v)
    log_history(con, user, "product", cur.lastrowid, "created", "", f"{v['name']} ({v['code']}), закуп {logic.money(v['purchase_price'])}")
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/products/(\d+)", perm="catalog")
def api_product_update(con, user, body, q, h, pid):
    old = row(con, "SELECT * FROM products WHERE id=?", (pid,))
    need(old, "Позиция не найдена")
    v = _product_vals(dict(body, code=body.get("code") or old["code"]), con)
    if abs(v["purchase_price"] - old["purchase_price"]) > 1e-6 or abs(v["markup"] - old["markup"]) > 1e-4:
        require_perm(user, "prices")
    dup = row(con, "SELECT id FROM products WHERE code=? AND id<>?", (v["code"], pid))
    need(not dup, "Позиция с таким кодом уже есть")
    log_history(con, user, "product", pid, "purchase_price", old["purchase_price"], v["purchase_price"])
    log_history(con, user, "product", pid, "markup", round(old["markup"], 2), round(v["markup"], 2))
    log_history(con, user, "product", pid, "name", old["name"], v["name"])
    con.execute("UPDATE products SET code=:code, name=:name, unit=:unit, grp=:grp, purchase_price=:purchase_price,"
                " markup=:markup, min_stock=:min_stock WHERE id=:id", dict(v, id=pid))
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/products/(\d+)", perm="catalog")
def api_product_delete(con, user, body, q, h, pid):
    for t in ("order_lines", "po_lines", "shipment_lines", "receipt_lines", "transfer_lines"):
        need(not row(con, f"SELECT 1 FROM {t} WHERE product_id=? LIMIT 1", (pid,)), "Позиция используется в документах — удалить нельзя")
    con.execute("DELETE FROM stock WHERE product_id=?", (pid,))
    con.execute("DELETE FROM products WHERE id=?", (pid,))
    con.commit()
    return {"ok": True}


@route("GET", "/api/counterparties")
def api_cps(con, user, body, q, h):
    return rows(con, "SELECT * FROM counterparties ORDER BY name")


def _cp_vals(body):
    need((body.get("name") or "").strip(), "Укажите наименование")
    need(body.get("type") in ("customer", "supplier", "both"), "Укажите тип контрагента")
    return dict(name=body["name"].strip(), type=body["type"], deferral_days=int(body.get("deferral_days") or 0),
                contact=(body.get("contact") or "").strip(), is_contractor=1 if body.get("is_contractor") else 0)


@route("POST", "/api/counterparties", perm="catalog")
def api_cp_create(con, user, body, q, h):
    v = _cp_vals(body)
    need(not row(con, "SELECT id FROM counterparties WHERE name=?", (v["name"],)), "Контрагент с таким наименованием уже есть")
    cur = con.execute("INSERT INTO counterparties(name, type, deferral_days, contact, is_contractor)"
                      " VALUES(:name,:type,:deferral_days,:contact,:is_contractor)", v)
    log_history(con, user, "counterparty", cur.lastrowid, "created", "", v["name"])
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/counterparties/(\d+)", perm="catalog")
def api_cp_update(con, user, body, q, h, cid):
    v = _cp_vals(body)
    old = row(con, "SELECT * FROM counterparties WHERE id=?", (cid,))
    need(old, "Контрагент не найден")
    log_history(con, user, "counterparty", cid, "deferral_days", old["deferral_days"], v["deferral_days"])
    log_history(con, user, "counterparty", cid, "name", old["name"], v["name"])
    con.execute("UPDATE counterparties SET name=:name, type=:type, deferral_days=:deferral_days, contact=:contact,"
                " is_contractor=:is_contractor WHERE id=:id", dict(v, id=cid))
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/counterparties/(\d+)", perm="catalog")
def api_cp_delete(con, user, body, q, h, cid):
    for t, c in (("orders", "customer_id"), ("orders", "contractor_id"), ("purchase_orders", "supplier_id"), ("shipments", "counterparty_id"),
                 ("receipts", "counterparty_id"), ("payments", "counterparty_id"), ("specs", "counterparty_id")):
        need(not row(con, f"SELECT 1 FROM {t} WHERE {c}=? LIMIT 1", (cid,)), "Контрагент используется в документах — удалить нельзя")
    con.execute("DELETE FROM counterparties WHERE id=?", (cid,))
    con.commit()
    return {"ok": True}


@route("GET", "/api/warehouses")
def api_whs(con, user, body, q, h):
    return rows(con, "SELECT * FROM warehouses ORDER BY name")


@route("POST", "/api/warehouses", perm="catalog")
def api_wh_create(con, user, body, q, h):
    name = (body.get("name") or "").strip()
    need(name, "Укажите наименование склада")
    cur = con.execute("INSERT INTO warehouses(name) VALUES(?)", (name,))
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/warehouses/(\d+)", perm="catalog")
def api_wh_update(con, user, body, q, h, wid):
    name = (body.get("name") or "").strip()
    need(name, "Укажите наименование склада")
    con.execute("UPDATE warehouses SET name=? WHERE id=?", (name, wid))
    con.commit()
    return {"ok": True}


# ---------- спецификации ----------
@route("GET", "/api/specs")
def api_specs(con, user, body, q, h):
    s = logic.Snap(con)
    out = []
    for sp in sorted(s.specs.values(), key=lambda x: (x["date"] or "", x["id"]), reverse=True):
        x = dict(sp)
        x["counterparty"] = s.cps.get(sp["counterparty_id"], {}).get("name")
        docs = [o for o in s.orders.values() if o["spec_id"] == sp["id"]] if sp["kind"] == "customer" else \
               [p for p in s.pos.values() if p["spec_id"] == sp["id"]]
        x["docs_total"] = len(docs)
        x["docs_active"] = sum(1 for o in docs if o["active"])
        x["sign_overdue"] = (sp["status"] not in ("signed", "not_required", "annulled") and bool(sp["sign_deadline"])
                             and logic.d(sp["sign_deadline"]) < s.today)
        x["expired"] = bool(sp["valid_until"]) and logic.d(sp["valid_until"]) < s.today
        x["status_label"] = logic.SPEC_STATUSES[sp["status"]]
        out.append(x)
    return out


@route("GET", r"/api/specs/(\d+)")
def api_spec(con, user, body, q, h, sid):
    s = logic.Snap(con)
    sp = s.specs.get(sid)
    need(sp, "Спецификация не найдена")
    x = dict(sp)
    x["counterparty"] = s.cps.get(sp["counterparty_id"], {}).get("name")
    if sp["kind"] == "customer":
        x["docs"] = [dict(id=o["id"], number=o["number"], date=o["date"], status=logic.ORDER_STATUSES[o["eff_status"]],
                          amount=o["amount"], link=f"#/orders/{o['id']}") for o in s.orders.values() if o["spec_id"] == sid]
    else:
        x["docs"] = [dict(id=p["id"], number=p["number"], date=p["date"], status=logic.PO_STATUSES[p["eff_status"]],
                          amount=p["amount"], link=f"#/pos/{p['id']}") for p in s.pos.values() if p["spec_id"] == sid]
    x["history"] = _history(con, "spec", sid)
    return x


def _spec_vals(body):
    need(body.get("kind") in ("customer", "supplier"), "Укажите тип спецификации")
    need(body.get("counterparty_id"), "Укажите контрагента")
    need((body.get("number") or "").strip(), "Укажите номер")
    need(body.get("status", "draft") in logic.SPEC_STATUSES, "Неверный статус")
    v = dict(kind=body["kind"], counterparty_id=int(body["counterparty_id"]), number=body["number"].strip(),
             date=body.get("date") or None, valid_until=body.get("valid_until") or None,
             sign_deadline=body.get("sign_deadline") or None, status=body.get("status") or "draft",
             comment=body.get("comment") or "", signed_date=body.get("signed_date") or None,
             original_date=body.get("original_date") or None)
    if v["status"] == "signed" and not v["signed_date"]:
        v["signed_date"] = logic.get_today().isoformat()      # ставится автоматически при «Подписана»
    if v["original_date"] and v["signed_date"]:
        need(v["original_date"] >= v["signed_date"], "Дата получения оригинала не может быть раньше даты подписания")
    return v


@route("POST", "/api/specs")
def api_spec_create(con, user, body, q, h):
    v = _spec_vals(body)
    cur = con.execute("INSERT INTO specs(kind, counterparty_id, number, date, valid_until, sign_deadline, status, comment, signed_date, original_date)"
                      " VALUES(:kind,:counterparty_id,:number,:date,:valid_until,:sign_deadline,:status,:comment,:signed_date,:original_date)", v)
    log_history(con, user, "spec", cur.lastrowid, "status", "", logic.SPEC_STATUSES[v["status"]])
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/specs/(\d+)")
def api_spec_update(con, user, body, q, h, sid):
    old = row(con, "SELECT * FROM specs WHERE id=?", (sid,))
    need(old, "Спецификация не найдена")
    if old["status"] == "signed" and body.get("status") == "signed" and not body.get("signed_date"):
        body = dict(body, signed_date=old["signed_date"])
    v = _spec_vals(body)
    log_history(con, user, "spec", sid, "status", logic.SPEC_STATUSES[old["status"]], logic.SPEC_STATUSES[v["status"]])
    log_history(con, user, "spec", sid, "signed_date", old["signed_date"], v["signed_date"])
    log_history(con, user, "spec", sid, "original_date", old["original_date"], v["original_date"])
    con.execute("UPDATE specs SET kind=:kind, counterparty_id=:counterparty_id, number=:number, date=:date, valid_until=:valid_until,"
                " sign_deadline=:sign_deadline, status=:status, comment=:comment, signed_date=:signed_date,"
                " original_date=:original_date WHERE id=:id", dict(v, id=sid))
    con.commit()
    return {"ok": True}


# ---------- заявки ----------
def _order_out(s, o, full=False):
    x = {k: v for k, v in o.items() if k != "lines" or full}
    x["customer"] = s.cps.get(o["customer_id"], {}).get("name")
    x["contractor_id"] = o["contractor_eff"]
    x["contractor"] = s.cps.get(o["contractor_eff"], {}).get("name")
    x["curator"] = o.get("curator") or ""
    x["warehouse"] = s.warehouses.get(o["warehouse_id"], {}).get("name")
    x["manager"] = s.users.get(o["manager_id"], {}).get("name")
    sp = s.specs.get(o["spec_id"])
    x["spec"] = f"{sp['number']} ({logic.SPEC_STATUSES[sp['status']]})" if sp else None
    x["status_label"] = logic.ORDER_STATUSES[o["eff_status"]]
    x["overdue_ship"] = bool(o["active"] and o["desired_date"] and logic.d(o["desired_date"]) < s.today and o["total_remaining"] > 0)
    if full:
        for l in x["lines"]:
            p = s.products.get(l["product_id"], {})
            l["product"] = p.get("name")
            l["code"] = p.get("code")
            l["unit"] = p.get("unit")
            l["current_purchase"] = p.get("purchase_price")
            l["calc_price"] = round(l["purchase_price"] * (1 + (p.get("markup") or 0) / 100), 2)
            l["available"] = s.available_for(o["warehouse_id"], l["product_id"], exclude_line_id=l["id"])
        x["shipments"] = [_shipment_out(s, s.shipments[i]) for i in o["shipment_ids"]]
        x["payments"] = [dict(p, counterparty=x["customer"]) for p in s.payments
                         if p["target_type"] == "order" and p["target_id"] == o["id"]]
        x["expenses"] = [_expense_out(s, e) for e in s.expenses if e["order_id"] == o["id"]]
    return x


@route("GET", "/api/orders")
def api_orders(con, user, body, q, h):
    s = logic.Snap(con)
    return [_order_out(s, o) for o in sorted(s.orders.values(), key=lambda o: (o["date"], o["id"]), reverse=True)]


@route("GET", r"/api/orders/(\d+)")
def api_order(con, user, body, q, h, oid):
    s = logic.Snap(con)
    o = s.orders.get(oid)
    need(o, "Заявка не найдена")
    x = _order_out(s, o, full=True)
    x["history"] = _history(con, "order", oid)
    return x


def _set_order_status(con, user, oid, old, new):
    if old == new:
        return
    con.execute("UPDATE orders SET status=?, status_changed_at=? WHERE id=?", (new, now(), oid))
    log_history(con, user, "order", oid, "status", logic.ORDER_STATUSES.get(old, old), logic.ORDER_STATUSES[new])


def _save_order_lines(con, oid, lines):
    existing = {l["id"]: l for l in rows(con, "SELECT * FROM order_lines WHERE order_id=?", (oid,))}
    keep = set()
    for i, l in enumerate(lines):
        pid = int(l.get("product_id") or 0)
        need(pid, f"Строка {i + 1}: выберите позицию")
        qty = float(l.get("qty") or 0)
        need(qty > 0, f"Строка {i + 1}: количество должно быть больше нуля")
        prod = row(con, "SELECT * FROM products WHERE id=?", (pid,))
        need(prod, f"Строка {i + 1}: позиция не найдена")
        lid = int(l["id"]) if l.get("id") else None
        ex = existing.get(lid)
        if ex and ex["product_id"] == pid:
            pp = ex["purchase_price"]
        else:
            pp = prod["purchase_price"]
        sp = l.get("sale_price")
        sp = float(sp) if sp not in (None, "") else round(pp * (1 + (prod["markup"] or 0) / 100), 2)
        if ex:
            con.execute("UPDATE order_lines SET product_id=?, qty=?, purchase_price=?, sale_price=?, pos=? WHERE id=?",
                        (pid, qty, pp, sp, i, lid))
            keep.add(lid)
        else:
            con.execute("INSERT INTO order_lines(order_id, product_id, qty, purchase_price, sale_price, pos) VALUES(?,?,?,?,?,?)",
                        (oid, pid, qty, pp, sp, i))
    for lid in existing:
        if lid not in keep:
            con.execute("DELETE FROM order_lines WHERE id=?", (lid,))


def _order_header(body):
    need(body.get("customer_id"), "Укажите заказчика")
    need(body.get("warehouse_id"), "Укажите склад")
    need(body.get("date"), "Укажите дату")
    need((body.get("curator") or "").strip(), "Укажите фамилию куратора")
    return dict(date=body["date"], customer_id=int(body["customer_id"]), warehouse_id=int(body["warehouse_id"]),
                contractor_id=int(body.get("contractor_id") or body["customer_id"]), curator=body["curator"].strip(),
                desired_date=body.get("desired_date") or None, spec_id=int(body["spec_id"]) if body.get("spec_id") else None,
                comment=body.get("comment") or "", manager_id=int(body["manager_id"]) if body.get("manager_id") else None)


def _auto_advance(con, user, oid):
    o = row(con, "SELECT * FROM orders WHERE id=?", (oid,))
    if o["status"] == "cancelled":
        return
    rank = {k: i for i, k in enumerate(["new", "calc", "spec", "reserve"])}
    target = o["status"]
    has_lines = row(con, "SELECT 1 FROM order_lines WHERE order_id=? LIMIT 1", (oid,))
    if has_lines and rank.get(target, 9) < rank["calc"]:
        target = "calc"
    if o["spec_id"] and rank.get(target, 9) < rank["spec"]:
        target = "spec"
    _set_order_status(con, user, oid, o["status"], target)


@route("POST", "/api/orders")
def api_order_create(con, user, body, q, h):
    v = _order_header(body)
    st = db.get_settings(con)
    number = (body.get("number") or "").strip() or next_number(con, "orders", st["order_prefix"])
    need(not row(con, "SELECT 1 FROM orders WHERE number=?", (number,)), "Заявка с таким номером уже есть")
    v.update(number=number, status="new", status_changed_at=now(), created_at=now())
    v["manager_id"] = v["manager_id"] or user["id"]
    cur = con.execute("INSERT INTO orders(number, date, customer_id, contractor_id, curator, warehouse_id, desired_date, spec_id, comment, manager_id, status, status_changed_at, created_at)"
                      " VALUES(:number,:date,:customer_id,:contractor_id,:curator,:warehouse_id,:desired_date,:spec_id,:comment,:manager_id,:status,:status_changed_at,:created_at)", v)
    oid = cur.lastrowid
    log_history(con, user, "order", oid, "status", "", "Новая")
    log_history(con, user, "order", oid, "curator", "", v["curator"])
    _save_order_lines(con, oid, body.get("lines") or [])
    _auto_advance(con, user, oid)
    con.commit()
    return {"id": oid}


@route("PUT", r"/api/orders/(\d+)")
def api_order_update(con, user, body, q, h, oid):
    old = row(con, "SELECT * FROM orders WHERE id=?", (oid,))
    need(old, "Заявка не найдена")
    v = _order_header(body)
    number = (body.get("number") or old["number"]).strip()
    need(not row(con, "SELECT 1 FROM orders WHERE number=? AND id<>?", (number, oid)), "Заявка с таким номером уже есть")
    if old["spec_id"] != v["spec_id"]:
        log_history(con, user, "order", oid, "spec_id", old["spec_id"], v["spec_id"])
    log_history(con, user, "order", oid, "curator", old["curator"] or "", v["curator"])
    if (old["contractor_id"] or old["customer_id"]) != v["contractor_id"]:
        names = {r["id"]: r["name"] for r in rows(con, "SELECT id, name FROM counterparties")}
        log_history(con, user, "order", oid, "contractor", names.get(old["contractor_id"] or old["customer_id"]), names.get(v["contractor_id"]))
    con.execute("UPDATE orders SET number=:number, date=:date, customer_id=:customer_id, contractor_id=:contractor_id, curator=:curator, warehouse_id=:warehouse_id,"
                " desired_date=:desired_date, spec_id=:spec_id, comment=:comment, manager_id=:manager_id WHERE id=:id",
                dict(v, number=number, id=oid))
    if "lines" in body:
        _save_order_lines(con, oid, body["lines"])
    _auto_advance(con, user, oid)
    con.commit()
    return {"ok": True}


@route("POST", r"/api/orders/(\d+)/status")
def api_order_status(con, user, body, q, h, oid):
    o = row(con, "SELECT * FROM orders WHERE id=?", (oid,))
    need(o, "Заявка не найдена")
    st = body.get("status")
    need(st in logic.ORDER_MANUAL, "Этот статус выставляется автоматически по отгрузкам и оплатам")
    _set_order_status(con, user, oid, o["status"], st)
    if st == "cancelled":
        con.execute("UPDATE order_lines SET reserved_qty=0 WHERE order_id=?", (oid,))
    con.commit()
    return {"ok": True}


@route("POST", r"/api/orders/(\d+)/reserve")
def api_order_reserve(con, user, body, q, h, oid):
    s = logic.Snap(con)
    o = s.orders.get(oid)
    need(o, "Заявка не найдена")
    need(o["eff_status"] != "cancelled", "Заявка отменена")
    mode = body.get("mode", "all")
    req = {int(k): float(v or 0) for k, v in (body.get("lines") or {}).items()}
    warnings = []
    total = 0.0
    for l in o["lines"]:
        if mode == "clear":
            want = 0.0
        elif mode == "lines":
            if l["id"] not in req:
                continue
            want = max(0.0, min(req[l["id"]], l["remaining"]))
        else:
            want = l["remaining"]
        avail = max(0.0, s.available_for(o["warehouse_id"], l["product_id"], exclude_line_id=l["id"]))
        got = min(want, avail)
        if got < want - logic.EPS:
            p = s.products[l["product_id"]]
            warnings.append(f"{p['name']}: не хватает свободного остатка {logic.qty(want - got)} {p['unit']} — позиция попадёт в дефицит")
        con.execute("UPDATE order_lines SET reserved_qty=? WHERE id=?", (l["shipped"] + got, l["id"]))
        total += got
        # резерв других строк той же позиции учитывается сразу
        l["reserved_eff"] = got
    if total > logic.EPS and not o["spec_ok"]:
        warnings.append("Нет подписанной спецификации на момент резерва")
    if total > logic.EPS and o["status"] in ("new", "calc", "spec"):
        _set_order_status(con, user, oid, o["status"], "reserve")
    log_history(con, user, "order", oid, "reserve", logic.qty(o["total_reserved"]), logic.qty(total))
    con.commit()
    return {"ok": True, "warnings": warnings}


@route("POST", r"/api/orders/(\d+)/reprice")
def api_order_reprice(con, user, body, q, h, oid):
    for l in rows(con, "SELECT ol.id, p.purchase_price, p.markup FROM order_lines ol JOIN products p ON p.id=ol.product_id WHERE ol.order_id=?", (oid,)):
        sale = round(l["purchase_price"] * (1 + (l["markup"] or 0) / 100), 2)
        if body.get("keep_sale"):
            con.execute("UPDATE order_lines SET purchase_price=? WHERE id=?", (l["purchase_price"], l["id"]))
        else:
            con.execute("UPDATE order_lines SET purchase_price=?, sale_price=? WHERE id=?", (l["purchase_price"], sale, l["id"]))
    log_history(con, user, "order", oid, "reprice", "", "Пересчёт по текущим ценам закупа")
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/orders/(\d+)")
def api_order_delete(con, user, body, q, h, oid):
    need(not row(con, "SELECT 1 FROM shipments WHERE order_id=?", (oid,)), "По заявке есть отгрузки — удалить нельзя, используйте «Отменена»")
    con.execute("DELETE FROM order_lines WHERE order_id=?", (oid,))
    con.execute("DELETE FROM orders WHERE id=?", (oid,))
    con.commit()
    return {"ok": True}


# ---------- заказы поставщикам ----------
def _po_out(s, p, full=False):
    x = {k: v for k, v in p.items() if k != "lines" or full}
    x["supplier"] = s.cps.get(p["supplier_id"], {}).get("name")
    x["warehouse"] = s.warehouses.get(p["warehouse_id"], {}).get("name")
    sp = s.specs.get(p["spec_id"])
    x["spec"] = f"{sp['number']} ({logic.SPEC_STATUSES[sp['status']]})" if sp else None
    x["status_label"] = logic.PO_STATUSES[p["eff_status"]]
    if full:
        for l in x["lines"]:
            pr = s.products.get(l["product_id"], {})
            l["product"], l["code"], l["unit"] = pr.get("name"), pr.get("code"), pr.get("unit")
            l["current_purchase"] = pr.get("purchase_price")
        x["receipts"] = [_receipt_out(s, s.receipts[i]) for i in p["receipt_ids"]]
        x["ledger"] = [_sup_item_out(s, i) for i in s.supplier_items if i.get("po_id") == p["id"]]
    return x


@route("GET", "/api/pos")
def api_pos(con, user, body, q, h):
    s = logic.Snap(con)
    return [_po_out(s, p) for p in sorted(s.pos.values(), key=lambda p: (p["date"], p["id"]), reverse=True)]


@route("GET", r"/api/pos/(\d+)")
def api_po(con, user, body, q, h, pid):
    s = logic.Snap(con)
    p = s.pos.get(pid)
    need(p, "Заказ не найден")
    x = _po_out(s, p, full=True)
    x["history"] = _history(con, "po", pid)
    return x


def _po_header(body):
    need(body.get("supplier_id"), "Укажите поставщика")
    need(body.get("warehouse_id"), "Укажите склад")
    need(body.get("date"), "Укажите дату")
    return dict(date=body["date"], supplier_id=int(body["supplier_id"]), warehouse_id=int(body["warehouse_id"]),
                expected_date=body.get("expected_date") or None, prepay_date=body.get("prepay_date") or None,
                prepay_amount=float(body.get("prepay_amount") or 0),
                spec_id=int(body["spec_id"]) if body.get("spec_id") else None, comment=body.get("comment") or "")


def _save_po_lines(con, pid, lines):
    con.execute("DELETE FROM po_lines WHERE po_id=?", (pid,))
    for i, l in enumerate(lines):
        prod_id = int(l.get("product_id") or 0)
        need(prod_id, f"Строка {i + 1}: выберите позицию")
        qty = float(l.get("qty") or 0)
        need(qty > 0, f"Строка {i + 1}: количество должно быть больше нуля")
        price = l.get("price")
        if price in (None, ""):
            price = row(con, "SELECT purchase_price FROM products WHERE id=?", (prod_id,))["purchase_price"]
        con.execute("INSERT INTO po_lines(po_id, product_id, qty, price, pos) VALUES(?,?,?,?,?)", (pid, prod_id, qty, float(price), i))


@route("POST", "/api/pos")
def api_po_create(con, user, body, q, h):
    v = _po_header(body)
    st = db.get_settings(con)
    number = (body.get("number") or "").strip() or next_number(con, "purchase_orders", st["po_prefix"])
    need(not row(con, "SELECT 1 FROM purchase_orders WHERE number=?", (number,)), "Заказ с таким номером уже есть")
    v.update(number=number, status="draft", status_changed_at=now(), created_at=now(), manager_id=user["id"])
    cur = con.execute("INSERT INTO purchase_orders(number, date, supplier_id, warehouse_id, expected_date, prepay_date, prepay_amount, spec_id, comment, status, status_changed_at, created_at, manager_id)"
                      " VALUES(:number,:date,:supplier_id,:warehouse_id,:expected_date,:prepay_date,:prepay_amount,:spec_id,:comment,:status,:status_changed_at,:created_at,:manager_id)", v)
    pid = cur.lastrowid
    log_history(con, user, "po", pid, "status", "", "Черновик")
    _save_po_lines(con, pid, body.get("lines") or [])
    con.commit()
    return {"id": pid}


@route("PUT", r"/api/pos/(\d+)")
def api_po_update(con, user, body, q, h, pid):
    old = row(con, "SELECT * FROM purchase_orders WHERE id=?", (pid,))
    need(old, "Заказ не найден")
    v = _po_header(body)
    number = (body.get("number") or old["number"]).strip()
    need(not row(con, "SELECT 1 FROM purchase_orders WHERE number=? AND id<>?", (number, pid)), "Заказ с таким номером уже есть")
    log_history(con, user, "po", pid, "expected_date", old["expected_date"], v["expected_date"])
    con.execute("UPDATE purchase_orders SET number=:number, date=:date, supplier_id=:supplier_id, warehouse_id=:warehouse_id,"
                " expected_date=:expected_date, prepay_date=:prepay_date, prepay_amount=:prepay_amount, spec_id=:spec_id, comment=:comment WHERE id=:id",
                dict(v, number=number, id=pid))
    if "lines" in body:
        _save_po_lines(con, pid, body["lines"])
    if v["spec_id"] and old["status"] == "draft":
        con.execute("UPDATE purchase_orders SET status='spec', status_changed_at=? WHERE id=?", (now(), pid))
        log_history(con, user, "po", pid, "status", "Черновик", "На спецификации")
    con.commit()
    return {"ok": True}


@route("POST", r"/api/pos/(\d+)/status")
def api_po_status(con, user, body, q, h, pid):
    p = row(con, "SELECT * FROM purchase_orders WHERE id=?", (pid,))
    need(p, "Заказ не найден")
    st = body.get("status")
    need(st in logic.PO_MANUAL, "Этот статус выставляется автоматически по приходам")
    if st != p["status"]:
        con.execute("UPDATE purchase_orders SET status=?, status_changed_at=? WHERE id=?", (st, now(), pid))
        log_history(con, user, "po", pid, "status", logic.PO_STATUSES[p["status"]], logic.PO_STATUSES[st])
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/pos/(\d+)")
def api_po_delete(con, user, body, q, h, pid):
    need(not row(con, "SELECT 1 FROM receipts WHERE po_id=?", (pid,)), "По заказу есть приходы — удалить нельзя, используйте «Отменён»")
    con.execute("DELETE FROM po_lines WHERE po_id=?", (pid,))
    con.execute("DELETE FROM purchase_orders WHERE id=?", (pid,))
    con.commit()
    return {"ok": True}


# ---------- отгрузки / приходы ----------
def _shipment_out(s, sh):
    x = {k: v for k, v in sh.items()}
    x["counterparty"] = s.cps.get(sh["counterparty_id"], {}).get("name")
    x["contractor"] = s.cps.get(sh.get("contractor_id"), {}).get("name")
    x["docs_label"] = "все" if sh["docs_complete"] else ", ".join(sh["docs_missing"])
    x["warehouse"] = s.warehouses.get(sh["warehouse_id"], {}).get("name")
    o = s.orders.get(sh["order_id"])
    x["order_number"] = o["number"] if o else None
    x["lines"] = [dict(l, product=s.products.get(l["product_id"], {}).get("name"),
                       unit=s.products.get(l["product_id"], {}).get("unit")) for l in sh["lines"]]
    return x


def _receipt_out(s, r):
    x = {k: v for k, v in r.items()}
    x["counterparty"] = s.cps.get(r["counterparty_id"], {}).get("name")
    x["warehouse"] = s.warehouses.get(r["warehouse_id"], {}).get("name")
    p = s.pos.get(r["po_id"])
    x["po_number"] = p["number"] if p else None
    x["lines"] = [dict(l, product=s.products.get(l["product_id"], {}).get("name"),
                       unit=s.products.get(l["product_id"], {}).get("unit"),
                       current_purchase=s.products.get(l["product_id"], {}).get("purchase_price")) for l in r["lines"]]
    return x


@route("GET", "/api/shipments")
def api_shipments(con, user, body, q, h):
    s = logic.Snap(con)
    return [_shipment_out(s, x) for x in sorted(s.shipments.values(), key=lambda x: (x["doc_date"], x["id"]), reverse=True)]


@route("GET", r"/api/shipments/(\d+)")
def api_shipment(con, user, body, q, h, sid):
    s = logic.Snap(con)
    need(sid in s.shipments, "Отгрузка не найдена")
    x = _shipment_out(s, s.shipments[sid])
    x["candidates"] = [dict(id=o["id"], number=o["number"], date=o["date"], remaining=o["total_remaining"])
                       for o in s.orders.values() if o["customer_id"] == x["counterparty_id"] and o["eff_status"] != "cancelled"]
    x["history"] = _history(con, "shipment", sid)
    x["has_payments"] = any(p["target_type"] == "shipment" and p["target_id"] == sid for p in s.payments)
    return x


@route("POST", r"/api/shipments/(\d+)/link")
def api_shipment_link(con, user, body, q, h, sid):
    oid = int(body["order_id"]) if body.get("order_id") else None
    con.execute("UPDATE shipments SET order_id=? WHERE id=?", (oid, sid))
    log_history(con, user, "shipment", sid, "order_id", "", oid)
    con.commit()
    return {"ok": True}


@route("GET", "/api/receipts")
def api_receipts(con, user, body, q, h):
    s = logic.Snap(con)
    return [_receipt_out(s, x) for x in sorted(s.receipts.values(), key=lambda x: (x["doc_date"], x["id"]), reverse=True)]


@route("GET", r"/api/receipts/(\d+)")
def api_receipt(con, user, body, q, h, rid):
    s = logic.Snap(con)
    need(rid in s.receipts, "Приход не найден")
    x = _receipt_out(s, s.receipts[rid])
    x["candidates"] = [dict(id=p["id"], number=p["number"], date=p["date"], remaining=p["total_remaining"])
                       for p in s.pos.values() if p["supplier_id"] == x["counterparty_id"] and p["eff_status"] != "cancelled"]
    x["history"] = _history(con, "receipt", rid)
    x["has_payments"] = any(p["target_type"] == "receipt" and p["target_id"] == rid for p in s.payments)
    return x


@route("POST", r"/api/receipts/(\d+)/link")
def api_receipt_link(con, user, body, q, h, rid):
    pid = int(body["po_id"]) if body.get("po_id") else None
    con.execute("UPDATE receipts SET po_id=? WHERE id=?", (pid, rid))
    log_history(con, user, "receipt", rid, "po_id", "", pid)
    con.commit()
    return {"ok": True}


@route("POST", r"/api/receipts/(\d+)/update-prices", perm="prices")
def api_receipt_prices(con, user, body, q, h, rid):
    n = 0
    for l in rows(con, "SELECT * FROM receipt_lines WHERE receipt_id=?", (rid,)):
        if body.get("line_ids") and l["id"] not in body["line_ids"]:
            continue
        p = row(con, "SELECT * FROM products WHERE id=?", (l["product_id"],))
        if l["price"] and abs(p["purchase_price"] - l["price"]) > 0.001:
            log_history(con, user, "product", p["id"], "purchase_price", p["purchase_price"], l["price"])
            con.execute("UPDATE products SET purchase_price=? WHERE id=?", (l["price"], p["id"]))
            n += 1
    con.commit()
    return {"updated": n}


# ---------- ручной ввод отгрузок и приходов (ТЗ §3а) ----------
def _pair(body, key, label, required=False):
    no, dt = (body.get(key + "_no") or "").strip(), body.get(key + "_date") or None
    if required:
        need(no and dt, f"Укажите номер и дату {label}")
    need(bool(no) == bool(dt), f"{label[0].upper() + label[1:]}: номер и дата заполняются вместе")
    return no, dt


def _doc_lines(body, what):
    lines = body.get("lines") or []
    need(lines, f"Добавьте позиции {what}")
    out = []
    for i, l in enumerate(lines):
        pid = int(l.get("product_id") or 0)
        need(pid, f"Строка {i + 1}: выберите позицию")
        q = float(l.get("qty") or 0)
        need(q > 0, f"Строка {i + 1}: количество должно быть больше нуля")
        price = l.get("price")
        out.append(dict(product_id=pid, qty=q, price=None if price in (None, "") else float(price)))
    return out


def _shipment_vals(con, body, sid=None):
    s = logic.Snap(con)
    oid = int(body.get("order_id") or 0)
    need(oid, "Укажите заявку")
    o = s.orders.get(oid)
    need(o, "Заявка не найдена")
    need(o["eff_status"] != "cancelled", "Заявка отменена — отгрузка невозможна")
    doc_date = body.get("doc_date") or s.today.isoformat()
    wh = int(body.get("warehouse_id") or o["warehouse_id"])
    need(wh in s.warehouses, "Склад не найден")
    proxy = _pair(body, "proxy", "доверенности", required=True)
    ttn = _pair(body, "ttn", "ТТН", required=True)
    need(ttn[1] >= doc_date, "Дата ТТН не может быть раньше даты отгрузки")
    invoice = _pair(body, "invoice", "накладной")
    esf = _pair(body, "esf", "ЭСФ")
    own = {}
    if sid and sid in s.shipments:
        for l in s.shipments[sid]["lines"]:
            own[l["product_id"]] = own.get(l["product_id"], 0) + l["qty"]
    lines, want, warnings = _doc_lines(body, "отгрузки"), {}, []
    for l in lines:
        ols = [x for x in o["lines"] if x["product_id"] == l["product_id"]]
        prod = s.products.get(l["product_id"])
        need(prod, "Позиция не найдена")
        need(ols, f"{prod['name']}: этой позиции нет в заявке {o['number']}")
        if l["price"] is None:
            l["price"] = ols[0]["sale_price"]
        want[l["product_id"]] = want.get(l["product_id"], 0) + l["qty"]
    for pid, q in want.items():
        prod = s.products[pid]
        rem = sum(x["remaining"] for x in o["lines"] if x["product_id"] == pid) + own.get(pid, 0)
        need(q <= rem + logic.EPS, f"{prod['name']}: к отгрузке по заявке осталось {logic.qty(rem)} {prod['unit']}, указано {logic.qty(q)}")
        have = s.on_hand.get((wh, pid), 0) + (own.get(pid, 0) if sid and s.shipments[sid]["warehouse_id"] == wh else 0)
        if have < q - logic.EPS:
            warnings.append(f"{prod['name']}: на складе «{s.warehouses[wh]['name']}» в наличии {logic.qty(have)} {prod['unit']}, "
                            f"отгружается {logic.qty(q)} — остаток уйдёт в минус")
    head = dict(doc_date=doc_date, counterparty_id=o["customer_id"], warehouse_id=wh, order_id=oid, order_key=o["number"],
                proxy_no=proxy[0], proxy_date=proxy[1], ttn_no=ttn[0], ttn_date=ttn[1], invoice_no=invoice[0],
                invoice_date=invoice[1], esf_no=esf[0], esf_date=esf[1], comment=body.get("comment") or "")
    return head, lines, warnings, o


def _save_lines(con, table, fk, doc_id, lines, with_cost=False):
    con.execute(f"DELETE FROM {table} WHERE {fk}=?", (doc_id,))
    for l in lines:
        price = l["price"] or 0
        if with_cost:
            con.execute(f"INSERT INTO {table}({fk}, product_id, qty, price, amount, cost) VALUES(?,?,?,?,?,NULL)",
                        (doc_id, l["product_id"], l["qty"], price, round(price * l["qty"], 2)))
        else:
            con.execute(f"INSERT INTO {table}({fk}, product_id, qty, price, amount) VALUES(?,?,?,?,?)",
                        (doc_id, l["product_id"], l["qty"], price, round(price * l["qty"], 2)))


def _lines_text(con, lines):
    names = {r["id"]: r["name"] for r in rows(con, "SELECT id, name FROM products")}
    return "; ".join(f"{names.get(l['product_id'])} {logic.qty(l['qty'])}" for l in lines)


@route("POST", "/api/shipments")
def api_shipment_create(con, user, body, q, h):
    head, lines, warnings, o = _shipment_vals(con, body)
    st = db.get_settings(con)
    no = (body.get("doc_no") or "").strip() or next_number(con, "shipments", st["shipment_prefix"], "doc_no", only_prefix=True)
    need(not row(con, "SELECT 1 FROM shipments WHERE doc_no=? AND doc_date=?", (no, head["doc_date"])),
         "Отгрузка с таким номером и датой уже есть")
    head.update(doc_no=no, source="manual", created_by=user["id"], created_at=now_ts(), imported_at=None)
    cols = ", ".join(head)
    cur = con.execute(f"INSERT INTO shipments({cols}) VALUES({', '.join(':' + k for k in head)})", head)
    sid = cur.lastrowid
    _save_lines(con, "shipment_lines", "shipment_id", sid, lines, with_cost=True)
    log_history(con, user, "shipment", sid, "created", "", f"Отгрузка {no} от {logic.fmt(head['doc_date'])}: {_lines_text(con, lines)}")
    log_history(con, user, "order", o["id"], "shipment", "", f"Отгрузка {no}: {_lines_text(con, lines)}")
    con.commit()
    return {"id": sid, "doc_no": no, "warnings": warnings}


@route("PUT", r"/api/shipments/(\d+)")
def api_shipment_update(con, user, body, q, h, sid):
    old = row(con, "SELECT * FROM shipments WHERE id=?", (sid,))
    need(old, "Отгрузка не найдена")
    need(old["source"] == "manual", "Отгрузку из 1С изменяют в 1С; здесь можно внести документы и привязку к заявке")
    head, lines, warnings, o = _shipment_vals(con, body, sid)
    no = (body.get("doc_no") or old["doc_no"]).strip()
    need(not row(con, "SELECT 1 FROM shipments WHERE doc_no=? AND doc_date=? AND id<>?", (no, head["doc_date"], sid)),
         "Отгрузка с таким номером и датой уже есть")
    head["doc_no"] = no
    for k in ("doc_no", "doc_date", "warehouse_id", "order_id", "proxy_no", "proxy_date", "ttn_no", "ttn_date",
              "invoice_no", "invoice_date", "esf_no", "esf_date"):
        log_history(con, user, "shipment", sid, k, old[k], head[k])
    old_lines = rows(con, "SELECT * FROM shipment_lines WHERE shipment_id=?", (sid,))
    log_history(con, user, "shipment", sid, "lines", _lines_text(con, old_lines), _lines_text(con, lines))
    con.execute(f"UPDATE shipments SET {', '.join(k + '=:' + k for k in head)} WHERE id=:id", dict(head, id=sid))
    _save_lines(con, "shipment_lines", "shipment_id", sid, lines, with_cost=True)
    con.commit()
    return {"ok": True, "warnings": warnings}


@route("DELETE", r"/api/shipments/(\d+)")
def api_shipment_delete(con, user, body, q, h, sid):
    old = row(con, "SELECT * FROM shipments WHERE id=?", (sid,))
    need(old, "Отгрузка не найдена")
    need(old["source"] == "manual", "Отгрузку из 1С удаляют в 1С")
    need(not row(con, "SELECT 1 FROM payments WHERE target_type='shipment' AND target_id=?", (sid,)),
         "К отгрузке привязана оплата — удалить нельзя")
    lines = rows(con, "SELECT * FROM shipment_lines WHERE shipment_id=?", (sid,))
    log_history(con, user, "shipment", sid, "deleted", f"Отгрузка {old['doc_no']}: {_lines_text(con, lines)}", "удалена")
    if old["order_id"]:
        log_history(con, user, "order", old["order_id"], "shipment", f"Отгрузка {old['doc_no']}", "удалена")
    con.execute("DELETE FROM shipment_lines WHERE shipment_id=?", (sid,))
    con.execute("DELETE FROM shipments WHERE id=?", (sid,))
    con.commit()
    return {"ok": True}


@route("PUT", r"/api/shipments/(\d+)/docs")
def api_shipment_docs(con, user, body, q, h, sid):
    old = row(con, "SELECT * FROM shipments WHERE id=?", (sid,))
    need(old, "Отгрузка не найдена")
    vals = {}
    for key, label in (("proxy", "доверенности"), ("ttn", "ТТН"), ("invoice", "накладной"), ("esf", "ЭСФ")):
        if key + "_no" not in body and key + "_date" not in body:
            continue
        no, dt = _pair(body, key, label, required=old["source"] == "manual" and key in ("proxy", "ttn"))
        vals[key + "_no"], vals[key + "_date"] = no, dt
    if vals.get("ttn_date"):
        need(vals["ttn_date"] >= old["doc_date"], "Дата ТТН не может быть раньше даты отгрузки")
    for k, v in vals.items():
        log_history(con, user, "shipment", sid, k, old[k], v)
    if vals:
        con.execute(f"UPDATE shipments SET {', '.join(k + '=?' for k in vals)} WHERE id=?", (*vals.values(), sid))
    con.commit()
    return {"ok": True}


def _receipt_vals(con, body):
    s = logic.Snap(con)
    po_id = int(body.get("po_id") or 0) or None
    po = s.pos.get(po_id) if po_id else None
    need(not po_id or po, "Заказ поставщику не найден")
    supplier = int(body.get("counterparty_id") or (po["supplier_id"] if po else 0))
    need(supplier, "Укажите поставщика")
    wh = int(body.get("warehouse_id") or (po["warehouse_id"] if po else 0))
    need(wh in s.warehouses, "Укажите склад прихода")
    lines = _doc_lines(body, "прихода")
    for l in lines:
        prod = s.products.get(l["product_id"])
        need(prod, "Позиция не найдена")
        if l["price"] is None:
            pl = next((x for x in (po["lines"] if po else []) if x["product_id"] == l["product_id"]), None)
            l["price"] = pl["price"] if pl else prod["purchase_price"]
    diffs = [dict(product_id=l["product_id"], product=s.products[l["product_id"]]["name"], price=l["price"],
                  purchase_price=s.products[l["product_id"]]["purchase_price"]) for l in lines
             if l["price"] and abs(l["price"] - s.products[l["product_id"]]["purchase_price"]) > 0.001]
    head = dict(doc_date=body.get("doc_date") or s.today.isoformat(), counterparty_id=supplier, warehouse_id=wh,
                po_id=po_id, po_key=po["number"] if po else "", comment=body.get("comment") or "")
    return head, lines, diffs


@route("POST", "/api/receipts")
def api_receipt_create(con, user, body, q, h):
    head, lines, diffs = _receipt_vals(con, body)
    st = db.get_settings(con)
    no = (body.get("doc_no") or "").strip() or next_number(con, "receipts", st["receipt_prefix"], "doc_no", only_prefix=True)
    need(not row(con, "SELECT 1 FROM receipts WHERE doc_no=? AND doc_date=?", (no, head["doc_date"])),
         "Приход с таким номером и датой уже есть")
    head.update(doc_no=no, source="manual", created_by=user["id"], created_at=now_ts(), imported_at=None)
    cur = con.execute(f"INSERT INTO receipts({', '.join(head)}) VALUES({', '.join(':' + k for k in head)})", head)
    rid = cur.lastrowid
    _save_lines(con, "receipt_lines", "receipt_id", rid, lines)
    log_history(con, user, "receipt", rid, "created", "", f"Приход {no} от {logic.fmt(head['doc_date'])}: {_lines_text(con, lines)}")
    if head["po_id"]:
        log_history(con, user, "po", head["po_id"], "receipt", "", f"Приход {no}: {_lines_text(con, lines)}")
    covered = logic.auto_cover(con, user["id"], [head["warehouse_id"]])
    con.commit()
    return {"id": rid, "doc_no": no, "price_diffs": diffs, "auto_reserved": covered}


@route("PUT", r"/api/receipts/(\d+)")
def api_receipt_update(con, user, body, q, h, rid):
    old = row(con, "SELECT * FROM receipts WHERE id=?", (rid,))
    need(old, "Приход не найден")
    need(old["source"] == "manual", "Поступление из 1С изменяют в 1С; здесь можно изменить привязку к заказу")
    head, lines, diffs = _receipt_vals(con, body)
    no = (body.get("doc_no") or old["doc_no"]).strip()
    need(not row(con, "SELECT 1 FROM receipts WHERE doc_no=? AND doc_date=? AND id<>?", (no, head["doc_date"], rid)),
         "Приход с таким номером и датой уже есть")
    head["doc_no"] = no
    for k in ("doc_no", "doc_date", "counterparty_id", "warehouse_id", "po_id"):
        log_history(con, user, "receipt", rid, k, old[k], head[k])
    old_lines = rows(con, "SELECT * FROM receipt_lines WHERE receipt_id=?", (rid,))
    log_history(con, user, "receipt", rid, "lines", _lines_text(con, old_lines), _lines_text(con, lines))
    con.execute(f"UPDATE receipts SET {', '.join(k + '=:' + k for k in head)} WHERE id=:id", dict(head, id=rid))
    _save_lines(con, "receipt_lines", "receipt_id", rid, lines)
    covered = logic.auto_cover(con, user["id"], [head["warehouse_id"]])
    con.commit()
    return {"ok": True, "price_diffs": diffs, "auto_reserved": covered}


@route("DELETE", r"/api/receipts/(\d+)")
def api_receipt_delete(con, user, body, q, h, rid):
    old = row(con, "SELECT * FROM receipts WHERE id=?", (rid,))
    need(old, "Приход не найден")
    need(old["source"] == "manual", "Поступление из 1С удаляют в 1С")
    need(not row(con, "SELECT 1 FROM payments WHERE target_type='receipt' AND target_id=?", (rid,)),
         "К приходу привязана оплата — удалить нельзя")
    lines = rows(con, "SELECT * FROM receipt_lines WHERE receipt_id=?", (rid,))
    log_history(con, user, "receipt", rid, "deleted", f"Приход {old['doc_no']}: {_lines_text(con, lines)}", "удалён")
    con.execute("DELETE FROM receipt_lines WHERE receipt_id=?", (rid,))
    con.execute("DELETE FROM receipts WHERE id=?", (rid,))
    con.commit()
    return {"ok": True}


# ---------- перемещения между складами (ТЗ §6) ----------
def _transfer_out(s, t, full=False):
    x = {k: v for k, v in t.items() if k != "lines" or full}
    x["from_name"] = s.warehouses.get(t["from_wh"], {}).get("name")
    x["to_name"] = s.warehouses.get(t["to_wh"], {}).get("name")
    o = s.orders.get(t["order_id"])
    x["order_number"] = o["number"] if o else None
    x["author"] = s.users.get(t["created_by"], {}).get("name")
    if full:
        x["lines"] = [dict(l, product=s.products.get(l["product_id"], {}).get("name"),
                           unit=s.products.get(l["product_id"], {}).get("unit"),
                           available=s.on_hand.get((t["from_wh"], l["product_id"]), 0)) for l in t["lines"]]
    return x


def _transfer_head(body, s):
    f, t = int(body.get("from_wh") or 0), int(body.get("to_wh") or 0)
    need(f in s.warehouses, "Укажите склад-отправитель")
    need(t in s.warehouses, "Укажите склад-получатель")
    need(f != t, "Склад-отправитель и склад-получатель должны различаться")
    cost = float(body.get("delivery_cost") or 0)
    need(cost >= 0, "Стоимость доставки не может быть отрицательной")
    ttn = _pair(body, "ttn", "ТТН")
    oid = int(body.get("order_id") or 0) or None
    need(not oid or oid in s.orders, "Заявка не найдена")
    return dict(date=body.get("date") or s.today.isoformat(), from_wh=f, to_wh=t, delivery_cost=cost,
                ttn_no=ttn[0], ttn_date=ttn[1], order_id=oid, comment=body.get("comment") or "")


def _transfer_warnings(s, head, lines, own=None):
    out = []
    want = {}
    for l in lines:
        want[l["product_id"]] = want.get(l["product_id"], 0) + l["qty"]
    for pid, q in want.items():
        have = s.on_hand.get((head["from_wh"], pid), 0) + (own or {}).get(pid, 0)
        if have < q - logic.EPS:
            p = s.products[pid]
            out.append(f"{p['name']}: на складе-отправителе в наличии {logic.qty(have)} {p['unit']}, перемещается {logic.qty(q)}")
    return out


@route("GET", "/api/transfers")
def api_transfers(con, user, body, q, h):
    s = logic.Snap(con)
    return [_transfer_out(s, t) for t in sorted(s.transfers.values(), key=lambda t: (t["date"], t["id"]), reverse=True)]


@route("GET", r"/api/transfers/(\d+)")
def api_transfer(con, user, body, q, h, tid):
    s = logic.Snap(con)
    need(tid in s.transfers, "Перемещение не найдено")
    x = _transfer_out(s, s.transfers[tid], full=True)
    x["history"] = _history(con, "transfer", tid)
    return x


@route("POST", "/api/transfers")
def api_transfer_create(con, user, body, q, h):
    s = logic.Snap(con)
    head = _transfer_head(body, s)
    lines = _doc_lines(body, "перемещения")
    for l in lines:
        need(l["product_id"] in s.products, "Позиция не найдена")
    st = db.get_settings(con)
    number = (body.get("number") or "").strip() or next_number(con, "transfers", st["transfer_prefix"])
    need(not row(con, "SELECT 1 FROM transfers WHERE number=?", (number,)), "Перемещение с таким номером уже есть")
    head.update(number=number, status="transit", created_by=user["id"], created_at=now_ts())
    cur = con.execute(f"INSERT INTO transfers({', '.join(head)}) VALUES({', '.join(':' + k for k in head)})", head)
    tid = cur.lastrowid
    for l in lines:
        con.execute("INSERT INTO transfer_lines(transfer_id, product_id, qty) VALUES(?,?,?)", (tid, l["product_id"], l["qty"]))
    log_history(con, user, "transfer", tid, "status", "", f"В пути: {_lines_text(con, lines)}")
    warnings = _transfer_warnings(s, head, lines)
    con.commit()
    return {"id": tid, "number": number, "warnings": warnings}


@route("PUT", r"/api/transfers/(\d+)")
def api_transfer_update(con, user, body, q, h, tid):
    s = logic.Snap(con)
    old = s.transfers.get(tid)
    need(old, "Перемещение не найдено")
    need(old["status"] != "cancelled", "Перемещение отменено — изменить нельзя")
    if old["status"] == "received":
        # после приёмки меняются только стоимость доставки, ТТН, заявка и комментарий
        body = dict(body, from_wh=old["from_wh"], to_wh=old["to_wh"], date=old["date"])
    head = _transfer_head(body, s)
    if old["status"] == "received":
        head = {k: head[k] for k in ("delivery_cost", "ttn_no", "ttn_date", "order_id", "comment")}
    for k, v in head.items():
        log_history(con, user, "transfer", tid, k, old[k], v)
    con.execute(f"UPDATE transfers SET {', '.join(k + '=:' + k for k in head)} WHERE id=:id", dict(head, id=tid))
    warnings = []
    if old["status"] == "transit" and "lines" in body:
        lines = _doc_lines(body, "перемещения")
        log_history(con, user, "transfer", tid, "lines", _lines_text(con, old["lines"]), _lines_text(con, lines))
        con.execute("DELETE FROM transfer_lines WHERE transfer_id=?", (tid,))
        for l in lines:
            con.execute("INSERT INTO transfer_lines(transfer_id, product_id, qty) VALUES(?,?,?)", (tid, l["product_id"], l["qty"]))
        own = {}
        for l in old["lines"]:
            own[l["product_id"]] = own.get(l["product_id"], 0) + l["qty"]
        warnings = _transfer_warnings(s, dict(old, **head), lines, own if head.get("from_wh") == old["from_wh"] else None)
    con.commit()
    return {"ok": True, "warnings": warnings}


@route("POST", r"/api/transfers/(\d+)/receive")
def api_transfer_receive(con, user, body, q, h, tid):
    t = row(con, "SELECT * FROM transfers WHERE id=?", (tid,))
    need(t, "Перемещение не найдено")
    need(t["status"] == "transit", "Принять можно только перемещение в пути")
    dt = body.get("date") or logic.get_today().isoformat()
    need(dt >= t["date"], "Дата приёмки не может быть раньше даты отправки")
    got = {int(k): v for k, v in (body.get("lines") or {}).items()}
    for l in rows(con, "SELECT * FROM transfer_lines WHERE transfer_id=?", (tid,)):
        qr = float(got[l["id"]]) if got.get(l["id"]) not in (None, "") else l["qty"]
        need(qr >= 0, "Принятое количество не может быть отрицательным")
        con.execute("UPDATE transfer_lines SET qty_received=? WHERE id=?", (qr, l["id"]))
    con.execute("UPDATE transfers SET status='received', received_date=?, received_at=? WHERE id=?", (dt, now_ts(), tid))
    log_history(con, user, "transfer", tid, "status", "В пути", f"Принято {logic.fmt(dt)}")
    covered = logic.auto_cover(con, user["id"], [t["to_wh"]])
    con.commit()
    return {"ok": True, "auto_reserved": covered}


@route("POST", r"/api/transfers/(\d+)/cancel")
def api_transfer_cancel(con, user, body, q, h, tid):
    t = row(con, "SELECT * FROM transfers WHERE id=?", (tid,))
    need(t, "Перемещение не найдено")
    need(t["status"] == "transit", "Отменить можно только перемещение в пути")
    con.execute("UPDATE transfers SET status='cancelled' WHERE id=?", (tid,))
    log_history(con, user, "transfer", tid, "status", "В пути", "Отменено")
    con.commit()
    return {"ok": True}


# ---------- дополнительные расходы (ТЗ §9) ----------
def _expense_out(s, e):
    x = dict(e)
    x["warehouse"] = s.warehouses.get(e["warehouse_id"], {}).get("name")
    o = s.orders.get(e["order_id"])
    x["order_number"] = o["number"] if o else None
    tr = s.transfers.get(e.get("transfer_id"))
    x["transfer_number"] = tr["number"] if tr else None
    x["author"] = s.users.get(e.get("created_by"), {}).get("name")
    return x


def _expense_vals(body, s):
    need(body.get("date"), "Укажите дату")
    t = body.get("type")
    need(t != "transfer_delivery", "Доставка при перемещении попадает в расходы автоматически из перемещения")
    need(t in logic.EXPENSE_MANUAL, "Укажите тип расхода")
    amt = float(body.get("amount") or 0)
    need(amt > 0, "Сумма должна быть больше нуля")
    comment = (body.get("comment") or "").strip()
    need(t != "other" or comment, "Для прочих расходов комментарий обязателен")
    wh = int(body.get("warehouse_id") or 0) or None
    need(not wh or wh in s.warehouses, "Склад не найден")
    oid = int(body.get("order_id") or 0) or None
    need(not oid or oid in s.orders, "Заявка не найдена")
    return dict(date=body["date"], type=t, amount=amt, warehouse_id=wh, order_id=oid,
                doc_no=(body.get("doc_no") or "").strip(), doc_date=body.get("doc_date") or None, comment=comment)


@route("GET", "/api/expenses")
def api_expenses(con, user, body, q, h):
    s = logic.Snap(con)
    f, t = _period(s, q)
    items = sorted(s.expenses_in(f, t), key=lambda e: (e["date"], e.get("id") or 0), reverse=True)
    dash = s.dashboard(f, t)
    return dict(items=[_expense_out(s, e) for e in items], summary=s.expenses_summary(f, t),
                profit_calc=dash["profit_calc"], profit_after=dash["profit_after"], period=dict(date_from=f, date_to=t))


@route("POST", "/api/expenses", perm="money")
def api_expense_create(con, user, body, q, h):
    v = _expense_vals(body, logic.Snap(con))
    v.update(created_by=user["id"], created_at=now_ts())
    cur = con.execute(f"INSERT INTO expenses({', '.join(v)}) VALUES({', '.join(':' + k for k in v)})", v)
    log_history(con, user, "expense", cur.lastrowid, "created", "", f"{logic.EXPENSE_TYPES[v['type']]}: {logic.money(v['amount'])}")
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/expenses/(\d+)", perm="money")
def api_expense_update(con, user, body, q, h, eid):
    old = row(con, "SELECT * FROM expenses WHERE id=?", (eid,))
    need(old, "Расход не найден")
    v = _expense_vals(body, logic.Snap(con))
    for k, val in v.items():
        log_history(con, user, "expense", eid, k, old[k], val)
    con.execute(f"UPDATE expenses SET {', '.join(k + '=:' + k for k in v)} WHERE id=:id", dict(v, id=eid))
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/expenses/(\d+)", perm="money")
def api_expense_delete(con, user, body, q, h, eid):
    old = row(con, "SELECT * FROM expenses WHERE id=?", (eid,))
    need(old, "Расход не найден (расходы из перемещений меняются в самом перемещении)")
    log_history(con, user, "expense", eid, "deleted", f"{logic.EXPENSE_TYPES.get(old['type'], old['type'])}: {logic.money(old['amount'])}", "удалён")
    con.execute("DELETE FROM expenses WHERE id=?", (eid,))
    con.commit()
    return {"ok": True}


# ---------- инвентаризация: фактические остатки вручную ----------
@route("GET", r"/api/inventory/(\d+)")
def api_inventory_form(con, user, body, q, h, wid):
    """Текущие остатки склада по учёту — основа для ввода фактических."""
    s = logic.Snap(con)
    need(wid in s.warehouses, "Склад не найден")
    out = []
    for p in sorted(s.products.values(), key=lambda x: x["name"]):
        out.append(dict(product_id=p["id"], code=p["code"], name=p["name"], unit=p["unit"], grp=p["grp"],
                        qty=round(s.on_hand.get((wid, p["id"]), 0.0), 3)))
    return dict(warehouse_id=wid, warehouse=s.warehouses[wid]["name"], snap_at=s.snap_at.get(wid), lines=out)


@route("GET", "/api/inventories")
def api_inventories(con, user, body, q, h):
    s = logic.Snap(con)
    out = []
    for i in rows(con, "SELECT * FROM inventories ORDER BY id DESC"):
        ls = rows(con, "SELECT * FROM inventory_lines WHERE inventory_id=?", (i["id"],))
        out.append(dict(i, warehouse=s.warehouses.get(i["warehouse_id"], {}).get("name"),
                        user=s.users.get(i["user_id"], {}).get("name"), lines_count=len(ls),
                        changed=sum(1 for l in ls if abs(l["qty"] - (l["qty_before"] or 0)) > logic.EPS)))
    return out


@route("GET", r"/api/inventories/(\d+)")
def api_inventory_get(con, user, body, q, h, iid):
    s = logic.Snap(con)
    i = row(con, "SELECT * FROM inventories WHERE id=?", (iid,))
    need(i, "Инвентаризация не найдена")
    i["warehouse"] = s.warehouses.get(i["warehouse_id"], {}).get("name")
    i["user"] = s.users.get(i["user_id"], {}).get("name")
    i["lines"] = [dict(l, code=s.products.get(l["product_id"], {}).get("code"), name=s.products.get(l["product_id"], {}).get("name"),
                       unit=s.products.get(l["product_id"], {}).get("unit"), diff=round(l["qty"] - (l["qty_before"] or 0), 3))
                  for l in rows(con, "SELECT * FROM inventory_lines WHERE inventory_id=? ORDER BY id", (iid,))]
    return i


@route("POST", "/api/inventories", perm="inventory")
def api_inventory_create(con, user, body, q, h):
    """Фактические остатки склада по итогам инвентаризации. Позиции, которых нет в списке, остаются как по учёту.
    Становится новой точкой отсчёта остатков склада (как загрузка остатков из 1С): документы, внесённые позже, учитываются сверху."""
    s = logic.Snap(con)
    wid = int(body.get("warehouse_id") or 0)
    need(wid in s.warehouses, "Выберите склад")
    lines = {}
    for l in body.get("lines") or []:
        pid = int(l.get("product_id") or 0)
        need(pid in s.products, "Позиция не найдена")
        qv = float(l.get("qty") if l.get("qty") not in (None, "") else 0)
        need(qv >= 0, f"Фактический остаток не может быть отрицательным: {s.products[pid]['name']}")
        lines[pid] = qv
    need(lines, "Внесите фактические остатки хотя бы по одной позиции")
    at = now_ts()
    current = {pid: s.on_hand.get((wid, pid), 0.0) for pid in s.products}
    final = dict(current)
    final.update(lines)
    number = next_number(con, "inventories", db.get_settings(con).get("inventory_prefix") or "ИНВ-", only_prefix=True)
    cur = con.execute("INSERT INTO inventories(number, warehouse_id, date, at, user_id, comment) VALUES(?,?,?,?,?,?)",
                      (number, wid, at[:10], at, user["id"], (body.get("comment") or "").strip()))
    iid = cur.lastrowid
    for pid, qv in lines.items():
        con.execute("INSERT INTO inventory_lines(inventory_id, product_id, qty_before, qty) VALUES(?,?,?,?)",
                    (iid, pid, round(current.get(pid, 0.0), 3), qv))
    con.execute("DELETE FROM stock WHERE warehouse_id=?", (wid,))
    for pid, qv in final.items():
        if abs(qv) > logic.EPS:
            con.execute("INSERT INTO stock(warehouse_id, product_id, qty) VALUES(?,?,?)", (wid, pid, round(qv, 3)))
    con.execute("INSERT INTO stock_snap(warehouse_id, at) VALUES(?,?) ON CONFLICT(warehouse_id) DO UPDATE SET at=excluded.at", (wid, at))
    changed = sum(1 for pid, qv in lines.items() if abs(qv - current.get(pid, 0.0)) > logic.EPS)
    con.execute("INSERT INTO imports(kind, at, user_id, filename, stats) VALUES('stock', ?, ?, ?, ?)",
                (at, user["id"], f"Инвентаризация {number} ({s.warehouses[wid]['name']})",
                 json.dumps({"applied": len(lines), "changed": changed, "manual": 1}, ensure_ascii=False)))
    log_history(con, user, "inventory", iid, "created", "", f"{number}, {s.warehouses[wid]['name']}: {len(lines)} поз., изменено {changed}")
    auto = logic.auto_cover(con, user["id"], {wid})
    con.commit()
    return {"id": iid, "number": number, "changed": changed, "auto_reserved": len(auto)}


# ---------- выгрузка всех данных в Excel (ТЗ §10) ----------
def shipped_by_warehouse(s, ships):
    """Сколько какого товара отгружено с каждого склада: количество, сумма, число отгрузок, первая и последняя дата.
    После каждого склада — строка «Итого по складу»."""
    agg = {}
    for x in ships:
        for l in x["lines"]:
            k = (x["warehouse_id"], l["product_id"])
            a = agg.setdefault(k, dict(qty=0.0, amount=0.0, docs=set(), first=x["doc_date"], last=x["doc_date"]))
            a["qty"] += l["qty"] or 0
            a["amount"] += l["amount"] or 0
            a["docs"].add(x["id"])
            a["first"], a["last"] = min(a["first"], x["doc_date"]), max(a["last"], x["doc_date"])
    head = ["Склад", "Код", "Позиция", "Ед.", "Отгружено, кол-во", "Сумма, ₸", "Отгрузок", "Первая отгрузка", "Последняя отгрузка"]
    out = []
    whname = lambda w: s.warehouses.get(w, {}).get("name", "")
    for w in sorted({k[0] for k in agg}, key=whname):
        items = sorted(((p, a) for (ww, p), a in agg.items() if ww == w), key=lambda t: s.products.get(t[0], {}).get("name", ""))
        for p, a in items:
            pp = s.products.get(p, {})
            out.append([whname(w), pp.get("code", ""), pp.get("name", ""), pp.get("unit", ""), round(a["qty"], 3),
                        round(a["amount"], 2), len(a["docs"]), logic.fmt(a["first"]), logic.fmt(a["last"])])
        out.append([f"Итого по складу {whname(w)}", "", "", "", round(sum(a["qty"] for _, a in items), 3),
                    round(sum(a["amount"] for _, a in items), 2), len({d for _, a in items for d in a["docs"]}), "", ""])
    return head, out



def export_sheets(con):
    """Листы выгрузки: (название, заголовки, строки). Пароли, соли и сессии не выгружаются."""
    s = logic.Snap(con)
    f = logic.fmt
    cp = lambda i: s.cps.get(i, {}).get("name", "")
    wh = lambda i: s.warehouses.get(i, {}).get("name", "")
    pr = lambda i: s.products.get(i, {}).get("name", "")
    num = lambda o, k="number": o[k] if o else ""
    yes = lambda b: "да" if b else "нет"
    sheets = []
    sheets.append(("Номенклатура", ["Код", "Наименование", "Ед.", "Группа", "Закуп, ₸", "Наценка, %", "Цена продажи, ₸", "Прибыль на ед., ₸", "Мин. остаток"],
                   [[p["code"], p["name"], p["unit"], p["grp"], p["purchase_price"], p["markup"], p["sale_price"], p["unit_profit"], p["min_stock"]]
                    for p in (_product_out(x) for x in s.products.values())]))
    types = {"customer": "Заказчик", "supplier": "Поставщик", "both": "Заказчик и поставщик"}
    sheets.append(("Контрагенты", ["Наименование", "Тип", "Отсрочка, дн.", "Контакт"],
                   [[c["name"], types.get(c["type"], c["type"]), c["deferral_days"], c["contact"]] for c in s.cps.values()]))
    sheets.append(("Инвентаризации", ["Номер", "Дата и время", "Склад", "Кто", "Код", "Позиция", "Было по учёту", "Факт", "Разница", "Комментарий"],
                   [[i["number"], (i["at"] or "")[:19].replace("T", " "), wh(i["warehouse_id"]), s.users.get(i["user_id"], {}).get("name", ""),
                     s.products.get(l["product_id"], {}).get("code", ""), pr(l["product_id"]), l["qty_before"], l["qty"],
                     round(l["qty"] - (l["qty_before"] or 0), 3), i["comment"] or ""]
                    for i in rows(con, "SELECT * FROM inventories ORDER BY id")
                    for l in rows(con, "SELECT * FROM inventory_lines WHERE inventory_id=? ORDER BY id", (i["id"],))]))
    sheets.append(("Склады", ["Склад", "Остатки обновлены (инвентаризация или 1С)"],
                   [[w["name"], (s.snap_at.get(w["id"]) or "")[:19].replace("T", " ")] for w in s.warehouses.values()]))
    df, dt = s.default_period()
    rows_ = []
    for r in s.stock_table(df, dt):
        for w in r["warehouses"] + [dict(r["total"], warehouse="Итого")]:
            if not any(abs(w.get(k) or 0) > logic.EPS for k in s.CELL_KEYS):
                continue
            rows_.append([r["code"], r["name"], w["warehouse"], w["on_hand"], w["reserved"], w["shipped"], w["received"],
                          w["moved_in"], w["moved_out"], w["expected_ok"], w["delayed"], w["in_transit"], w["available"],
                          w["shortage"], w["shortage_after"]])
    sheets.append((f"Остатки {f(df)[3:]}", ["Код", "Номенклатура", "Склад", "В наличии", "В резерве", "Отгружено", "Пришло",
                                            "Перемещено (приход)", "Перемещено (расход)", "Ожидается", "Задерживается",
                                            "В пути между складами", "Свободно", "Не хватает", "Не хватает с учётом приходов"], rows_))
    res_rows = []
    for o in s.orders.values():
        if o["active"]:
            for l in o["lines"]:
                if l["reserved_eff"] > logic.EPS or l["unreserved"] > logic.EPS:
                    res_rows.append([wh(o["warehouse_id"]), pr(l["product_id"]), o["number"], cp(o["customer_id"]),
                                     cp(o["contractor_eff"]), o.get("curator") or "", f(o["desired_date"]), l["reserved_eff"], l["unreserved"]])
    sheets.append(("Резервы по заявкам", ["Склад", "Позиция", "Заявка", "Заказчик", "Подрядчик", "Куратор", "Желаемая дата",
                                         "Резерв", "Без резерва"], res_rows))
    orders = sorted(s.orders.values(), key=lambda o: (o["date"], o["id"]))
    sheets.append(("Заявки", ["Номер", "Дата", "Заказчик", "Подрядчик", "Куратор", "Склад", "Желаемая дата", "Статус",
                              "Спецификация", "Сумма, ₸", "Отгружено, ₸", "Оплачено, ₸", "Долг, ₸", "Плановая прибыль, ₸",
                              "Доп. расходы, ₸", "Прибыль после расходов, ₸", "Менеджер", "Комментарий"],
                   [[o["number"], f(o["date"]), cp(o["customer_id"]), cp(o["contractor_eff"]), o.get("curator") or "",
                     wh(o["warehouse_id"]), f(o["desired_date"]), logic.ORDER_STATUSES[o["eff_status"]],
                     num(s.specs.get(o["spec_id"])), o["amount"], o["shipped_amount"], o["paid"], o["debt"], o["plan_profit"],
                     o["expenses_total"], o["plan_profit_after"], s.users.get(o["manager_id"], {}).get("name", ""), o["comment"]]
                    for o in orders]))
    sheets.append(("Строки заявок", ["Заявка", "Позиция", "Количество", "Закуп, ₸", "Цена продажи, ₸", "Сумма, ₸",
                                    "Отгружено", "Резерв", "Без резерва"],
                   [[o["number"], pr(l["product_id"]), l["qty"], l["purchase_price"], l["sale_price"], l["amount"],
                     l["shipped"], l["reserved_eff"], l["unreserved"]] for o in orders for l in o["lines"]]))
    kinds = {"customer": "С заказчиком", "supplier": "С поставщиком"}
    sheets.append(("Спецификации", ["Номер", "Тип", "Контрагент", "Дата", "Действует до", "Срок подписания", "Статус",
                                   "Дата подписания", "Оригинал получен", "Комментарий"],
                   [[sp["number"], kinds[sp["kind"]], cp(sp["counterparty_id"]), f(sp["date"]), f(sp["valid_until"]),
                     f(sp["sign_deadline"]), logic.SPEC_STATUSES[sp["status"]], f(sp.get("signed_date")),
                     f(sp.get("original_date")) if sp.get("original_date") else "", sp["comment"]] for sp in s.specs.values()]))
    ships = sorted(s.shipments.values(), key=lambda x: (x["doc_date"], x["id"]))
    sheets.append(("Отгрузки", ["Номер", "Дата", "Источник", "Заказчик", "Подрядчик", "Склад", "Заявка", "Доверенность №",
                               "Дата доверенности", "ТТН №", "Дата ТТН", "Накладная №", "Дата накладной", "ЭСФ №", "Дата ЭСФ",
                               "Срок ЭСФ", "Документы", "Сумма, ₸", "Срок оплаты", "Оплачено, ₸", "Долг, ₸"],
                   [[x["doc_no"], f(x["doc_date"]), x["source_label"], cp(x["counterparty_id"]), cp(x["contractor_id"]),
                     wh(x["warehouse_id"]), num(s.orders.get(x["order_id"])), x.get("proxy_no") or "",
                     f(x.get("proxy_date")) if x.get("proxy_date") else "", x.get("ttn_no") or "",
                     f(x.get("ttn_date")) if x.get("ttn_date") else "", x.get("invoice_no") or "",
                     f(x.get("invoice_date")) if x.get("invoice_date") else "", x.get("esf_no") or "",
                     f(x.get("esf_date")) if x.get("esf_date") else "", f(x["esf_due"]),
                     "все" if x["docs_complete"] else "нет: " + ", ".join(x["docs_missing"]), x["amount"], f(x["due_date"]),
                     x["paid"], x["debt"]] for x in ships]))
    sheets.append(("Строки отгрузок", ["Отгрузка", "Дата", "Склад", "Заказчик", "Код", "Позиция", "Количество", "Цена, ₸", "Сумма, ₸",
                                       "Себестоимость 1С, ₸"],
                   [[x["doc_no"], f(x["doc_date"]), wh(x["warehouse_id"]), cp(x["counterparty_id"]),
                     s.products.get(l["product_id"], {}).get("code", ""), pr(l["product_id"]), l["qty"], l["price"], l["amount"],
                     l["cost"] if l["cost"] is not None else ""] for x in ships for l in x["lines"]]))
    sheets.append(("Отгрузки по складам", *shipped_by_warehouse(s, ships)))
    pos = sorted(s.pos.values(), key=lambda p: (p["date"], p["id"]))
    sheets.append(("Заказы поставщикам", ["Номер", "Дата", "Поставщик", "Склад", "Ожидается", "Статус", "Предоплата, ₸",
                                         "Дата предоплаты", "Сумма, ₸", "Заказано", "Получено", "Осталось", "Опаздывает"],
                   [[p["number"], f(p["date"]), cp(p["supplier_id"]), wh(p["warehouse_id"]), f(p["expected_date"]),
                     logic.PO_STATUSES[p["eff_status"]], p["prepay_amount"] or 0, f(p["prepay_date"]), p["amount"],
                     p["total_qty"], p["total_received"], p["total_remaining"], yes(p["late"])] for p in pos]))
    sheets.append(("Строки заказов", ["Заказ", "Позиция", "Количество", "Цена, ₸", "Сумма, ₸", "Получено", "Осталось"],
                   [[p["number"], pr(l["product_id"]), l["qty"], l["price"], l["amount"], l["received"], l["remaining"]]
                    for p in pos for l in p["lines"]]))
    recs = sorted(s.receipts.values(), key=lambda r: (r["doc_date"], r["id"]))
    sheets.append(("Приходы", ["Номер", "Дата", "Источник", "Поставщик", "Склад", "Заказ", "Сумма, ₸", "Срок оплаты", "Оплачено, ₸", "Долг, ₸"],
                   [[r["doc_no"], f(r["doc_date"]), r["source_label"], cp(r["counterparty_id"]), wh(r["warehouse_id"]),
                     num(s.pos.get(r["po_id"])), r["amount"], f(r["due_date"]), r["paid"], r["debt"]] for r in recs]))
    sheets.append(("Строки приходов", ["Приход", "Дата", "Позиция", "Количество", "Цена, ₸", "Сумма, ₸"],
                   [[r["doc_no"], f(r["doc_date"]), pr(l["product_id"]), l["qty"], l["price"], l["amount"]] for r in recs for l in r["lines"]]))
    trs = sorted(s.transfers.values(), key=lambda t: (t["date"], t["id"]))
    sheets.append(("Перемещения", ["Номер", "Дата отправки", "Откуда", "Куда", "Статус", "Дата приёмки", "Доставка, ₸",
                                  "ТТН №", "Дата ТТН", "Заявка", "Комментарий"],
                   [[t["number"], f(t["date"]), wh(t["from_wh"]), wh(t["to_wh"]), t["status_label"],
                     f(t["received_date"]) if t["received_date"] else "", t["delivery_cost"] or 0, t["ttn_no"] or "",
                     f(t["ttn_date"]) if t["ttn_date"] else "", num(s.orders.get(t["order_id"])), t["comment"]] for t in trs]))
    sheets.append(("Строки перемещений", ["Перемещение", "Позиция", "Отправлено", "Принято"],
                   [[t["number"], pr(l["product_id"]), l["qty"], l["qty_received"] if l["qty_received"] is not None else ""]
                    for t in trs for l in t["lines"]]))
    dirs = {"in": "Входящая", "out": "Исходящая"}
    sheets.append(("Оплаты", ["Дата", "Контрагент", "Направление", "Сумма, ₸", "Номер", "Основание", "Источник"],
                   [[f(p["date"]), cp(p["counterparty_id"]), dirs[p["direction"]], p["amount"], p["doc_no"], p["basis"],
                     logic.SOURCE_LABELS.get(p["source"], p["source"])] for p in s.payments]))
    sheets.append(("Дебиторка", ["Заказчик", "Подрядчик", "Отгрузка", "Дата", "Заявка", "Сумма, ₸", "Оплачено, ₸", "Долг, ₸",
                                "Срок оплаты", "Просрочка, дн."],
                   [[cp(x["counterparty_id"]), cp(x["contractor_id"]), x["doc_no"], f(x["doc_date"]), num(s.orders.get(x["order_id"])),
                     x["amount"], x["paid"], x["debt"], f(x["due_date"]), x["overdue_days"]]
                    for x in sorted(s.shipments.values(), key=lambda x: x["due_date"]) if x["debt"] > logic.EPS]))
    sheets.append(("Обязательства поставщикам", ["Поставщик", "Документ", "Сумма, ₸", "Оплачено, ₸", "К оплате, ₸", "Срок",
                                                "Просрочка, дн.", "Учитывается в долге"],
                   [[cp(i["cp"]), i["doc"], i["amount"], i["paid"], i["debt"], f(i["due"]), i["overdue_days"], yes(i["counted"])]
                    for i in sorted(s.supplier_items, key=lambda i: i["due"]) if i["debt"] > logic.EPS]))
    sheets.append(("Расходы", ["Дата", "Тип", "Сумма, ₸", "Склад", "Заявка", "Документ №", "Дата документа", "Источник", "Комментарий"],
                   [[f(e["date"]), e["type_label"], e["amount"], wh(e["warehouse_id"]), num(s.orders.get(e["order_id"])),
                     e["doc_no"] or "", f(e["doc_date"]) if e["doc_date"] else "",
                     "Перемещение" if e["source"] == "transfer" else "Вручную", e["comment"]]
                    for e in sorted(s.expenses, key=lambda e: e["date"])]))
    sheets.append(("Прибыль по отгрузкам", ["Дата", "Отгрузка", "Заявка", "Заказчик", "Позиция", "Количество", "Выручка, ₸",
                                           "Прибыль по закупу, ₸", "Прибыль по 1С, ₸", "Закуп оценочный"],
                   [[f(x["date"]), x["doc_no"], num(s.orders.get(x["order_id"])), cp(x["counterparty_id"]), pr(x["product_id"]),
                     x["qty"], x["revenue"], x["profit_calc"], x["profit_1c"] if x["profit_1c"] is not None else "", yes(x["estimated"])]
                    for x in sorted(s.shipment_profit_lines(), key=lambda x: x["date"])]))
    lv = {"red": "Критично", "orange": "Внимание"}
    sheets.append((f"Требует внимания {f(s.today.isoformat())}", ["Уровень", "Блок", "Описание", "Дата", "Сумма, ₸"],
                   [[lv[i["level"]], i["block"], i["text"], f(i["date"]) if i["date"] else "", i["amount"] if i["amount"] else ""]
                    for i in s.attention(None)]))
    sheets.append(("История изменений", ["Когда", "Пользователь", "Объект", "ID", "Поле", "Было", "Стало"],
                   [[(r["at"] or "").replace("T", " "), r["user"] or "", r["entity"], r["entity_id"], r["field"], r["old"], r["new"]]
                    for r in rows(con, HIST_SQL + " ORDER BY h.id")]))
    return sheets


@route("GET", r"/api/export\.xlsx", perm="export")
def api_export(con, user, body, q, h):
    data = xlsx_writer.write(export_sheets(con))
    return Binary(data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                  f"dannye_{logic.get_today().isoformat()}.xlsx")


# ---------- оплаты, долги ----------
def _sup_item_out(s, i):
    return dict(kind=i["kind"], doc=i["doc"], counterparty_id=i["cp"], counterparty=s.cps.get(i["cp"], {}).get("name"),
                amount=i["amount"], paid=i["paid"], debt=i["debt"], due=i["due"], overdue=i["overdue"],
                overdue_days=i["overdue_days"], counted=i["counted"], po_id=i.get("po_id"), receipt_id=i.get("receipt_id"),
                po_number=s.pos[i["po_id"]]["number"] if i.get("po_id") in s.pos else None)


@route("GET", "/api/payments")
def api_payments(con, user, body, q, h):
    s = logic.Snap(con)
    out = []
    for p in reversed(s.payments):
        x = dict(p)
        x["counterparty"] = s.cps.get(p["counterparty_id"], {}).get("name")
        t = ""
        if p["target_type"] == "shipment" and p["target_id"] in s.shipments:
            t = "Отгрузка " + s.shipments[p["target_id"]]["doc_no"]
        elif p["target_type"] == "receipt" and p["target_id"] in s.receipts:
            t = "Приход " + s.receipts[p["target_id"]]["doc_no"]
        elif p["target_type"] == "order" and p["target_id"] in s.orders:
            t = "Заявка " + s.orders[p["target_id"]]["number"]
        elif p["target_type"] == "po" and p["target_id"] in s.pos:
            t = "Заказ " + s.pos[p["target_id"]]["number"]
        x["target_label"] = t or "FIFO по сроку оплаты"
        out.append(x)
    return out


@route("GET", "/api/payment-targets")
def api_payment_targets(con, user, body, q, h):
    s = logic.Snap(con)
    cid = int(q.get("counterparty_id", ["0"])[0])
    direction = q.get("direction", ["in"])[0]
    out = []
    if direction == "in":
        for sh in s.shipments.values():
            if sh["counterparty_id"] == cid:
                out.append(dict(type="shipment", id=sh["id"], label=f"Отгрузка {sh['doc_no']} от {logic.fmt(sh['doc_date'])}, долг {logic.money(sh['debt'])}"))
        for o in s.orders.values():
            if o["customer_id"] == cid:
                out.append(dict(type="order", id=o["id"], label=f"Заявка {o['number']}, долг {logic.money(o['debt'])}"))
    else:
        for i in s.supplier_items:
            if i["cp"] == cid and i["kind"] == "receipt":
                out.append(dict(type="receipt", id=i["receipt_id"], label=f"{i['doc']}, долг {logic.money(i['debt'])}"))
        for p in s.pos.values():
            if p["supplier_id"] == cid:
                out.append(dict(type="po", id=p["id"], label=f"Заказ {p['number']} (в т.ч. предоплата)"))
    return out


@route("POST", "/api/payments", perm="money")
def api_payment_create(con, user, body, q, h):
    need(body.get("date"), "Укажите дату")
    need(body.get("counterparty_id"), "Укажите контрагента")
    amt = float(body.get("amount") or 0)
    need(amt > 0, "Сумма должна быть больше нуля")
    need(body.get("direction") in ("in", "out"), "Укажите направление")
    tt = body.get("target_type") or None
    tid = int(body["target_id"]) if body.get("target_id") else None
    cur = con.execute("INSERT INTO payments(date, counterparty_id, amount, direction, basis, doc_no, source, target_type, target_id, created_at)"
                      " VALUES(?,?,?,?,?,?,'manual',?,?,?)",
                      (body["date"], int(body["counterparty_id"]), amt, body["direction"], body.get("basis") or "",
                       body.get("doc_no") or "", tt if tid else None, tid, now()))
    con.commit()
    return {"id": cur.lastrowid}


@route("PUT", r"/api/payments/(\d+)", perm="money")
def api_payment_update(con, user, body, q, h, pid):
    p = row(con, "SELECT * FROM payments WHERE id=?", (pid,))
    need(p, "Оплата не найдена")
    tt = body.get("target_type") or None
    tid = int(body["target_id"]) if body.get("target_id") else None
    con.execute("UPDATE payments SET target_type=?, target_id=? WHERE id=?", (tt if tid else None, tid, pid))
    log_history(con, user, "payment", pid, "target", f"{p['target_type']}:{p['target_id']}", f"{tt}:{tid}")
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/payments/(\d+)", perm="money")
def api_payment_delete(con, user, body, q, h, pid):
    p = row(con, "SELECT * FROM payments WHERE id=?", (pid,))
    need(p, "Оплата не найдена")
    need(p["source"] == "manual", "Оплаты из 1С удаляются только в 1С")
    con.execute("DELETE FROM payments WHERE id=?", (pid,))
    con.commit()
    return {"ok": True}


@route("GET", "/api/receivables")
def api_receivables(con, user, body, q, h):
    s = logic.Snap(con)
    items = [_shipment_out(s, x) for x in s.shipments.values() if x["debt"] > logic.EPS]
    items.sort(key=lambda x: x["due_date"])
    by = {}
    for x in items:
        b = by.setdefault(x["counterparty_id"], dict(counterparty=x["counterparty"], debt=0, overdue=0, items=0))
        b["debt"] += x["debt"]
        b["items"] += 1
        if x["overdue"]:
            b["overdue"] += x["debt"]
    for cid, adv in s.customer_advance.items():
        if adv > logic.EPS:
            by.setdefault(cid, dict(counterparty=s.cps[cid]["name"], debt=0, overdue=0, items=0))["advance"] = adv
    return dict(items=items, by_counterparty=sorted(by.values(), key=lambda b: -b["debt"]))


@route("GET", "/api/payables")
def api_payables(con, user, body, q, h):
    s = logic.Snap(con)
    items = [_sup_item_out(s, i) for i in s.supplier_items if i["debt"] > logic.EPS]
    items.sort(key=lambda x: x["due"])
    by = {}
    for x in items:
        b = by.setdefault(x["counterparty_id"], dict(counterparty=x["counterparty"], debt=0, overdue=0, future_prepay=0))
        if x["counted"]:
            b["debt"] += x["debt"]
            if x["overdue"]:
                b["overdue"] += x["debt"]
        else:
            b["future_prepay"] += x["debt"]
    return dict(items=items, by_counterparty=sorted(by.values(), key=lambda b: -b["debt"]))


# ---------- остатки, внимание, сводка ----------
@route("GET", "/api/stock")
def api_stock(con, user, body, q, h):
    s = logic.Snap(con)
    f, t = _period(s, q)
    return dict(rows=s.stock_table(f, t), warehouses=list(s.warehouses.values()), period=dict(date_from=f, date_to=t))


@route("GET", r"/api/stock/(\d+)")
def api_stock_product(con, user, body, q, h, pid):
    s = logic.Snap(con)
    f, t = _period(s, q)
    card = s.product_card(pid, f, t)
    need(card, "Позиция не найдена")
    return card


def _period(s, q):
    df, dt = s.default_period()
    return q.get("from", [df])[0] or df, q.get("to", [dt])[0] or dt


@route("GET", "/api/attention")
def api_attention(con, user, body, q, h):
    s = logic.Snap(con)
    role = q.get("role", [user["role"]])[0]
    if user["role"] != "director":
        role = user["role"]
    return s.attention(role if role != "all" else None)


@route("GET", "/api/dashboard", perm="profit")
def api_dashboard(con, user, body, q, h):
    s = logic.Snap(con)
    t = s.today
    f = q.get("from", [t.replace(day=1).isoformat()])[0]
    to = q.get("to", [t.isoformat()])[0]
    return _dashboard_for(con, f, to)


def _dashboard_for(con, f, to):
    s = logic.Snap(con)
    res = s.dashboard(f, to)
    res["expenses_by_type"] = res.get("expenses_by_type", [])
    res["attention_counts"] = {}
    for i in s.attention(None):
        res["attention_counts"][i["level"]] = res["attention_counts"].get(i["level"], 0) + 1
    return res


@route("GET", "/api/dashboard/projects")
def api_dashboard_projects(con, user, body, q, h):
    """Сводка руководителя по всем проектам — каждый проект отдельно."""
    require_role(user, "director")
    t = logic.get_today()
    f = q.get("from", [t.replace(day=1).isoformat()])[0]
    to = q.get("to", [t.isoformat()])[0]
    out = []
    for p in projects_list():
        d = _dashboard_for(project_con(p["id"]), f, to)
        out.append(dict(project_id=p["id"], project=p["name"], current=p["id"] == user.get("project_id"), **d))
    return out


# ---------- проекты ----------
def _set_project(user, pid, h):
    """Текущий проект сессии; запоминается у пользователя, чтобы после входа открыть его снова."""
    CON.execute("UPDATE sessions SET project_id=? WHERE token=?", (pid, h.token))
    if not user.get("impersonator_id"):
        CON.execute("UPDATE users SET last_project_id=? WHERE id=?", (pid, user["id"]))
    CON.commit()

@route("GET", "/api/projects")
def api_projects(con, user, body, q, h):
    return [dict(p, current=p["id"] == user.get("project_id")) for p in _projects_for(user)]


@route("POST", "/api/projects")
def api_project_create(con, user, body, q, h):
    """Новый проект создаёт только руководитель. Склады и настройки копируются из текущего проекта,
    номенклатура с ценами и контрагенты — по желанию (copy_catalog)."""
    require_role(user, "director")
    name = (body.get("name") or "").strip()
    need(name, "Укажите название проекта")
    need(not row(CON, "SELECT 1 FROM projects WHERE name=?", (name,)), "Проект с таким названием уже есть")
    need(CORE_PATH and CORE_PATH != ":memory:", "Для этой базы проекты недоступны")
    cur = CON.execute("INSERT INTO projects(name, created_at, created_by) VALUES(?,?,?)", (name, now_ts(), user["id"]))
    pid = cur.lastrowid
    CON.commit()
    try:
        if os.path.exists(project_path(pid)):
            os.remove(project_path(pid))  # остаток удалённого проекта с тем же номером
        dst = project_con(pid)
        src = con
        dst.execute("DELETE FROM settings")
        for r in rows(src, "SELECT key, value FROM settings"):
            dst.execute("INSERT INTO settings(key, value) VALUES(?, ?)", (r["key"], r["value"]))
        db.set_setting(dst, "docs_control_from", db.today_iso())
        whs = rows(src, "SELECT name FROM warehouses ORDER BY id") or [{"name": n} for n in ("Склад 1", "Склад 2", "Склад 3")]
        for w in whs:
            dst.execute("INSERT INTO warehouses(name) VALUES(?)", (w["name"],))
        if body.get("copy_catalog"):
            for p in rows(src, "SELECT * FROM products ORDER BY id"):
                dst.execute("INSERT INTO products(code, name, unit, grp, purchase_price, markup, min_stock) VALUES(?,?,?,?,?,?,?)",
                            (p["code"], p["name"], p["unit"], p["grp"], p["purchase_price"], p["markup"], p["min_stock"]))
            for c in rows(src, "SELECT * FROM counterparties ORDER BY id"):
                dst.execute("INSERT INTO counterparties(name, type, deferral_days, contact, is_contractor) VALUES(?,?,?,?,?)",
                            (c["name"], c["type"], c["deferral_days"], c["contact"], c["is_contractor"] or 0))
        dst.commit()
    except Exception:
        PROJECT_CONS.pop(pid, None)
        CON.execute("DELETE FROM projects WHERE id=?", (pid,))
        CON.commit()
        raise
    _set_project(user, pid, h)
    return {"id": pid}


@route("PUT", r"/api/projects/(\d+)")
def api_project_rename(con, user, body, q, h, pid):
    require_role(user, "director")
    name = (body.get("name") or "").strip()
    need(name, "Укажите название проекта")
    need(row(CON, "SELECT 1 FROM projects WHERE id=?", (pid,)), "Проект не найден")
    need(not row(CON, "SELECT 1 FROM projects WHERE name=? AND id<>?", (name, pid)), "Проект с таким названием уже есть")
    CON.execute("UPDATE projects SET name=? WHERE id=?", (name, pid))
    CON.commit()
    return {"ok": True}


@route("POST", r"/api/projects/(\d+)/switch")
def api_project_switch(con, user, body, q, h, pid):
    need(any(p["id"] == pid for p in _projects_for(user)), "Проект не найден или нет доступа")
    _set_project(user, pid, h)
    return {"ok": True}


@route("GET", "/api/profit", perm="profit")
def api_profit(con, user, body, q, h):
    s = logic.Snap(con)
    f, to = q.get("from", ["0000"])[0], q.get("to", ["9999"])[0]
    out = []
    for x in s.shipment_profit_lines():
        if f <= x["date"] <= to:
            x = dict(x)
            x["product"] = s.products.get(x["product_id"], {}).get("name")
            x["counterparty"] = s.cps.get(x["counterparty_id"], {}).get("name")
            o = s.orders.get(x["order_id"])
            x["order_number"] = o["number"] if o else None
            out.append(x)
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


# ---------- импорт ----------
@route("GET", "/api/import/info")
def api_import_info(con, user, body, q, h):
    return dict(
        kinds=importer.KIND_LABELS,
        fields={k: {f: dict(label=v[0], required=v[1], synonyms=v[2]) for f, v in fs.items()} for k, fs in importer.FIELDS.items()},
        templates={k: importer.get_template(con, k) for k in importer.FIELDS},
        log=[dict(r, user=(row(con, "SELECT name FROM users WHERE id=?", (r["user_id"],)) or {}).get("name"))
             for r in rows(con, "SELECT * FROM imports ORDER BY id DESC LIMIT 30")],
        aliases=rows(con, "SELECT * FROM aliases ORDER BY kind, ext"),
    )


@route("POST", "/api/import/preview", perm="import")
def api_import_preview(con, user, body, q, h):
    data = base64.b64decode(body["data"].split(",")[-1]) if body.get("data") else b""
    try:
        return importer.preview(con, body.get("kind"), body.get("filename") or "file", data, token=body.get("token"))
    except (ValueError, KeyError, zipfile.BadZipFile) as e:
        raise ApiError(f"Не удалось прочитать файл: {e}")


@route("POST", "/api/import/apply", perm="import")
def api_import_apply(con, user, body, q, h):
    try:
        return importer.apply(con, body.get("token"), user["id"])
    except ValueError as e:
        raise ApiError(str(e))


@route("POST", "/api/import/template")
def api_import_template(con, user, body, q, h):
    need(body.get("kind") in importer.FIELDS, "Неизвестный тип импорта")
    importer.save_template(con, body["kind"], body.get("template") or {})
    con.commit()
    return {"ok": True}


@route("POST", "/api/aliases", perm="import")
def api_alias(con, user, body, q, h):
    kind, ext = body.get("kind"), (body.get("ext") or "").strip()
    need(kind in ("product", "warehouse", "counterparty") and ext, "Неверные параметры привязки")
    tid = body.get("target_id")
    if body.get("create"):
        c = body["create"]
        if kind == "counterparty":
            cur = con.execute("INSERT INTO counterparties(name, type, deferral_days) VALUES(?,?,?)",
                              (ext, c.get("type") or "customer", int(c.get("deferral_days") or 0)))
            con.commit()
            return {"id": cur.lastrowid}
        if kind == "warehouse":
            cur = con.execute("INSERT INTO warehouses(name) VALUES(?)", (ext,))
            con.commit()
            return {"id": cur.lastrowid}
        if kind == "product":
            cur = con.execute("INSERT INTO products(code, name, unit, purchase_price, markup) VALUES(?,?,?,?,?)",
                              (ext, c.get("name") or ext, c.get("unit") or "шт", float(c.get("purchase_price") or 0), float(c.get("markup") or 0)))
            con.commit()
            return {"id": cur.lastrowid}
    need(tid, "Выберите, к чему привязать")
    con.execute("INSERT INTO aliases(kind, ext, target_id) VALUES(?,?,?) ON CONFLICT(kind, ext) DO UPDATE SET target_id=excluded.target_id",
                (kind, ext, int(tid)))
    con.commit()
    return {"ok": True}


@route("DELETE", "/api/aliases", perm="import")
def api_alias_delete(con, user, body, q, h):
    con.execute("DELETE FROM aliases WHERE kind=? AND ext=?", (q.get("kind", [""])[0], q.get("ext", [""])[0]))
    con.commit()
    return {"ok": True}


# ---------- настройки, пользователи, история ----------
@route("PUT", "/api/settings")
def api_settings(con, user, body, q, h):
    require_role(user, "director")
    for k in db.DEFAULT_SETTINGS:
        if k in body:
            v = body[k]
            if k.startswith("threshold_"):
                v = int(v)
                need(0 <= v <= 365, "Порог должен быть от 0 до 365 дней")
            elif k == "auto_reserve_on_receipt":
                v = 1 if v in (1, True, "1", "true", "on") else 0
            elif k == "docs_control_from":
                need(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v or "")), "Укажите дату начала контроля документов")
            elif k == "default_markup":
                v = float(str(v or 0).replace(",", "."))
                need(-100 < v <= 10000, "Наценка по умолчанию — от -100 до 10000 %")
            elif k.endswith("_prefix"):
                v = str(v or "").strip()
                need(v, "Префикс номера не может быть пустым")
            db.set_setting(con, k, v)
    con.commit()
    return {"ok": True}


def _users_out(user):
    """Список пользователей. Руководителю — с правами и проектами, остальным — только имена."""
    out = []
    for u in rows(CON, "SELECT id, login, name, role, perms, projects FROM users WHERE deleted_at IS NULL ORDER BY id"):
        x = {k: u[k] for k in ("id", "login", "name", "role")}
        if user.get("role") == "director":
            x["perms"] = sorted(user_perms(u))
            x["projects"] = user_projects(u)
        out.append(x)
    return out


@route("GET", "/api/users")
def api_users(con, user, body, q, h):
    return _users_out(user)


def _user_access(body, role):
    """Права и проекты из формы руководителя. None — значение не передано."""
    perms = projects = None
    if "perms" in body:
        need(isinstance(body["perms"], list), "Права — списком")
        bad = set(body["perms"]) - set(PERMS)
        need(not bad, "Неизвестные права: " + ", ".join(sorted(bad)))
        perms = json.dumps(sorted(set(body["perms"])))
    if "projects" in body:
        if body["projects"] is None:
            projects = ""
        else:
            ids = {p["id"] for p in projects_list()}
            sel = [int(x) for x in body["projects"]]
            need(sel, "Отметьте хотя бы один проект")
            need(set(sel) <= ids, "Проект не найден")
            projects = json.dumps(sorted(set(sel)))
    return perms, projects


@route("POST", "/api/users")
def api_user_create(con, user, body, q, h):
    require_role(user, "director")
    login = (body.get("login") or "").strip()
    need(re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", login or ""), "Логин: 3–32 латинских буквы, цифры, точка, дефис или подчёркивание")
    need(not row(CON, "SELECT 1 FROM users WHERE lower(login)=lower(?)", (login,)), "Пользователь с таким логином уже есть")
    need(body.get("role") in ("sales", "supply", "director"), "Укажите роль")
    pw = body.get("password") or ""
    need(len(pw) >= 6, "Пароль должен быть не короче 6 символов")
    perms, projects = _user_access(body, body["role"])
    salt = secrets.token_hex(8)
    cur = CON.execute("INSERT INTO users(login, name, role, pw_hash, salt, perms, projects) VALUES(?,?,?,?,?,?,?)",
                      (login, (body.get("name") or login).strip(), body["role"], db.hash_pw(pw, salt), salt, perms, projects or None))
    CON.commit()
    return {"id": cur.lastrowid}


@route("DELETE", r"/api/users/(\d+)")
def api_user_delete(con, user, body, q, h, uid):
    """Удаление: доступ закрывается сразу, имя остаётся в истории и документах; логин освобождается."""
    require_role(user, "director")
    need(uid != user["id"] and uid != user.get("impersonator_id"), "Нельзя удалить самого себя")
    u = row(CON, "SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (uid,))
    need(u, "Пользователь не найден")
    if u["role"] == "director":
        need(row(CON, "SELECT COUNT(*) AS n FROM users WHERE role='director' AND deleted_at IS NULL")["n"] > 1,
             "Нельзя удалить последнего руководителя")
    CON.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    CON.execute("UPDATE users SET deleted_at=?, login=?, name=? WHERE id=?",
                (now(), f"{u['login']}#удалён{uid}", f"{u['name']} (удалён)", uid))
    CON.commit()
    return {"ok": True}


@route("PUT", r"/api/users/(\d+)")
def api_user_update(con, user, body, q, h, uid):
    require_role(user, "director")
    u = row(CON, "SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (uid,))
    need(u, "Пользователь не найден")
    if body.get("name"):
        CON.execute("UPDATE users SET name=? WHERE id=?", (body["name"].strip(), uid))
    if body.get("login") and body["login"].strip() != u["login"]:
        login = body["login"].strip()
        need(re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", login), "Логин: 3–32 латинских буквы, цифры, точка, дефис или подчёркивание")
        need(not row(CON, "SELECT 1 FROM users WHERE lower(login)=lower(?) AND id<>?", (login, uid)), "Пользователь с таким логином уже есть")
        CON.execute("UPDATE users SET login=? WHERE id=?", (login, uid))
    if body.get("role"):
        need(body["role"] in ("sales", "supply", "director"), "Неверная роль")
        if uid == user["id"] and body["role"] != "director":
            raise ApiError("Нельзя снять с себя роль руководителя")
        CON.execute("UPDATE users SET role=? WHERE id=?", (body["role"], uid))
    perms, projects = _user_access(body, body.get("role") or u["role"])
    if perms is not None:
        CON.execute("UPDATE users SET perms=? WHERE id=?", (perms, uid))
    if projects is not None:
        CON.execute("UPDATE users SET projects=? WHERE id=?", (projects or None, uid))
    if body.get("password"):
        need(len(body["password"]) >= 6, "Пароль должен быть не короче 6 символов")
        salt = secrets.token_hex(8)
        CON.execute("UPDATE users SET pw_hash=?, salt=? WHERE id=?", (db.hash_pw(body["password"], salt), salt, uid))
        CON.execute("DELETE FROM sessions WHERE user_id=? AND impersonator_id IS NULL", (uid,))
    CON.commit()
    return {"ok": True}


@route("POST", r"/api/users/(\d+)/login-as")
def api_user_login_as(con, user, body, q, h, uid):
    """Руководитель входит в аккаунт менеджера без его пароля. Действия пишутся в историю с пометкой."""
    require_role(user, "director")
    need(not user.get("impersonator_id"), "Сначала вернитесь в свой аккаунт")
    need(uid != user["id"], "Это ваш аккаунт")
    u = row(CON, "SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (uid,))
    need(u, "Пользователь не найден")
    need(u["role"] != "director", "Входить можно только в аккаунты менеджеров")
    allowed = user_projects(u)
    pid = user["project_id"] if allowed is None or user["project_id"] in allowed else (allowed[0] if allowed else 1)
    token = secrets.token_hex(24)
    CON.execute("INSERT INTO sessions(token, user_id, created, project_id, impersonator_id) VALUES(?,?,?,?,?)",
                (token, uid, now(), pid, user["id"]))
    CON.execute("DELETE FROM sessions WHERE token=?", (h.token,))
    CON.commit()
    h.set_cookie = f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"
    return {"ok": True, "name": u["name"]}


@route("POST", "/api/login-back")
def api_login_back(con, user, body, q, h):
    """Возврат руководителя из аккаунта менеджера в свой."""
    need(user.get("impersonator_id"), "Вы и так в своём аккаунте")
    d = row(CON, "SELECT * FROM users WHERE id=? AND deleted_at IS NULL", (user["impersonator_id"],))
    need(d, "Аккаунт руководителя не найден — войдите заново")
    token = secrets.token_hex(24)
    CON.execute("INSERT INTO sessions(token, user_id, created, project_id) VALUES(?,?,?,?)",
                (token, d["id"], now(), user["project_id"]))
    CON.execute("DELETE FROM sessions WHERE token=?", (h.token,))
    CON.commit()
    h.set_cookie = f"sid={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000"
    return {"ok": True}


HIST_SQL = ("SELECT h.*, u.name || CASE WHEN b.name IS NOT NULL THEN ' (вход руководителя ' || b.name || ')' ELSE '' END AS user"
            " FROM history h LEFT JOIN users u ON u.id=h.user_id LEFT JOIN users b ON b.id=h.by_user_id")


def _history(con, entity, eid):
    return rows(con, HIST_SQL + " WHERE entity=? AND entity_id=? ORDER BY h.id DESC", (entity, eid))


@route("GET", "/api/history")
def api_history(con, user, body, q, h):
    ent = q.get("entity", [None])[0]
    if ent:
        return _history(con, ent, int(q.get("id", ["0"])[0]))
    return rows(con, HIST_SQL + " ORDER BY h.id DESC LIMIT 300")


# ===================== HTTP =====================
MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
        ".json": "application/json", ".webmanifest": "application/manifest+json", ".ico": "image/x-icon"}


class Ctx:
    """Контекст запроса, общий для встроенного сервера и WSGI."""
    def __init__(self, token, secure):
        self.token, self.secure, self.set_cookie = token, secure, None


def _json(code, payload, extra=None):
    data = json.dumps(payload, ensure_ascii=False, default=str).encode()
    return code, "application/json; charset=utf-8", data, extra or {}


def _static(path):
    if path in ("/", ""):
        path = "/index.html"
    full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
    if not full.startswith(STATIC) or not os.path.isfile(full):
        full = os.path.join(STATIC, "index.html")
    with open(full, "rb") as f:
        return 200, MIME.get(os.path.splitext(full)[1], "application/octet-stream"), f.read(), {}


def dispatch(method, raw_path, cookie_header, body_bytes, secure=False):
    """Обрабатывает запрос; возвращает (код, content-type, тело, доп. заголовки)."""
    url = urlparse(raw_path)
    if not url.path.startswith("/api/"):
        if method != "GET":
            return _json(405, {"error": "Method not allowed"})
        return _static(url.path)
    q = parse_qs(url.query)
    body = {}
    if body_bytes:
        try:
            body = json.loads(body_bytes.decode("utf-8"))
        except ValueError:
            return _json(400, {"error": "Некорректный JSON"})
    cookie = SimpleCookie(cookie_header or "")
    ctx = Ctx(cookie["sid"].value if "sid" in cookie else None, secure)
    for m, rx, fn, auth, perm in ROUTES:
        if m != method:
            continue
        mt = rx.match(url.path)
        if not mt:
            continue
        with LOCK:
            con = CON
            try:
                user = None
                if auth:
                    user = row(CON, "SELECT u.id, u.login, u.name, u.role, u.perms, u.projects, s.project_id, s.impersonator_id"
                               " FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND u.deleted_at IS NULL", (ctx.token or "",))
                    if not user:
                        return _json(401, {"error": "Требуется вход"})
                    allowed = user_projects(user)
                    pid = user["project_id"] or 1
                    if allowed is not None and pid not in allowed:
                        ok = [p["id"] for p in projects_list() if p["id"] in allowed]
                        if not ok:
                            return _json(403, {"error": "Нет доступа ни к одному проекту. Обратитесь к руководителю."})
                        pid = ok[0]
                        CON.execute("UPDATE sessions SET project_id=? WHERE token=?", (pid, ctx.token))
                        CON.commit()
                    con = project_con(pid)
                    user["project_id"] = 1 if con is CON else pid
                    if perm:
                        require_perm(user, perm)
                args = [int(g) for g in mt.groups()]
                res = fn(con, user, body, q, ctx, *args)
                cookie_out = ctx.set_cookie
                if cookie_out and secure:
                    cookie_out += "; Secure"
                if isinstance(res, Binary):
                    return 200, res.ctype, res.data, {"Content-Disposition": f'attachment; filename="{res.filename}"'}
                return _json(200, res, {"Set-Cookie": cookie_out} if cookie_out else None)
            except ApiError as e:
                con.rollback()
                CON.rollback()
                return _json(e.code, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                con.rollback()
                CON.rollback()
                traceback.print_exc()
                return _json(500, {"error": f"Внутренняя ошибка: {e}"})
    return _json(404, {"error": "Не найдено"})


SECURITY_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin"}


class Handler(BaseHTTPRequestHandler):
    server_version = "SalesControl/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("APP_QUIET"):
            return
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _handle(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        secure = self.headers.get("X-Forwarded-Proto") == "https"
        code, ctype, data, extra = dispatch(method, self.path, self.headers.get("Cookie"), body, secure)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in {**SECURITY_HEADERS, **extra}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")


def open_db(path=None, password_file=None):
    """Открывает базу и выполняет начальную настройку (используется и WSGI)."""
    global CON, CORE_PATH
    for c in PROJECT_CONS.values():
        c.close()
    PROJECT_CONS.clear()
    CORE_PATH = os.path.abspath(path or db.DB_PATH) if path != ":memory:" else ":memory:"
    CON = db.connect(CORE_PATH)
    db.init(CON, password_file=password_file)
    return CON


def main():
    global CON
    ap = argparse.ArgumentParser(description="Контроль продаж, снабжения и складов")
    ap.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    ap.add_argument("--db", default=None, help="путь к файлу базы SQLite")
    ap.add_argument("--demo", action="store_true", help="заполнить пустую базу демонстрационными данными")
    a = ap.parse_args()
    open_db(a.db)
    if a.demo:
        import demo
        if demo.seed(CON):
            print("Демонстрационные данные загружены.")
        else:
            print("База не пустая — демо-данные не загружались.")
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Сервер запущен: http://localhost:{a.port}  (в локальной сети — по IP этого компьютера)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
