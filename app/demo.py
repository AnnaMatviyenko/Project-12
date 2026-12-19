"""Демонстрационные данные (даты — относительно сегодняшнего дня)."""
from datetime import datetime, timedelta

import db
import logic


def seed(con):
    if con.execute("SELECT 1 FROM products").fetchone():
        return False
    t = logic.get_today()
    D = lambda n: (t + timedelta(days=n)).isoformat()
    ts = lambda n: (datetime.combine(t, datetime.min.time()) + timedelta(days=n, hours=9)).isoformat(timespec="seconds")
    ex = con.execute
    whs = [r[0] for r in ex("SELECT id FROM warehouses ORDER BY id")]
    W1, W2, W3 = whs[:3]
    users = {r[1]: r[0] for r in ex("SELECT id, role FROM users")}
    sales, supply = users.get("sales"), users.get("supply")

    products = [
        ("A-001", "Кабель ВВГ 3×2,5", "м", "Кабель", 420, 25, 500),
        ("A-002", "Кабель ВВГ 3×1,5", "м", "Кабель", 290, 25, 500),
        ("B-010", "Автомат 16А", "шт", "Автоматика", 2100, 30, 40),
        ("B-011", "Автомат 25А", "шт", "Автоматика", 2300, 30, 40),
        ("B-020", "УЗО 40А", "шт", "Автоматика", 9800, 22, 10),
        ("C-100", "Щит ЩРН-12", "шт", "Щиты", 14500, 20, 5),
        ("C-101", "Щит ЩРН-24", "шт", "Щиты", 21800, 20, 5),
        ("D-200", "Розетка двойная", "шт", "Электроустановка", 1350, 35, 50),
        ("D-201", "Выключатель", "шт", "Электроустановка", 980, 35, 50),
        ("E-300", "Гофра 20 мм", "м", "Монтаж", 85, 40, 300),
    ]
    pid = {}
    for p in products:
        pid[p[0]] = ex("INSERT INTO products(code, name, unit, grp, purchase_price, markup, min_stock) VALUES(?,?,?,?,?,?,?)", p).lastrowid
    cps = [("ТОО «СтройМонтаж»", "customer", 14), ("ТОО «АлматыЭлектро»", "customer", 30),
           ("ИП Сейткали", "customer", 0), ("ТОО «КабельТрейд»", "supplier", 21),
           ("ТОО «Энергокомплект»", "supplier", 10)]
    cid = {}
    for n, typ, dd in cps:
        cid[n] = ex("INSERT INTO counterparties(name, type, deferral_days, contact) VALUES(?,?,?,?)", (n, typ, dd, "")).lastrowid
    C1, C2, C3 = cid["ТОО «СтройМонтаж»"], cid["ТОО «АлматыЭлектро»"], cid["ИП Сейткали"]
    S1, S2 = cid["ТОО «КабельТрейд»"], cid["ТОО «Энергокомплект»"]

    def spec(kind, cp, num, date, valid, deadline, status):
        return ex("INSERT INTO specs(kind, counterparty_id, number, date, valid_until, sign_deadline, status) VALUES(?,?,?,?,?,?,?)",
                  (kind, cp, num, date, valid, deadline, status)).lastrowid
    SP1 = spec("customer", C1, "СП-2026/14", D(-60), D(10), D(-55), "signed")
    SP2 = spec("customer", C2, "СП-2026/21", D(-5), D(180), D(-1), "sent")
    SPS1 = spec("supplier", S1, "П-77", D(-90), D(270), D(-85), "signed")
    SPS2 = spec("supplier", S2, "П-12/26", D(-3), D(120), D(4), "draft")
    SP3 = spec("customer", C3, "СП-2026/30", D(-22), D(90), D(-15), "signed")
    ex("UPDATE specs SET signed_date=?, original_date=? WHERE id=?", (D(-56), D(-48), SP1))
    ex("UPDATE specs SET signed_date=? WHERE id=?", (D(-86), SPS1))
    ex("UPDATE specs SET signed_date=? WHERE id=?", (D(-20), SP3))  # оригинал не вернули

    def order(num, date, cp, wh, desired, sp, status, changed, lines, curator="Иванов", contractor=None):
        oid = ex("INSERT INTO orders(number, date, customer_id, contractor_id, curator, warehouse_id, desired_date, spec_id, manager_id, status, status_changed_at, created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (num, date, cp, contractor or cp, curator, wh, desired, sp, sales, status, changed, changed)).lastrowid
        for i, (code, q, res) in enumerate(lines):
            pp = products[[p[0] for p in products].index(code)][4]
            mk = products[[p[0] for p in products].index(code)][5]
            ex("INSERT INTO order_lines(order_id, product_id, qty, purchase_price, sale_price, reserved_qty, pos) VALUES(?,?,?,?,?,?,?)",
               (oid, pid[code], q, pp, round(pp * (1 + mk / 100), 2), res, i))
        return oid
    O1 = order("З-0001", D(-40), C1, W1, D(-30), SP1, "reserve", ts(-38), [("A-001", 1000, 1000), ("B-010", 50, 50)])
    O2 = order("З-0002", D(-20), C1, W1, D(-5), SP1, "reserve", ts(-18), [("C-100", 6, 6), ("B-020", 4, 4)])
    O3 = order("З-0003", D(-6), C2, W2, D(5), SP2, "reserve", ts(-4), [("A-002", 1200, 600), ("D-200", 120, 0)], "Петров", C3)
    order("З-0004", D(-4), C3, W1, D(3), SP3, "new", ts(-4), [("D-201", 80, 0)], "Сидорова")
    O5 = order("З-0005", D(-1), C2, W2, D(10), None, "calc", ts(-1), [("C-101", 8, 0), ("E-300", 400, 0)], "Петров")

    def po(num, date, sup, wh, expected, sp, status, prepay_date, prepay, lines):
        p = ex("INSERT INTO purchase_orders(number, date, supplier_id, warehouse_id, expected_date, prepay_date, prepay_amount, spec_id, manager_id, status, status_changed_at, created_at)"
               " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (num, date, sup, wh, expected, prepay_date, prepay, sp, supply, status, ts(-10), ts(-10))).lastrowid
        for i, (code, q, price) in enumerate(lines):
            ex("INSERT INTO po_lines(po_id, product_id, qty, price, pos) VALUES(?,?,?,?,?)", (p, pid[code], q, price, i))
        return p
    P1 = po("ЗП-0001", D(-25), S1, W1, D(-12), SPS1, "ordered", None, 0, [("A-001", 1500, 420), ("A-002", 1000, 290)])
    po("ЗП-0002", D(-8), S2, W2, D(-2), SPS2, "ordered", D(-1), 500000, [("C-101", 10, 21800), ("B-020", 10, 9800), ("D-200", 100, 1350)])

    def ship(no, date, cp, wh, order_id, key, lines, cost=True):
        s = ex("INSERT INTO shipments(doc_no, doc_date, counterparty_id, warehouse_id, order_id, order_key, imported_at) VALUES(?,?,?,?,?,?,?)",
               (no, date, cp, wh, order_id, key, ts(0))).lastrowid
        for code, q, price in lines:
            pp = products[[p[0] for p in products].index(code)][4]
            ex("INSERT INTO shipment_lines(shipment_id, product_id, qty, price, amount, cost) VALUES(?,?,?,?,?,?)",
               (s, pid[code], q, price, q * price, round(q * pp * 1.02, 2) if cost else None))
        return s
    ship("РН-101", D(-33), C1, W1, O1, "З-0001", [("A-001", 600, 525), ("B-010", 50, 2730)])
    ship("РН-118", D(-20), C1, W1, O1, "З-0001", [("A-001", 400, 525)])
    s131 = ship("РН-131", D(-3), C1, W1, O2, "З-0002", [("C-100", 3, 17400)])
    ex("UPDATE shipments SET proxy_no='Д-31', proxy_date=?, ttn_no='ТТН-131', ttn_date=?, invoice_no='РН-131', invoice_date=? WHERE id=?",
       (D(-4), D(-3), D(-3), s131))  # нет только ЭСФ
    ship("РН-133", D(-2), C3, W1, None, "", [("D-201", 10, 1323)], cost=False)

    def receipt(no, date, sup, wh, po_id, lines):
        r = ex("INSERT INTO receipts(doc_no, doc_date, counterparty_id, warehouse_id, po_id, po_key, imported_at) VALUES(?,?,?,?,?,?,?)",
               (no, date, sup, wh, po_id, "", ts(0))).lastrowid
        for code, q, price in lines:
            ex("INSERT INTO receipt_lines(receipt_id, product_id, qty, price, amount) VALUES(?,?,?,?,?)", (r, pid[code], q, price, q * price))
    receipt("ПТ-55", D(-15), S1, W1, P1, [("A-001", 1000, 420), ("A-002", 400, 290)])

    for date, cp, amt, direction, basis in [
        (D(-25), C1, 451500, "in", "Оплата по РН-101"), (D(-10), C1, 100000, "in", ""),
        (D(-5), S1, 300000, "out", "Оплата по ПТ-55")]:
        ex("INSERT INTO payments(date, counterparty_id, amount, direction, basis, source, created_at) VALUES(?,?,?,?,?,'manual',?)",
           (date, cp, amt, direction, basis, ts(0)))

    # ручная отгрузка, оформленная сегодня в приложении (после загрузки остатков)
    sm = ex("INSERT INTO shipments(doc_no, doc_date, counterparty_id, warehouse_id, order_id, order_key, source, proxy_no, proxy_date, ttn_no, ttn_date,"
            " comment, created_by, created_at) VALUES(?,?,?,?,?,?,'manual',?,?,?,?,?,?,?)",
            ("ОТ-0001", D(0), C2, W2, O3, "З-0003", "Д-77", D(-1), "ТТН-0451", D(0), "получатель — ИП Сейткали", sales, ts(0))).lastrowid
    ex("INSERT INTO shipment_lines(shipment_id, product_id, qty, price, amount, cost) VALUES(?,?,?,?,?,NULL)", (sm, pid["A-002"], 300, 362.5, 300 * 362.5))

    # перемещения между складами
    def transfer(num, date, frm, to, status, recv, cost, order_id, ttn, lines):
        tid = ex("INSERT INTO transfers(number, date, from_wh, to_wh, status, received_date, received_at, delivery_cost, ttn_no, ttn_date, order_id, comment, created_by, created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (num, date, frm, to, status, recv, ts(0) if recv else None, cost, ttn, date if ttn else None, order_id, "", supply, ts(0))).lastrowid
        for code, q in lines:
            ex("INSERT INTO transfer_lines(transfer_id, product_id, qty, qty_received) VALUES(?,?,?,?)", (tid, pid[code], q, q if recv else None))
    transfer("ПМ-0001", D(0), W3, W2, "received", D(0), 18000, O5, "ТТН-0450", [("E-300", 200)])
    transfer("ПМ-0002", D(0), W3, W1, "transit", None, 12000, None, "", [("B-011", 10)])

    # дополнительные расходы
    for date, typ, amt, wh, oid, doc, comment in [
            (D(-31), "delivery_contractor", 25000, W1, O1, "Акт 118", "доставка до объекта"),
            (D(-3), "loading", 12000, W1, None, "", "погрузка щитов"),
            (D(-10), "bank_fee", 3500, None, None, "", "комиссия за платёж")]:
        ex("INSERT INTO expenses(date, type, amount, warehouse_id, order_id, doc_no, comment, created_by, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
           (date, typ, amt, wh, oid, doc, comment, supply, ts(0)))
    db.set_setting(con, "docs_control_from", D(-30))

    stock = [(W1, "A-001", 150), (W1, "A-002", 400), (W1, "B-010", 30), (W1, "B-011", 60), (W1, "B-020", 6),
             (W1, "C-100", 4), (W1, "D-201", 70), (W1, "D-200", 60), (W2, "A-002", 600), (W2, "D-200", 40),
             (W2, "E-300", 250), (W2, "C-101", 2), (W3, "E-300", 900), (W3, "B-011", 25)]
    for w, code, q in stock:
        ex("INSERT INTO stock(warehouse_id, product_id, qty) VALUES(?,?,?)", (w, pid[code], q))
    for k in ("stock", "sales", "receipts"):
        ex("INSERT INTO imports(kind, at, user_id, filename, stats) VALUES(?,?,?,?,?)", (k, ts(-1), supply, "демо", "{}"))
    for w in (W1, W2, W3):
        ex("INSERT OR REPLACE INTO stock_snap(warehouse_id, at) VALUES(?,?)", (w, ts(-1)))
    con.commit()
    return True
