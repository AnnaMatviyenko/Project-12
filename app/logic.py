"""Все расчёты: заявки, заказы, остатки, долги, прибыль, «Требует внимания».

Расчёт делается «снимком» (Snap) по всей базе: при объёме до 1000 заявок в год
это занимает миллисекунды и гарантирует, что все экраны видят согласованные цифры.
"""
import os
from collections import OrderedDict, defaultdict
from datetime import date, timedelta

from db import get_settings, now_ts, rows

EPS = 0.005

ORDER_STATUSES = {
    "new": "Новая", "calc": "Расчёт", "spec": "На спецификации", "reserve": "Резерв",
    "partial": "Частично отгружена", "shipped": "Отгружена", "closed": "Закрыта (оплачена)",
    "cancelled": "Отменена",
}
ORDER_MANUAL = ["new", "calc", "spec", "reserve", "cancelled"]
PO_STATUSES = {
    "draft": "Черновик", "spec": "На спецификации", "ordered": "Заказан",
    "partial": "Частично получен", "received": "Получен", "cancelled": "Отменён",
}
PO_MANUAL = ["draft", "spec", "ordered", "cancelled"]
SPEC_STATUSES = {
    "draft": "Готовится", "sent": "Отправлена на подпись", "signed": "Подписана",
    "not_required": "Не требуется", "annulled": "Аннулирована",
}
SPEC_OK = ("signed", "not_required")
TRANSFER_STATUSES = {"transit": "В пути", "received": "Принято", "cancelled": "Отменено"}
EXPENSE_TYPES = OrderedDict([
    ("transfer_delivery", "Доставка при перемещении"),
    ("delivery_contractor", "Доставка подрядчику"),
    ("delivery_supplier", "Доставка от поставщика"),
    ("loading", "Погрузка / разгрузка"),
    ("storage", "Хранение"),
    ("bank_fee", "Банковская комиссия"),
    ("other", "Прочие расходы"),
])
EXPENSE_MANUAL = [k for k in EXPENSE_TYPES if k != "transfer_delivery"]
SHIPMENT_DOCS = [("proxy", "Доверенность"), ("ttn", "ТТН"), ("invoice", "Накладная"), ("esf", "ЭСФ")]
SOURCE_LABELS = {"manual": "Вручную", "1c": "1С"}


def get_today():
    t = os.environ.get("APP_TODAY")
    return date.fromisoformat(t) if t else date.today()


def d(s):
    if not s:
        return None
    if isinstance(s, date):
        return s
    return date.fromisoformat(str(s)[:10])


def business_days_between(a, b):
    """Количество рабочих дней (пн–пт) в интервале (a, b]."""
    if a >= b:
        return 0
    n, cur = 0, a
    while cur < b:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


def r2(x):
    return round(x + 0.0, 2)


class Snap:
    def __init__(self, con, today=None):
        self.con = con
        self.today = today or get_today()
        self.settings = get_settings(con)
        self.products = {p["id"]: p for p in rows(con, "SELECT * FROM products ORDER BY name")}
        self.warehouses = {w["id"]: w for w in rows(con, "SELECT * FROM warehouses ORDER BY name")}
        self.cps = {c["id"]: c for c in rows(con, "SELECT * FROM counterparties ORDER BY name")}
        self.users = {u["id"]: u for u in rows(con, "SELECT id, login, name, role FROM users")}
        self.specs = {s["id"]: s for s in rows(con, "SELECT * FROM specs")}
        self.orders = {o["id"]: o for o in rows(con, "SELECT * FROM orders")}
        self.order_lines = rows(con, "SELECT * FROM order_lines ORDER BY order_id, pos, id")
        self.pos = {p["id"]: p for p in rows(con, "SELECT * FROM purchase_orders")}
        self.po_lines = rows(con, "SELECT * FROM po_lines ORDER BY po_id, pos, id")
        self.shipments = {s["id"]: s for s in rows(con, "SELECT * FROM shipments ORDER BY doc_date, id")}
        self.shipment_lines = rows(con, "SELECT * FROM shipment_lines ORDER BY shipment_id, id")
        self.receipts = {r["id"]: r for r in rows(con, "SELECT * FROM receipts ORDER BY doc_date, id")}
        self.receipt_lines = rows(con, "SELECT * FROM receipt_lines ORDER BY receipt_id, id")
        self.payments = rows(con, "SELECT * FROM payments ORDER BY date, id")
        self.stock = {(s["warehouse_id"], s["product_id"]): s["qty"] for s in rows(con, "SELECT * FROM stock")}
        self.snap_at = {r["warehouse_id"]: r["at"] for r in rows(con, "SELECT * FROM stock_snap")}
        self.transfers = {t["id"]: t for t in rows(con, "SELECT * FROM transfers ORDER BY date, id")}
        self.transfer_lines = rows(con, "SELECT * FROM transfer_lines ORDER BY transfer_id, id")
        self.manual_expenses = rows(con, "SELECT * FROM expenses ORDER BY date, id")
        self.docs_from = self.settings.get("docs_control_from") or "0000-00-00"
        self._compute_shipments()
        self._compute_receipts()
        self._compute_customer_ledger()
        self._compute_orders()
        self._compute_pos()
        self._compute_supplier_ledger()
        self._compute_specs()
        self._compute_transfers()
        self._compute_on_hand()
        self._compute_stock()
        self._compute_expenses()

    # ---------- отгрузки и приходы ----------
    def _compute_shipments(self):
        for s in self.shipments.values():
            s["lines"] = []
            s["amount"] = 0.0
        for l in self.shipment_lines:
            s = self.shipments.get(l["shipment_id"])
            if s:
                s["lines"].append(l)
                s["amount"] += l["amount"] or 0
        esf_days = int(self.settings.get("threshold_esf_days", 10))
        for s in self.shipments.values():
            cp = self.cps.get(s["counterparty_id"])
            defer = cp["deferral_days"] if cp else 0
            s["due_date"] = (d(s["doc_date"]) + timedelta(days=defer or 0)).isoformat()
            s["amount"] = r2(s["amount"])
            s["source"] = s.get("source") or "1c"
            s["source_label"] = SOURCE_LABELS.get(s["source"], s["source"])
            s["esf_due"] = (d(s["doc_date"]) + timedelta(days=esf_days)).isoformat()
            s["docs_missing"] = [label for k, label in SHIPMENT_DOCS if not (s.get(k + "_no") and s.get(k + "_date"))]
            s["docs_complete"] = not s["docs_missing"]
            s["docs_controlled"] = s["doc_date"] >= self.docs_from

    def _compute_receipts(self):
        for r in self.receipts.values():
            r["lines"] = []
            r["amount"] = 0.0
        for l in self.receipt_lines:
            r = self.receipts.get(l["receipt_id"])
            if r:
                r["lines"].append(l)
                r["amount"] += l["amount"] or 0
        for r in self.receipts.values():
            cp = self.cps.get(r["counterparty_id"])
            defer = cp["deferral_days"] if cp else 0
            r["due_date"] = (d(r["doc_date"]) + timedelta(days=defer or 0)).isoformat()
            r["amount"] = r2(r["amount"])
            r["source"] = r.get("source") or "1c"
            r["source_label"] = SOURCE_LABELS.get(r["source"], r["source"])

    # ---------- распределение оплат ----------
    @staticmethod
    def _allocate(items, payments, target_resolver):
        """items: list of dict(key, amount, due, ...). Возвращает (paid_by_key, unapplied).

        Сначала применяются оплаты с явным основанием (target), остаток и оплаты
        без основания распределяются FIFO по сроку оплаты.
        """
        outstanding = {it["key"]: it["amount"] for it in items}
        paid = defaultdict(float)
        order = sorted(items, key=lambda it: (it["due"], it.get("date", ""), it["key"]))
        pool = 0.0
        for p in payments:
            amt = p["amount"]
            keys = target_resolver(p)
            for k in keys:
                if amt <= EPS:
                    break
                take = min(amt, max(0.0, outstanding.get(k, 0)))
                outstanding[k] = outstanding.get(k, 0) - take
                paid[k] += take
                amt -= take
            pool += amt
        for it in order:
            if pool <= EPS:
                break
            k = it["key"]
            take = min(pool, max(0.0, outstanding[k]))
            outstanding[k] -= take
            paid[k] += take
            pool -= take
        return paid, r2(pool)

    def _compute_customer_ledger(self):
        by_cp = defaultdict(list)
        for s in self.shipments.values():
            if s["counterparty_id"]:
                by_cp[s["counterparty_id"]].append(s)
        pays = defaultdict(list)
        for p in self.payments:
            if p["direction"] == "in":
                pays[p["counterparty_id"]].append(p)
        self.customer_advance = {}
        for cp_id in set(by_cp) | set(pays):
            ships = by_cp.get(cp_id, [])
            items = [{"key": s["id"], "amount": s["amount"], "due": s["due_date"], "date": s["doc_date"]} for s in ships]
            ship_ids = {s["id"] for s in ships}

            def resolver(p, ships=ships, ship_ids=ship_ids):
                if p["target_type"] == "shipment" and p["target_id"] in ship_ids:
                    return [p["target_id"]]
                if p["target_type"] == "order":
                    return [s["id"] for s in sorted(ships, key=lambda s: s["due_date"]) if s["order_id"] == p["target_id"]]
                return []

            paid, adv = self._allocate(items, pays.get(cp_id, []), resolver)
            self.customer_advance[cp_id] = adv
            for s in ships:
                s["paid"] = r2(paid.get(s["id"], 0))
        for s in self.shipments.values():
            s.setdefault("paid", 0.0)
            s["debt"] = r2(s["amount"] - s["paid"])
            s["overdue"] = s["debt"] > EPS and d(s["due_date"]) < self.today
            s["overdue_days"] = (self.today - d(s["due_date"])).days if s["overdue"] else 0

    # ---------- заявки ----------
    def _compute_orders(self):
        shipped = defaultdict(float)       # (order_id, product_id) -> qty
        for l in self.shipment_lines:
            s = self.shipments.get(l["shipment_id"])
            if s and s["order_id"]:
                shipped[(s["order_id"], l["product_id"])] += l["qty"]
        for o in self.orders.values():
            o["lines"] = []
        for l in self.order_lines:
            o = self.orders.get(l["order_id"])
            if o:
                o["lines"].append(l)
        for o in self.orders.values():
            cancelled = o["status"] == "cancelled"
            left = dict()
            for l in o["lines"]:
                key = (o["id"], l["product_id"])
                if key not in left:
                    left[key] = shipped.get(key, 0.0)
                take = min(l["qty"], left[key])
                left[key] -= take
                l["shipped"] = take
            # излишки отгрузки сверх заказанного — на последнюю строку позиции
            for key, extra in left.items():
                if extra > EPS:
                    ls = [l for l in o["lines"] if l["product_id"] == key[1]]
                    ls[-1]["shipped"] += extra
            tot = dict(qty=0.0, shipped=0.0, remaining=0.0, reserved=0.0, amount=0.0, cost=0.0)
            for l in o["lines"]:
                l["remaining"] = 0.0 if cancelled else max(0.0, l["qty"] - l["shipped"])
                l["reserved_eff"] = 0.0 if cancelled else min(l["remaining"], max(0.0, l["reserved_qty"] - l["shipped"]))
                l["unreserved"] = l["remaining"] - l["reserved_eff"]
                l["amount"] = r2(l["qty"] * l["sale_price"])
                l["margin"] = r2((l["sale_price"] - l["purchase_price"]) * l["qty"])
                l["margin_pct"] = r2((l["sale_price"] / l["purchase_price"] - 1) * 100) if l["purchase_price"] else None
                l["below_cost"] = l["sale_price"] < l["purchase_price"] - EPS
                tot["qty"] += l["qty"]
                tot["shipped"] += l["shipped"]
                tot["remaining"] += l["remaining"]
                tot["reserved"] += l["reserved_eff"]
                tot["amount"] += l["amount"]
                tot["cost"] += l["purchase_price"] * l["qty"]
            o["total_qty"] = tot["qty"]
            o["total_shipped"] = tot["shipped"]
            o["total_remaining"] = tot["remaining"]
            o["total_reserved"] = tot["reserved"]
            o["amount"] = r2(tot["amount"])
            o["plan_profit"] = r2(tot["amount"] - tot["cost"])
            ships = [s for s in self.shipments.values() if s["order_id"] == o["id"]]
            o["shipped_amount"] = r2(sum(s["amount"] for s in ships))
            o["paid"] = r2(sum(s["paid"] for s in ships))
            o["debt"] = r2(sum(s["debt"] for s in ships))
            o["shipment_ids"] = [s["id"] for s in ships]
            all_shipped = tot["qty"] > 0 and all(l["shipped"] >= l["qty"] - EPS for l in o["lines"])
            if cancelled:
                st = "cancelled"
            elif all_shipped:
                st = "closed" if o["debt"] <= EPS else "shipped"
            elif tot["shipped"] > EPS:
                st = "partial"
            else:
                st = o["status"]
            o["eff_status"] = st
            o["active"] = st not in ("cancelled", "closed", "shipped")
            spec = self.specs.get(o["spec_id"])
            o["spec_ok"] = bool(spec and spec["status"] in SPEC_OK)
            o["contractor_eff"] = o.get("contractor_id") or o["customer_id"]
            o["warnings"] = self._order_warnings(o)
        for s in self.shipments.values():
            o = self.orders.get(s["order_id"])
            s["contractor_id"] = o["contractor_eff"] if o else s["counterparty_id"]
            s["curator"] = o.get("curator") if o else ""

    def _order_warnings(self, o):
        w = []
        if any(l["below_cost"] for l in o["lines"]):
            w.append("Цена продажи ниже закупа")
        if not o["spec_ok"] and (o["total_reserved"] > EPS or o["total_shipped"] > EPS):
            w.append("Нет подписанной спецификации при резерве/отгрузке")
        return w

    # ---------- заказы поставщикам ----------
    def _compute_pos(self):
        received = defaultdict(float)
        for l in self.receipt_lines:
            r = self.receipts.get(l["receipt_id"])
            if r and r["po_id"]:
                received[(r["po_id"], l["product_id"])] += l["qty"]
        for p in self.pos.values():
            p["lines"] = []
        for l in self.po_lines:
            p = self.pos.get(l["po_id"])
            if p:
                p["lines"].append(l)
        for p in self.pos.values():
            cancelled = p["status"] == "cancelled"
            counts = p["status"] not in ("draft", "cancelled")
            left = {}
            for l in p["lines"]:
                key = (p["id"], l["product_id"])
                if key not in left:
                    left[key] = received.get(key, 0.0)
                take = min(l["qty"], left[key])
                left[key] -= take
                l["received"] = take
            for key, extra in left.items():
                if extra > EPS:
                    ls = [l for l in p["lines"] if l["product_id"] == key[1]]
                    ls[-1]["received"] += extra
            tq = tr = am = 0.0
            for l in p["lines"]:
                l["remaining"] = max(0.0, l["qty"] - l["received"])
                l["expected"] = l["remaining"] if counts else 0.0
                l["amount"] = r2(l["qty"] * l["price"])
                tq += l["qty"]
                tr += l["received"]
                am += l["amount"]
            p["total_qty"], p["total_received"], p["amount"] = tq, tr, r2(am)
            p["total_remaining"] = max(0.0, tq - tr)
            all_recv = tq > 0 and all(l["received"] >= l["qty"] - EPS for l in p["lines"])
            if cancelled:
                st = "cancelled"
            elif all_recv:
                st = "received"
            elif tr > EPS:
                st = "partial"
            else:
                st = p["status"]
            p["eff_status"] = st
            p["active"] = st not in ("cancelled", "received")
            p["receipt_ids"] = [r["id"] for r in self.receipts.values() if r["po_id"] == p["id"]]
            spec = self.specs.get(p["spec_id"])
            p["spec_ok"] = bool(spec and spec["status"] in SPEC_OK)
            p["late"] = (p["active"] and p["status"] != "draft" and p["expected_date"]
                         and d(p["expected_date"]) < self.today and p["total_remaining"] > EPS)

    # ---------- обязательства перед поставщиками ----------
    def _compute_supplier_ledger(self):
        items_by_cp = defaultdict(list)
        self.supplier_items = []
        # предоплаты
        for p in self.pos.values():
            if p["status"] == "cancelled" or not p["prepay_date"] or not (p["prepay_amount"] or 0) > 0:
                continue
            it = {"key": ("po", p["id"]), "kind": "prepay", "amount": r2(p["prepay_amount"]), "due": p["prepay_date"],
                  "date": p["prepay_date"], "cp": p["supplier_id"], "po_id": p["id"],
                  "doc": f"Предоплата по {p['number']}"}
            items_by_cp[p["supplier_id"]].append(it)
        # приходы (за вычетом части, покрытой предоплатой своего заказа)
        coverage = {p["id"]: (p["prepay_amount"] or 0) if (p["prepay_date"] and p["status"] != "cancelled") else 0
                    for p in self.pos.values()}
        for r in sorted(self.receipts.values(), key=lambda r: (r["doc_date"], r["id"])):
            amt = r["amount"]
            if r["po_id"] and coverage.get(r["po_id"], 0) > 0:
                c = min(coverage[r["po_id"]], amt)
                coverage[r["po_id"]] -= c
                amt -= c
            r["net_amount"] = r2(amt)
            if r["counterparty_id"]:
                items_by_cp[r["counterparty_id"]].append({
                    "key": ("receipt", r["id"]), "kind": "receipt", "amount": r2(amt), "due": r["due_date"],
                    "date": r["doc_date"], "cp": r["counterparty_id"], "po_id": r["po_id"], "receipt_id": r["id"],
                    "doc": f"Приход {r['doc_no']} от {fmt(r['doc_date'])}"})
        pays = defaultdict(list)
        for p in self.payments:
            if p["direction"] == "out":
                pays[p["counterparty_id"]].append(p)
        self.supplier_advance = {}
        for cp_id in set(items_by_cp) | set(pays):
            items = items_by_cp.get(cp_id, [])

            def resolver(p, items=items):
                if p["target_type"] == "receipt":
                    return [("receipt", p["target_id"])]
                if p["target_type"] == "po":
                    ks = [("po", p["target_id"])] if any(i["key"] == ("po", p["target_id"]) for i in items) else []
                    ks += [i["key"] for i in sorted(items, key=lambda i: i["due"]) if i["kind"] == "receipt" and i["po_id"] == p["target_id"]]
                    return ks
                return []

            paid, adv = self._allocate(items, pays.get(cp_id, []), resolver)
            self.supplier_advance[cp_id] = adv
            for it in items:
                it["paid"] = r2(paid.get(it["key"], 0))
                it["debt"] = r2(it["amount"] - it["paid"])
                has_receipts = it["kind"] == "prepay" and bool(self.pos[it["po_id"]]["receipt_ids"])
                it["counted"] = it["kind"] == "receipt" or d(it["due"]) <= self.today or has_receipts
                it["overdue"] = it["debt"] > EPS and d(it["due"]) < self.today
                it["overdue_days"] = (self.today - d(it["due"])).days if it["overdue"] else 0
                self.supplier_items.append(it)
        for r in self.receipts.values():
            it = next((i for i in self.supplier_items if i["key"] == ("receipt", r["id"])), None)
            r["paid"] = it["paid"] if it else 0.0
            r["debt"] = it["debt"] if it else r.get("net_amount", r["amount"])

    # ---------- спецификации: подписание и оригиналы ----------
    def _compute_specs(self):
        lim = int(self.settings.get("threshold_spec_original", 14))
        for sp in self.specs.values():
            sp["original_missing"] = sp["status"] == "signed" and not sp.get("original_date")
            days = (self.today - d(sp["signed_date"])).days if sp.get("signed_date") else None
            sp["original_wait_days"] = days if sp["original_missing"] else None
            sp["original_overdue"] = bool(sp["original_missing"] and days is not None and days > lim
                                          and sp["signed_date"] >= self.docs_from)

    # ---------- перемещения ----------
    def _compute_transfers(self):
        for t in self.transfers.values():
            t["lines"] = []
        for l in self.transfer_lines:
            t = self.transfers.get(l["transfer_id"])
            if t:
                t["lines"].append(l)
        for t in self.transfers.values():
            t["status_label"] = TRANSFER_STATUSES.get(t["status"], t["status"])
            t["total_qty"] = sum(l["qty"] for l in t["lines"])
            t["total_received"] = sum((l["qty_received"] or 0) for l in t["lines"]) if t["status"] == "received" else 0.0
            t["ttn_missing"] = not (t.get("ttn_no") and t.get("ttn_date"))
            t["days_in_transit"] = (self.today - d(t["date"])).days if t["status"] == "transit" else None

    # ---------- фактический остаток: снимок 1С + движения после него ----------
    def _after_snap(self, wid, doc_date, created_at=None):
        """Документ не учтён в снимке остатков 1С: дата позже даты загрузки,
        или та же дата, но внесён в приложении после загрузки."""
        at = self.snap_at.get(wid)
        if not at:
            return True
        if doc_date > at[:10]:
            return True
        return bool(doc_date == at[:10] and created_at and created_at >= at)

    def _compute_on_hand(self):
        self.moves = []

        def move(wid, pid, q, kind, when, created, doc, link):
            if wid is None or not when:
                return
            m = dict(warehouse_id=wid, product_id=pid, qty=q, kind=kind, date=when, doc=doc, link=link)
            m["counted"] = self._after_snap(wid, when, created)
            self.moves.append(m)

        for l in self.shipment_lines:
            s = self.shipments.get(l["shipment_id"])
            if s:
                move(s["warehouse_id"], l["product_id"], -l["qty"], "shipment", s["doc_date"],
                     s.get("created_at") if s["source"] == "manual" else None,
                     f"Отгрузка {s['doc_no']}", f"#/shipments/{s['id']}")
        for l in self.receipt_lines:
            r = self.receipts.get(l["receipt_id"])
            if r:
                move(r["warehouse_id"], l["product_id"], l["qty"], "receipt", r["doc_date"],
                     r.get("created_at") if r["source"] == "manual" else None,
                     f"Приход {r['doc_no']}", f"#/receipts/{r['id']}")
        for t in self.transfers.values():
            if t["status"] == "cancelled":
                continue
            for l in t["lines"]:
                move(t["from_wh"], l["product_id"], -l["qty"], "transfer_out", t["date"], t.get("created_at"),
                     f"Перемещение {t['number']}", f"#/transfers/{t['id']}")
                if t["status"] == "received":
                    move(t["to_wh"], l["product_id"], l["qty_received"] or 0, "transfer_in", t["received_date"],
                         t.get("received_at"), f"Перемещение {t['number']}", f"#/transfers/{t['id']}")
        self.on_hand = defaultdict(float)
        for k, q in self.stock.items():
            self.on_hand[k] += q
        for m in self.moves:
            if m["counted"]:
                self.on_hand[(m["warehouse_id"], m["product_id"])] += m["qty"]

    # ---------- остатки ----------
    CELL_KEYS = ("on_hand", "reserved", "demand", "expected", "expected_ok", "delayed", "in_transit",
                 "shipped", "received", "moved_in", "moved_out")

    def default_period(self):
        return self.today.replace(day=1).isoformat(), self.today.isoformat()

    def _compute_stock(self, date_from=None, date_to=None):
        if not date_from or not date_to:
            df, dt = self.default_period()
            date_from, date_to = date_from or df, date_to or dt
        self.period = (date_from, date_to)
        cell = lambda: {k: 0.0 for k in self.CELL_KEYS}
        grid = defaultdict(cell)
        for (w, p), q in self.on_hand.items():
            grid[(w, p)]["on_hand"] += q
        for o in self.orders.values():
            if o["eff_status"] == "cancelled":
                continue
            for l in o["lines"]:
                c = grid[(o["warehouse_id"], l["product_id"])]
                c["reserved"] += l["reserved_eff"]
                c["demand"] += l["unreserved"]
        for p in self.pos.values():
            for l in p["lines"]:
                if l["expected"] > EPS:
                    c = grid[(p["warehouse_id"], l["product_id"])]
                    c["expected"] += l["expected"]
                    c["delayed" if p["late"] else "expected_ok"] += l["expected"]
        for t in self.transfers.values():
            if t["status"] == "transit":
                for l in t["lines"]:
                    grid[(t["to_wh"], l["product_id"])]["in_transit"] += l["qty"]
        field = {"shipment": "shipped", "receipt": "received", "transfer_in": "moved_in", "transfer_out": "moved_out"}
        for m in self.moves:
            if date_from <= m["date"] <= date_to:
                grid[(m["warehouse_id"], m["product_id"])][field[m["kind"]]] += abs(m["qty"])
        self.stock_rows = []
        for pid, prod in self.products.items():
            per_wh = []
            tot = cell()
            for wid, wh in self.warehouses.items():
                c = grid.get((wid, pid), cell())
                rec = self._derive(c)
                rec.update(warehouse_id=wid, warehouse=wh["name"])
                per_wh.append(rec)
                for k in tot:
                    tot[k] += c[k]
            t = self._derive(tot)
            t["reorder"] = max(0.0, (prod["min_stock"] or 0) - t["forecast"])
            t["deficit"] = t["free_after"] < -EPS and t["forecast"] < -EPS
            shortage_wh = [x for x in per_wh if x["deficit"]]
            self.stock_rows.append(dict(product_id=pid, code=prod["code"], name=prod["name"], unit=prod["unit"],
                                        min_stock=prod["min_stock"], total=t, warehouses=per_wh,
                                        deficit_any=t["deficit"] or bool(shortage_wh),
                                        shortage=max([-t["forecast"]] + [-x["forecast"] for x in shortage_wh] + [0.0])))

    @staticmethod
    def _derive(c):
        r = dict(c)
        r["available"] = c["on_hand"] - c["reserved"]                     # «Свободно»
        r["free_after"] = r["available"] - c["demand"]
        r["forecast"] = r["free_after"] + c["expected"] + c["in_transit"]
        r["shortage"] = max(0.0, c["reserved"] + c["demand"] - c["on_hand"])   # «Не хватает»
        r["shortage_after"] = max(0.0, -r["forecast"])                        # «Не хватает с учётом приходов»
        r["deficit"] = r["free_after"] < -EPS and r["forecast"] < -EPS
        return r

    def stock_table(self, date_from=None, date_to=None):
        self._compute_stock(date_from, date_to)
        return self.stock_rows

    def product_card(self, pid, date_from=None, date_to=None):
        rows_ = self.stock_table(date_from, date_to)
        r = next((x for x in rows_ if x["product_id"] == pid), None)
        if not r:
            return None
        cp = lambda i: self.cps.get(i, {}).get("name")
        reserves = []
        for o in self.orders.values():
            if not o["active"]:
                continue
            for l in o["lines"]:
                if l["product_id"] == pid and (l["reserved_eff"] > EPS or l["unreserved"] > EPS):
                    reserves.append(dict(warehouse_id=o["warehouse_id"], warehouse=self.warehouses.get(o["warehouse_id"], {}).get("name"),
                                         order_id=o["id"], number=o["number"], customer=cp(o["customer_id"]),
                                         contractor=cp(o["contractor_eff"]), curator=o.get("curator") or "",
                                         desired_date=o["desired_date"], reserved=l["reserved_eff"], unreserved=l["unreserved"]))
        reserves.sort(key=lambda x: (x["desired_date"] is None, x["desired_date"] or "", x["number"]))
        f, t = self.period
        moves = [dict(m, warehouse=self.warehouses.get(m["warehouse_id"], {}).get("name"))
                 for m in self.moves if m["product_id"] == pid and f <= m["date"] <= t]
        moves.sort(key=lambda m: m["date"], reverse=True)
        return dict(r, product=self.products[pid], reserves=reserves, moves=moves, period=dict(date_from=f, date_to=t),
                    snap_at={self.warehouses[w]["name"]: a for w, a in self.snap_at.items() if w in self.warehouses})

    def available_for(self, warehouse_id, product_id, exclude_line_id=None):
        """Доступно к резерву на складе (фактический остаток − резерв других строк)."""
        on_hand = self.on_hand.get((warehouse_id, product_id), 0.0)
        reserved = 0.0
        for o in self.orders.values():
            if o["warehouse_id"] != warehouse_id or o["eff_status"] == "cancelled":
                continue
            for l in o["lines"]:
                if l["product_id"] == product_id and l["id"] != exclude_line_id:
                    reserved += l["reserved_eff"]
        return on_hand - reserved

    # ---------- прибыль ----------
    def shipment_profit_lines(self):
        out = []
        for l in self.shipment_lines:
            s = self.shipments.get(l["shipment_id"])
            if not s:
                continue
            o = self.orders.get(s["order_id"])
            pp, estimated = None, False
            if o:
                ol = next((x for x in o["lines"] if x["product_id"] == l["product_id"]), None)
                if ol:
                    pp = ol["purchase_price"]
            if pp is None:
                prod = self.products.get(l["product_id"])
                pp = prod["purchase_price"] if prod else 0.0
                estimated = True
            revenue = l["amount"] or 0.0
            out.append(dict(shipment_id=s["id"], date=s["doc_date"], doc_no=s["doc_no"], order_id=s["order_id"],
                            counterparty_id=s["counterparty_id"], product_id=l["product_id"], qty=l["qty"],
                            revenue=revenue, profit_calc=r2(revenue - pp * l["qty"]),
                            profit_1c=r2(revenue - l["cost"]) if l["cost"] is not None else None,
                            estimated=estimated))
        return out

    # ---------- дополнительные расходы ----------
    def _compute_expenses(self):
        self.expenses = []
        for e in self.manual_expenses:
            self.expenses.append(dict(e, source="manual", transfer_id=None))
        for t in self.transfers.values():
            if t["status"] != "cancelled" and (t["delivery_cost"] or 0) > EPS:
                self.expenses.append(dict(id=None, transfer_id=t["id"], date=t["date"], type="transfer_delivery",
                                          amount=t["delivery_cost"], warehouse_id=t["to_wh"], order_id=t["order_id"],
                                          doc_no=t.get("ttn_no") or t["number"], doc_date=t.get("ttn_date"),
                                          comment=f"Перемещение {t['number']}", source="transfer"))
        for e in self.expenses:
            e["type_label"] = EXPENSE_TYPES.get(e["type"], e["type"])
        by_order = defaultdict(float)
        for e in self.expenses:
            if e["order_id"]:
                by_order[e["order_id"]] += e["amount"]
        for o in self.orders.values():
            o["expenses_total"] = r2(by_order.get(o["id"], 0.0))
            o["plan_profit_after"] = r2(o["plan_profit"] - o["expenses_total"])

    def expenses_in(self, date_from, date_to):
        return [e for e in self.expenses if date_from <= e["date"] <= date_to]

    def expenses_summary(self, date_from, date_to):
        items = self.expenses_in(date_from, date_to)
        by_type = OrderedDict((k, 0.0) for k in EXPENSE_TYPES)
        for e in items:
            by_type[e["type"]] = by_type.get(e["type"], 0.0) + e["amount"]
        return dict(total=r2(sum(e["amount"] for e in items)),
                    by_type=[dict(type=k, label=EXPENSE_TYPES.get(k, k), amount=r2(v)) for k, v in by_type.items() if v],
                    linked=r2(sum(e["amount"] for e in items if e["order_id"])),
                    general=r2(sum(e["amount"] for e in items if not e["order_id"])))

    def dashboard(self, date_from, date_to):
        lines = [x for x in self.shipment_profit_lines() if date_from <= x["date"] <= date_to]
        profit_calc = r2(sum(x["profit_calc"] for x in lines))
        with_1c = [x for x in lines if x["profit_1c"] is not None]
        profit_1c = r2(sum(x["profit_1c"] for x in with_1c)) if with_1c else None
        profit_calc_same = r2(sum(x["profit_calc"] for x in with_1c))
        revenue = r2(sum(x["revenue"] for x in lines))
        recv = [s for s in self.shipments.values() if s["debt"] > EPS]
        sup = [i for i in self.supplier_items if i["counted"] and i["debt"] > EPS]
        res = dict(
            date_from=date_from, date_to=date_to, revenue=revenue,
            profit_calc=profit_calc, profit_1c=profit_1c,
            profit_1c_coverage=len(with_1c), profit_lines=len(lines),
            profit_diff=r2(profit_1c - profit_calc_same) if profit_1c is not None else None,
            estimated_lines=sum(1 for x in lines if x["estimated"]),
            receivable=r2(sum(s["debt"] for s in recv)),
            receivable_overdue=r2(sum(s["debt"] for s in recv if s["overdue"])),
            customer_advance=r2(sum(self.customer_advance.values())),
            payable=r2(sum(i["debt"] for i in sup)),
            payable_overdue=r2(sum(i["debt"] for i in sup if i["overdue"])),
            supplier_advance=r2(sum(self.supplier_advance.values())),
        )
        res.update(self._dash_expenses(date_from, date_to, profit_calc))
        return res

    def _dash_expenses(self, date_from, date_to, profit_calc):
        ex = self.expenses_summary(date_from, date_to)
        return dict(expenses_total=ex["total"], expenses_by_type=ex["by_type"],
                    profit_after=r2(profit_calc - ex["total"]))

    # ---------- «Требует внимания» ----------
    def attention(self, role=None):
        st = self.settings
        t = self.today
        items = []

        def add(block, level, roles, text, link, when=None, amount=None):
            items.append(dict(block=block, level=level, roles=roles, text=text, link=link,
                              date=when, amount=amount))

        cp = lambda i: self.cps.get(i, {}).get("name", "—")
        soon = t + timedelta(days=int(st["threshold_receivable_soon"]))
        for s in self.shipments.values():
            if s["debt"] <= EPS:
                continue
            link = f"#/orders/{s['order_id']}" if s["order_id"] else f"#/shipments/{s['id']}"
            txt = f"{cp(s['counterparty_id'])}: отгрузка {s['doc_no']} от {fmt(s['doc_date'])}, долг {money(s['debt'])}"
            if s["overdue"]:
                add("Просроченная дебиторка", "red", ["sales", "director"],
                    txt + f", просрочка {s['overdue_days']} дн.", link, s["due_date"], s["debt"])
            elif d(s["due_date"]) <= soon:
                add("Дебиторка скоро", "orange", ["sales", "director"],
                    txt + f", срок {fmt(s['due_date'])}", link, s["due_date"], s["debt"])

        week = t + timedelta(days=int(st["threshold_payable_week"]))
        for it in self.supplier_items:
            if it["debt"] <= EPS:
                continue
            link = f"#/pos/{it['po_id']}" if it.get("po_id") else f"#/receipts/{it.get('receipt_id')}"
            txt = f"{cp(it['cp'])}: {it['doc']}, к оплате {money(it['debt'])}"
            if it["overdue"]:
                add("Просроченные оплаты поставщикам", "red", ["supply", "director"],
                    txt + f", просрочка {it['overdue_days']} дн.", link, it["due"], it["debt"])
            elif d(it["due"]) <= week:
                add("Оплаты поставщикам на неделе", "orange", ["supply", "director"],
                    txt + f", срок {fmt(it['due'])}", link, it["due"], it["debt"])

        for p in self.pos.values():
            if p["late"]:
                add("Опаздывающие приходы", "red", ["supply", "director"],
                    f"{p['number']} ({cp(p['supplier_id'])}): ожидался {fmt(p['expected_date'])}, "
                    f"не получено {qty(p['total_remaining'])}", f"#/pos/{p['id']}", p["expected_date"])

        for r in self.stock_rows:
            for w in r["warehouses"]:
                if w["deficit"]:
                    add("Дефицит под заявки", "red", ["supply", "sales", "director"],
                        f"{r['name']} — {w['warehouse']}: не хватает {qty(-w['forecast'])} {r['unit']} с учётом ожидаемых приходов",
                        "#/stock")
            if r["total"]["reorder"] > EPS:
                add("Ниже минимума", "orange", ["supply", "director"],
                    f"{r['name']}: прогноз {qty(r['total']['forecast'])}, минимум {qty(r['min_stock'])}, "
                    f"к дозаказу {qty(r['total']['reorder'])} {r['unit']}", "#/stock")

        stale = int(st["threshold_stale_order"])
        for o in self.orders.values():
            if o["eff_status"] in ("new", "calc"):
                since = d(o["status_changed_at"] or o["created_at"] or o["date"])
                days = (t - since).days
                if days > stale:
                    add("Новые заявки без движения", "orange", ["sales", "director"],
                        f"{o['number']} ({cp(o['customer_id'])}): «{ORDER_STATUSES[o['eff_status']]}» уже {days} дн.",
                        f"#/orders/{o['id']}", since.isoformat())
            if o["active"] and o["desired_date"] and d(o["desired_date"]) < t and o["total_remaining"] > EPS:
                add("Просроченные отгрузки", "red", ["sales", "director"],
                    f"{o['number']} ({cp(o['customer_id'])}): желаемая дата {fmt(o['desired_date'])}, "
                    f"осталось отгрузить {qty(o['total_remaining'])}", f"#/orders/{o['id']}", o["desired_date"])

        exp_days = int(st["threshold_spec_expiring"])
        for s in self.specs.values():
            mgr = "sales" if s["kind"] == "customer" else "supply"
            name = f"Спецификация {s['number']} ({cp(s['counterparty_id'])})"
            if s["status"] not in ("signed", "not_required", "annulled") and s["sign_deadline"] and d(s["sign_deadline"]) < t:
                add("Неподписанные спецификации", "red", [mgr, "director"],
                    f"{name}: срок подписания {fmt(s['sign_deadline'])}, статус «{SPEC_STATUSES[s['status']]}»",
                    f"#/specs/{s['id']}", s["sign_deadline"])
            if s["valid_until"] and s["status"] != "annulled":
                if s["kind"] == "customer":
                    active = [o for o in self.orders.values() if o["spec_id"] == s["id"] and o["active"]]
                else:
                    active = [p for p in self.pos.values() if p["spec_id"] == s["id"] and p["active"]]
                if active:
                    vu = d(s["valid_until"])
                    if vu < t:
                        add("Истекает спецификация", "red", [mgr, "director"],
                            f"{name}: истекла {fmt(s['valid_until'])}, активных документов {len(active)}",
                            f"#/specs/{s['id']}", s["valid_until"])
                    elif (vu - t).days <= exp_days:
                        add("Истекает спецификация", "orange", [mgr, "director"],
                            f"{name}: действует до {fmt(s['valid_until'])}, активных документов {len(active)}",
                            f"#/specs/{s['id']}", s["valid_until"])

        for o in self.orders.values():
            if o["total_shipped"] > EPS and not o["spec_ok"] and o["eff_status"] != "cancelled":
                add("Отгрузка/приход без спецификации", "red", ["sales", "director"],
                    f"{o['number']} ({cp(o['customer_id'])}): есть отгрузка, спецификация не подписана",
                    f"#/orders/{o['id']}")
        for p in self.pos.values():
            if p["total_received"] > EPS and not p["spec_ok"] and p["eff_status"] != "cancelled":
                add("Отгрузка/приход без спецификации", "red", ["supply", "director"],
                    f"{p['number']} ({cp(p['supplier_id'])}): есть приход, спецификация не подписана",
                    f"#/pos/{p['id']}")

        for s in self.shipments.values():
            if not s["order_id"]:
                add("Несопоставленные данные 1С", "orange", ["sales", "director"],
                    f"Реализация {s['doc_no']} от {fmt(s['doc_date'])} ({cp(s['counterparty_id'])}) не привязана к заявке",
                    f"#/shipments/{s['id']}", s["doc_date"])
        for r in self.receipts.values():
            if not r["po_id"]:
                add("Несопоставленные данные 1С", "orange", ["supply", "director"],
                    f"Поступление {r['doc_no']} от {fmt(r['doc_date'])} ({cp(r['counterparty_id'])}) не привязано к заказу",
                    f"#/receipts/{r['id']}", r["doc_date"])

        # ---------- документы отгрузок (с даты docs_control_from) ----------
        warn = int(st.get("threshold_esf_warn", 3))
        for s in self.shipments.values():
            if not s["docs_controlled"]:
                continue
            who = cp(s["counterparty_id"])
            if s["contractor_id"] and s["contractor_id"] != s["counterparty_id"]:
                who += f" / подрядчик {cp(s['contractor_id'])}"
            name = f"Отгрузка {s['doc_no']} от {fmt(s['doc_date'])} ({who})"
            link = f"#/shipments/{s['id']}"
            if s["source"] == "1c" and ("Доверенность" in s["docs_missing"] or "ТТН" in s["docs_missing"]):
                miss = ", ".join(x for x in s["docs_missing"] if x in ("Доверенность", "ТТН"))
                add("Отгрузки без доверенности или ТТН", "red", ["sales", "director"], f"{name}: нет — {miss}", link, s["doc_date"])
            if "Накладная" in s["docs_missing"] and d(s["doc_date"]) <= t:
                late = d(s["doc_date"]) < t
                add("Не выставлена накладная", "red" if late else "orange", ["sales", "director"],
                    f"{name}: накладная не выставлена" + (f", прошло {(t - d(s['doc_date'])).days} дн." if late else ", выставить сегодня"),
                    link, s["doc_date"])
            if "ЭСФ" in s["docs_missing"]:
                left = (d(s["esf_due"]) - t).days
                if left < 0:
                    add("ЭСФ: срок прошёл", "red", ["sales", "director"],
                        f"{name}: ЭСФ не выписана, срок {fmt(s['esf_due'])} прошёл {-left} дн. назад", link, s["esf_due"])
                elif left <= warn:
                    add("ЭСФ: скоро срок", "orange", ["sales", "director"],
                        f"{name}: выписать ЭСФ до {fmt(s['esf_due'])} (осталось {left} дн.)", link, s["esf_due"])

        for sp in self.specs.values():
            if sp["original_overdue"]:
                mgr = "sales" if sp["kind"] == "customer" else "supply"
                add("Не возвращены оригиналы спецификаций", "orange", [mgr, "director"],
                    f"Спецификация {sp['number']} ({cp(sp['counterparty_id'])}): подписана {fmt(sp['signed_date'])}, "
                    f"оригинал не получен {sp['original_wait_days']} дн.", f"#/specs/{sp['id']}", sp["signed_date"])

        for tr in self.transfers.values():
            if tr["status"] == "cancelled":
                continue
            route_ = f"{self.warehouses.get(tr['from_wh'], {}).get('name')} → {self.warehouses.get(tr['to_wh'], {}).get('name')}"
            if tr["ttn_missing"]:
                add("Перемещения без ТТН", "orange", ["supply", "director"],
                    f"Перемещение {tr['number']} от {fmt(tr['date'])} ({route_}): нет номера или даты ТТН",
                    f"#/transfers/{tr['id']}", tr["date"])
            if tr["status"] == "transit" and tr["days_in_transit"] > 7:
                add("Перемещения в пути", "orange", ["supply", "director"],
                    f"Перемещение {tr['number']} ({route_}) в пути {tr['days_in_transit']} дн.",
                    f"#/transfers/{tr['id']}", tr["date"])

        for kind, label in (("stock", "Остатки"), ("sales", "Реализации"), ("receipts", "Поступления")):
            last = self.last_import(kind)
            lim = int(st["threshold_import_stale"])
            if not last:
                add("Импорт устарел", "orange", ["sales", "supply", "director"],
                    f"{label}: импорт из 1С ещё не выполнялся", "#/import")
            elif business_days_between(d(last), t) > lim:
                add("Импорт устарел", "orange", ["sales", "supply", "director"],
                    f"{label}: последний импорт {fmt(last)} — данные могут быть устаревшими", "#/import", last)

        if role and role != "director":
            items = [i for i in items if role in i["roles"]]
        order = {b: n for n, b in enumerate(BLOCK_ORDER)}
        items.sort(key=lambda i: (0 if i["level"] == "red" else 1, order.get(i["block"], 99), i["date"] or ""))
        return items

    def last_import(self, kind):
        r = self.con.execute("SELECT MAX(at) FROM imports WHERE kind=?", (kind,)).fetchone()
        return r[0][:10] if r and r[0] else None


BLOCK_ORDER = [
    "Просроченная дебиторка", "Просроченные оплаты поставщикам", "Опаздывающие приходы", "Дефицит под заявки",
    "Просроченные отгрузки", "Отгрузки без доверенности или ТТН", "Не выставлена накладная", "ЭСФ: срок прошёл",
    "Неподписанные спецификации", "Отгрузка/приход без спецификации",
    "Истекает спецификация", "ЭСФ: скоро срок", "Дебиторка скоро", "Оплаты поставщикам на неделе", "Ниже минимума",
    "Не возвращены оригиналы спецификаций", "Перемещения без ТТН", "Перемещения в пути",
    "Новые заявки без движения", "Несопоставленные данные 1С", "Импорт устарел",
]


def auto_cover(con, user_id, warehouse_ids=None):
    """Резервирует свободный фактический остаток склада под строки активных заявок с потребностью без резерва.

    Порядок: желаемая дата отгрузки (пустая — в конце), дата заявки, номер, позиция строки.
    Вызывается после прихода, импорта остатков/поступлений и приёмки перемещения (только по складу-получателю).
    Не делает commit — его выполняет вызывающий код. Возвращает список выполненных резервирований.
    """
    if not int(get_settings(con).get("auto_reserve_on_receipt", 1) or 0):
        return []
    s = Snap(con)
    whs = set(s.warehouses) if warehouse_ids is None else {int(w) for w in warehouse_ids if w}
    free = defaultdict(float)
    for k, q in s.on_hand.items():
        free[k] += q
    for o in s.orders.values():
        if o["eff_status"] != "cancelled":
            for l in o["lines"]:
                free[(o["warehouse_id"], l["product_id"])] -= l["reserved_eff"]
    cands = [(o, l) for o in s.orders.values() if o["active"] and o["warehouse_id"] in whs
             for l in o["lines"] if l["unreserved"] > EPS]
    cands.sort(key=lambda x: (not x[0]["desired_date"], x[0]["desired_date"] or "", x[0]["date"], x[0]["number"],
                              x[1]["pos"] or 0, x[1]["id"]))
    ts = now_ts()
    done = []
    for o, l in cands:
        k = (o["warehouse_id"], l["product_id"])
        if free[k] <= EPS:
            continue
        take = min(free[k], l["unreserved"])
        free[k] -= take
        l["reserved_eff"] += take
        l["unreserved"] -= take
        con.execute("UPDATE order_lines SET reserved_qty=? WHERE id=?", (l["shipped"] + l["reserved_eff"], l["id"]))
        prod, wh = s.products[l["product_id"]], s.warehouses[o["warehouse_id"]]
        text = f"Автоматически по приходу: {prod['name']} +{qty(take)} {prod['unit']} ({wh['name']})"
        con.execute("INSERT INTO history(at, user_id, entity, entity_id, field, old, new) VALUES(?,?,?,?,?,?,?)",
                    (ts, user_id, "order", o["id"], "auto_reserve", "", text))
        if o["status"] in ("new", "calc", "spec"):
            con.execute("UPDATE orders SET status='reserve', status_changed_at=? WHERE id=?", (ts, o["id"]))
            con.execute("INSERT INTO history(at, user_id, entity, entity_id, field, old, new) VALUES(?,?,?,?,?,?,?)",
                        (ts, user_id, "order", o["id"], "status", ORDER_STATUSES[o["status"]], ORDER_STATUSES["reserve"]))
            o["status"] = "reserve"
        done.append(dict(order_id=o["id"], number=o["number"], product_id=l["product_id"], qty=take, warehouse_id=o["warehouse_id"]))
    return done


def fmt(s):
    if not s:
        return "—"
    s = str(s)[:10]
    return f"{s[8:10]}.{s[5:7]}.{s[0:4]}"


def money(x):
    return f"{x:,.0f}".replace(",", " ") + " ₸"


def qty(x):
    return f"{x:,.3f}".rstrip("0").rstrip(".").replace(",", " ")
