"""Сквозные тесты по критериям приёмки MVP (PRD §13).

Запуск:  python3 -m unittest discover -s tests -v
Поднимает сервер на случайном порту с временной базой и работает через HTTP API.
"""
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

TODAY = date(2026, 12, 18)
os.environ["APP_TODAY"] = TODAY.isoformat()
os.environ["APP_QUIET"] = "1"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import db  # noqa: E402
import server  # noqa: E402

D = lambda n: (TODAY + timedelta(days=n)).isoformat()
RU = lambda n: (TODAY + timedelta(days=n)).strftime("%d.%m.%Y")


class Client:
    def __init__(self, base):
        self.base, self.cookie = base, None

    def call(self, method, path, body=None, ok=True):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"Cookie": self.cookie} if self.cookie else {})})
        try:
            with urllib.request.urlopen(req) as r:
                if r.headers.get("Set-Cookie"):
                    self.cookie = r.headers["Set-Cookie"].split(";")[0]
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            data = json.loads(e.read())
            if ok:
                raise AssertionError(f"{method} {path}: {e.code} {data}")
            return dict(data, _status=e.code)

    get = lambda s, p: s.call("GET", p)
    post = lambda s, p, b=None: s.call("POST", p, b or {})
    put = lambda s, p, b=None: s.call("PUT", p, b or {})

    def import_csv(self, kind, text, name="file.csv"):
        data = base64.b64encode(text.encode("utf-8")).decode()
        pv = self.post("/api/import/preview", {"kind": kind, "filename": name, "data": data})
        assert not pv.get("error"), pv
        return pv, self.post("/api/import/apply", {"token": pv["token"]})


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        server.CON = db.connect(os.path.join(cls.tmp, "t.db"))
        db.init(server.CON)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        c = cls.c = Client(f"http://127.0.0.1:{cls.srv.server_address[1]}")
        c.post("/api/login", {"login": "director", "password": db.DEFAULT_PASSWORD})
        cls.wh = c.get("/api/warehouses")[0]
        cls.p1 = c.post("/api/products", {"code": "A-1", "name": "Кабель", "unit": "м", "purchase_price": 100, "markup": 20, "min_stock": 10})["id"]
        cls.p2 = c.post("/api/products", {"code": "B-2", "name": "Автомат", "purchase_price": 1000, "markup": 30, "min_stock": 5})["id"]
        cls.cust = c.post("/api/counterparties", {"name": "ТОО Заказчик", "type": "customer", "deferral_days": 10})["id"]
        cls.sup = c.post("/api/counterparties", {"name": "ТОО Поставщик", "type": "supplier", "deferral_days": 5})["id"]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def stock_row(self, pid):
        return next(r for r in self.c.get("/api/stock")["rows"] if r["product_id"] == pid)

    def order(self, oid):
        return self.c.get(f"/api/orders/{oid}")

    def attention(self):
        return self.c.get("/api/attention?role=all")

    # ---------- 1. Заявка: расчёт → спецификация → резерв → 2 частичные отгрузки ----------
    def test_1_order_flow(self):
        c = self.c
        c.import_csv("stock", f"Склад;Код;Номенклатура;Количество\n{self.wh['name']};A-1;Кабель;100\n")
        spec = c.post("/api/specs", {"kind": "customer", "counterparty_id": self.cust, "number": "СП-1", "status": "signed",
                                     "date": D(-30), "valid_until": D(200)})["id"]
        oid = c.post("/api/orders", {"curator": "Иванов", "date": D(-25), "customer_id": self.cust, "warehouse_id": self.wh["id"], "desired_date": D(-10),
                                     "spec_id": spec, "lines": [{"product_id": self.p1, "qty": 80}]})["id"]
        o = self.order(oid)
        self.assertEqual(o["lines"][0]["sale_price"], 120.0)           # 100 × (1 + 20%)
        self.assertEqual(o["plan_profit"], 1600.0)                      # (120 − 100) × 80
        self.assertEqual(o["eff_status"], "spec")
        r = c.post(f"/api/orders/{oid}/reserve", {"mode": "all"})
        self.assertEqual(r["warnings"], [])
        o = self.order(oid)
        self.assertEqual((o["eff_status"], o["total_reserved"]), ("reserve", 80))
        st = self.stock_row(self.p1)["total"]
        self.assertEqual((st["on_hand"], st["reserved"], st["available"]), (100, 80, 20))

        num = o["number"]
        sales = ("Дата;Номер;Контрагент;Склад;Код;Номенклатура;Количество;Цена;Сумма;Себестоимость;Комментарий\n"
                 f"{RU(-20)};РН-1;ТОО Заказчик;{self.wh['name']};A-1;Кабель;30;120;3600;3150;по заявке {num}\n")
        pv, res = c.import_csv("sales", sales)
        self.assertEqual((pv["new"], pv["unlinked"]), (1, 0))
        o = self.order(oid)
        self.assertEqual((o["eff_status"], o["total_shipped"], o["total_remaining"], o["total_reserved"]), ("partial", 30, 50, 50))
        c.import_csv("stock", f"Склад;Код;Количество\n{self.wh['name']};A-1;70\n")
        st = self.stock_row(self.p1)["total"]
        self.assertEqual((st["on_hand"], st["reserved"], st["available"]), (70, 50, 20))

        sales2 = sales + f"{RU(-15)};РН-2;ТОО Заказчик;{self.wh['name']};A-1;Кабель;50;120;6000;;{num}\n"
        pv, _ = c.import_csv("sales", sales2)
        self.assertEqual((pv["new"], pv["updated"]), (1, 1))
        c.import_csv("stock", f"Склад;Код;Количество\n{self.wh['name']};A-1;20\n")
        o = self.order(oid)
        self.assertEqual((o["eff_status"], o["total_remaining"], o["total_reserved"]), ("shipped", 0, 0))
        self.assertEqual((o["shipped_amount"], o["debt"]), (9600.0, 9600.0))
        st = self.stock_row(self.p1)["total"]
        self.assertEqual((st["on_hand"], st["reserved"], st["available"]), (20, 0, 20))
        # срок оплаты = дата отгрузки + отсрочка (10 дн.): РН-1 до D(-10) — просрочена, РН-2 до D(-5) — тоже
        overdue = [i for i in self.attention() if i["block"] == "Просроченная дебиторка"]
        self.assertEqual(len(overdue), 2)

        # повторный импорт того же файла не создаёт дублей
        before = len(c.get("/api/shipments"))
        pv, _ = c.import_csv("sales", sales2)
        self.assertEqual((pv["new"], pv["updated"]), (0, 2))
        self.assertEqual(len(c.get("/api/shipments")), before)
        self.assertEqual(self.order(oid)["total_shipped"], 80)

        # прибыль только по отгруженному: по закупу из расчёта и по себестоимости 1С
        d = c.get(f"/api/dashboard?from={D(-30)}&to={D(0)}")
        self.assertEqual(d["profit_calc"], 1600.0)
        self.assertEqual(d["profit_1c"], 450.0)          # только РН-1: 3600 − 3150
        self.assertEqual(d["profit_diff"], -150.0)       # 450 − (3600 − 3000)
        self.assertEqual(d["receivable"], 9600.0)
        self.assertEqual(d["receivable_overdue"], 9600.0)

        # частичная оплата (FIFO по сроку) и закрытие
        c.post("/api/payments", {"date": D(0), "counterparty_id": self.cust, "amount": 5000, "direction": "in"})
        ships = {s["doc_no"]: s for s in c.get("/api/shipments")}
        self.assertEqual((ships["РН-1"]["debt"], ships["РН-2"]["debt"]), (0.0, 4600.0))
        c.post("/api/payments", {"date": D(0), "counterparty_id": self.cust, "amount": 4600, "direction": "in"})
        o = self.order(oid)
        self.assertEqual((o["eff_status"], o["debt"]), ("closed", 0.0))
        type(self).order_id = oid

    # ---------- 2. Заказ поставщику: два частичных прихода ----------
    def test_2_po_two_receipts(self):
        c = self.c
        pid = c.post("/api/pos", {"date": D(-10), "supplier_id": self.sup, "warehouse_id": self.wh["id"], "expected_date": D(-2),
                                  "lines": [{"product_id": self.p2, "qty": 100, "price": 1000}]})["id"]
        self.assertEqual(self.stock_row(self.p2)["total"]["expected"], 0)      # черновик не учитывается
        c.post(f"/api/pos/{pid}/status", {"status": "ordered"})
        self.assertEqual(self.stock_row(self.p2)["total"]["expected"], 100)
        po = c.get(f"/api/pos/{pid}")
        self.assertTrue(po["late"])
        self.assertTrue(any(i["block"] == "Опаздывающие приходы" and po["number"] in i["text"] for i in self.attention()))
        rc = ("Дата;Номер;Поставщик;Склад;Код;Номенклатура;Количество;Цена;Сумма;Заказ поставщику\n"
              f"{RU(-1)};ПТ-1;ТОО Поставщик;{self.wh['name']};B-2;Автомат;40;1000;40000;{po['number']}\n")
        c.import_csv("receipts", rc)
        self.assertEqual(self.stock_row(self.p2)["total"]["expected"], 60)
        self.assertEqual(c.get(f"/api/pos/{pid}")["eff_status"], "partial")
        rc += f"{RU(0)};ПТ-2;ТОО Поставщик;{self.wh['name']};B-2;Автомат;60;1050;63000;{po['number']}\n"
        c.import_csv("receipts", rc)
        po = c.get(f"/api/pos/{pid}")
        self.assertEqual((po["eff_status"], po["total_remaining"]), ("received", 0))
        self.assertEqual(self.stock_row(self.p2)["total"]["expected"], 0)
        self.assertFalse(po["late"])
        # обновление цены закупа по приходу + история
        c.post(f"/api/receipts/{po['receipts'][1]['id']}/update-prices", {})
        self.assertEqual(next(p for p in c.get("/api/products") if p["id"] == self.p2)["purchase_price"], 1050)
        self.assertTrue(c.get(f"/api/history?entity=product&id={self.p2}"))
        # обязательства: 40 000 (срок D(4)) + 63 000 (срок D(5)), не просрочены
        d = c.get(f"/api/dashboard?from={D(-30)}&to={D(0)}")
        self.assertEqual((d["payable"], d["payable_overdue"]), (103000.0, 0.0))
        # приход без подписанной спецификации — в «Требует внимания»
        self.assertTrue(any(i["block"] == "Отгрузка/приход без спецификации" and po["number"] in i["text"] for i in self.attention()))

    # ---------- 3. Дефицит и «К дозаказу» ----------
    def test_3_deficit(self):
        c = self.c
        # на складе 20 шт A-1 (после теста 1), минимум 10
        oid = c.post("/api/orders", {"curator": "Иванов", "date": D(0), "customer_id": self.cust, "warehouse_id": self.wh["id"], "desired_date": D(7),
                                     "lines": [{"product_id": self.p1, "qty": 50}]})["id"]
        r = c.post(f"/api/orders/{oid}/reserve", {"mode": "all"})
        self.assertTrue(any("не хватает" in w for w in r["warnings"]))
        self.assertTrue(any("спецификации" in w for w in r["warnings"]))
        t = self.stock_row(self.p1)["total"]
        # резерв 20, потребность 30 → свободно после заявок −30, прогноз −30, к дозаказу 10 − (−30) = 40
        self.assertEqual((t["reserved"], t["demand"], t["free_after"], t["forecast"], t["reorder"]), (20, 30, -30, -30, 40))
        self.assertTrue(t["deficit"])
        self.assertTrue(any(i["block"] == "Дефицит под заявки" and "Кабель" in i["text"] for i in self.attention()))
        # заказ поставщику на 35 закрывает дефицит, но не минимум
        p = c.post("/api/pos", {"date": D(0), "supplier_id": self.sup, "warehouse_id": self.wh["id"], "expected_date": D(5),
                                "lines": [{"product_id": self.p1, "qty": 35}]})["id"]
        c.post(f"/api/pos/{p}/status", {"status": "ordered"})
        t = self.stock_row(self.p1)["total"]
        self.assertEqual((t["forecast"], t["reorder"], t["deficit"]), (5, 5, False))
        c.post(f"/api/orders/{oid}/status", {"status": "cancelled"})

    # ---------- 4. Просрочки в день возникновения ----------
    def test_4_attention_same_day(self):
        c = self.c
        sp = c.post("/api/specs", {"kind": "customer", "counterparty_id": self.cust, "number": "СП-неподп", "status": "sent",
                                   "sign_deadline": D(-1)})["id"]
        oid = c.post("/api/orders", {"curator": "Иванов", "date": D(-3), "customer_id": self.cust, "warehouse_id": self.wh["id"]})["id"]
        server.CON.execute("UPDATE orders SET status_changed_at=? WHERE id=?", (D(-2) + "T10:00:00", oid))
        server.CON.commit()
        att = self.attention()
        blocks = {i["block"] for i in att}
        self.assertIn("Неподписанные спецификации", blocks)
        self.assertIn("Новые заявки без движения", blocks)
        # роль «Продажи» не видит блоки снабжения
        c2 = Client(self.c.base)
        c2.post("/api/login", {"login": "sales", "password": db.DEFAULT_PASSWORD})
        sales_blocks = {i["block"] for i in c2.get("/api/attention")}
        self.assertNotIn("Опаздывающие приходы", sales_blocks)
        self.assertNotIn("Ниже минимума", sales_blocks)
        # менеджер по продажам сам заводит позицию с закупом и ценой продажи (код — автоматически)
        r = c2.post("/api/products", {"name": "Кабель от продажника", "purchase_price": 100, "sale_price": 130})
        p = next(x for x in c2.get("/api/products") if x["id"] == r["id"])
        self.assertTrue(p["code"])
        self.assertAlmostEqual(p["markup"], 30, places=2)
        self.assertAlmostEqual(p["sale_price"], 130, places=2)
        c.put(f"/api/specs/{sp}", {"kind": "customer", "counterparty_id": self.cust, "number": "СП-неподп", "status": "signed"})
        self.assertNotIn("Неподписанные спецификации", {i["block"] for i in self.attention()})

    # ---------- 5. Несопоставленные данные и ручная привязка ----------
    def test_5_unmatched(self):
        c = self.c
        sales = ("Дата;Номер;Контрагент;Склад;Код;Номенклатура;Количество;Цена;Сумма\n"
                 f"{RU(0)};РН-9;ТОО Заказчик;{self.wh['name']};XX-77;Кабель (1С);5;120;600\n")
        data = base64.b64encode(sales.encode()).decode()
        pv = c.post("/api/import/preview", {"kind": "sales", "filename": "s.csv", "data": data})
        self.assertEqual([u["ext"] for u in pv["unmatched"]["product"]], ["XX-77"])
        c.post("/api/aliases", {"kind": "product", "ext": "XX-77", "target_id": self.p1})
        pv = c.post("/api/import/preview", {"kind": "sales", "token": pv["token"]})
        self.assertEqual(pv["unmatched"]["product"], [])
        c.post("/api/import/apply", {"token": pv["token"]})
        sh = next(s for s in c.get("/api/shipments") if s["doc_no"] == "РН-9")
        self.assertIsNone(sh["order_id"])
        self.assertTrue(any(i["block"] == "Несопоставленные данные 1С" and "РН-9" in i["text"] for i in self.attention()))
        c.post(f"/api/shipments/{sh['id']}/link", {"order_id": self.order_id})
        self.assertFalse(any("РН-9" in i["text"] and i["block"] == "Несопоставленные данные 1С" for i in self.attention()))
        # повторный импорт сохраняет ручную привязку
        pv = c.post("/api/import/preview", {"kind": "sales", "filename": "s.csv", "data": data})
        c.post("/api/import/apply", {"token": pv["token"]})
        self.assertEqual(next(s for s in c.get("/api/shipments") if s["doc_no"] == "РН-9")["order_id"], self.order_id)

    # ---------- 6. Предоплата поставщику ----------
    def test_6_prepay(self):
        c = self.c
        before = c.get(f"/api/dashboard?from={D(0)}&to={D(0)}")
        pid = c.post("/api/pos", {"date": D(-5), "supplier_id": self.sup, "warehouse_id": self.wh["id"], "expected_date": D(10),
                                  "prepay_date": D(-1), "prepay_amount": 50000, "lines": [{"product_id": self.p2, "qty": 50, "price": 1000}]})["id"]
        d = c.get(f"/api/dashboard?from={D(0)}&to={D(0)}")
        self.assertEqual(d["payable"] - before["payable"], 50000)
        self.assertEqual(d["payable_overdue"] - before["payable_overdue"], 50000)
        c.post("/api/payments", {"date": D(0), "counterparty_id": self.sup, "amount": 50000, "direction": "out", "target_type": "po", "target_id": pid})
        d = c.get(f"/api/dashboard?from={D(0)}&to={D(0)}")
        self.assertEqual(d["payable"], before["payable"])


class Users:
    def test_7_users_and_throttle(self):
        c = self.c
        uid = c.post("/api/users", {"login": "manager2", "name": "Второй продажник", "role": "sales", "password": "secret123"})["id"]
        c2 = Client(c.base)
        self.assertEqual(c2.post("/api/login", {"login": "manager2", "password": "secret123"})["role"], "sales")
        self.assertEqual(c2.call("POST", "/api/users", {"login": "x123", "role": "sales", "password": "secret123"}, ok=False)["_status"], 403)
        c.call("DELETE", f"/api/users/{uid}")
        self.assertEqual(c2.call("GET", "/api/me", ok=False)["_status"], 401)
        c3 = Client(c.base)
        codes = [c3.call("POST", "/api/login", {"login": "supply", "password": "wrong"}, ok=False)["_status"] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        server.FAILED_LOGINS.clear()


Acceptance.test_7_users_and_throttle = Users.test_7_users_and_throttle


class Wsgi(unittest.TestCase):
    def test_wsgi_first_run(self):
        import importlib
        import io
        tmp = tempfile.mkdtemp()
        os.environ["SALES_DB"] = os.path.join(tmp, "w.db")
        os.environ["SALES_PASSWORD_FILE"] = os.path.join(tmp, "pw.txt")
        saved = server.CON
        try:
            import wsgi
            importlib.reload(wsgi)
            line = next(l for l in open(os.environ["SALES_PASSWORD_FILE"], encoding="utf-8") if l.startswith("director\t"))
            pw = line.split("\t")[1]
            self.assertNotEqual(pw, db.DEFAULT_PASSWORD)
            out = {}
            body = json.dumps({"login": "director", "password": pw}).encode()
            env = {"REQUEST_METHOD": "POST", "PATH_INFO": "/api/login", "CONTENT_LENGTH": str(len(body)),
                   "wsgi.input": io.BytesIO(body), "wsgi.url_scheme": "https"}
            res = b"".join(wsgi.application(env, lambda st, h: out.update(st=st, h=dict(h))))
            self.assertEqual(out["st"], "200 OK")
            self.assertIn("Secure", out["h"]["Set-Cookie"])
            self.assertEqual(json.loads(res)["role"], "director")
        finally:
            server.CON = saved
            os.environ.pop("SALES_DB")
            os.environ.pop("SALES_PASSWORD_FILE")


class XlsxReader(unittest.TestCase):
    def test_xlsx(self):
        import io
        import zipfile
        import importer
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Л1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Отчёт об остатках</t></si><si><t>Склад</t></si><si><t>Код</t></si><si><t>Количество</t></si><si><t>Склад 1</t></si><si><t>A-1</t></si></sst>')
            z.writestr("xl/styles.xml", '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                       '<row r="3"><c r="A3" t="s"><v>1</v></c><c r="B3" t="s"><v>2</v></c><c r="C3" t="s"><v>3</v></c><c r="D3" s="1"><v>46375</v></c></row>'
                       '<row r="4"><c r="A4" t="s"><v>4</v></c><c r="B4" t="s"><v>5</v></c><c r="C4"><v>12.5</v></c></row></sheetData></worksheet>')
        table = importer.read_xlsx(buf.getvalue())
        recs, headers, mapping, missing = importer.extract(table, "stock", {})
        self.assertEqual(missing, [])
        self.assertEqual(recs, [{"warehouse": "Склад 1", "code": "A-1", "name": "", "qty": 12.5}])
        self.assertEqual(table[1][3], "2026-12-19")   # дата по стилю ячейки


class Features(unittest.TestCase):
    """Критерии приёмки доработок (Project2/TZ.md §13). Своя база, чтобы не зависеть от тестов MVP."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.saved = server.CON
        server.CON = db.connect(os.path.join(cls.tmp, "f.db"))
        db.init(server.CON)
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        c = cls.c = Client(f"http://127.0.0.1:{cls.srv.server_address[1]}")
        c.post("/api/login", {"login": "director", "password": db.DEFAULT_PASSWORD})
        whs = c.get("/api/warehouses")
        cls.W1, cls.W2, cls.W3 = whs[0], whs[1], whs[2]
        cls.A = c.post("/api/counterparties", {"name": "ТОО Альфа", "type": "customer", "deferral_days": 10})["id"]
        cls.B = c.post("/api/counterparties", {"name": "ТОО Бета-Монтаж", "type": "customer", "deferral_days": 3})["id"]
        cls.S = c.post("/api/counterparties", {"name": "ТОО Снаб", "type": "supplier", "deferral_days": 7})["id"]
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        server.CON = cls.saved

    # ---------- помощники ----------
    def product(self, price=100, markup=50):
        type(self).n += 1
        code = f"F-{self.n:03d}"
        return self.c.post("/api/products", {"code": code, "name": f"Товар {code}", "purchase_price": price, "markup": markup})["id"], code

    def stock(self, rows_):
        text = "Склад;Код;Количество\n" + "".join(f"{w['name']};{code};{q}\n" for w, code, q in rows_)
        return self.c.import_csv("stock", text)

    def order(self, wh, lines, **kw):
        body = dict(curator="Петров", date=D(-5), customer_id=self.A, warehouse_id=wh["id"],
                    lines=[{"product_id": p, "qty": q} for p, q in lines])
        body.update(kw)
        return self.c.post("/api/orders", body)["id"]

    def card(self, pid, wh=None):
        cd = self.c.get(f"/api/stock/{pid}")
        return next(w for w in cd["warehouses"] if w["warehouse_id"] == wh["id"]) if wh else cd

    def ship(self, oid, lines, ok=True, **kw):
        body = dict(order_id=oid, doc_date=D(0), proxy_no="Д-1", proxy_date=D(-1), ttn_no="Т-1", ttn_date=D(0),
                    lines=[{"product_id": p, "qty": q} for p, q in lines])
        body.update(kw)
        return self.c.call("POST", "/api/shipments", body, ok=ok)

    def blocks(self, text=None):
        return {i["block"] for i in self.c.get("/api/attention?role=all") if text is None or text in i["text"]}

    DOC_BLOCKS = {"Отгрузки без доверенности или ТТН", "Не выставлена накладная", "ЭСФ: скоро срок", "ЭСФ: срок прошёл"}

    def doc_blocks(self, text):
        return self.blocks(text) & self.DOC_BLOCKS

    def raw(self, path):
        req = urllib.request.Request(self.c.base + path, headers={"Cookie": self.c.cookie})
        with urllib.request.urlopen(req) as r:
            return r.headers, r.read()

    # ---------- 1. Куратор обязателен ----------
    def test_01_curator_required(self):
        p, _ = self.product()
        r = self.c.call("POST", "/api/orders", {"date": D(0), "customer_id": self.A, "warehouse_id": self.W1["id"],
                                                "lines": [{"product_id": p, "qty": 1}]}, ok=False)
        self.assertEqual((r["_status"], r["error"]), (400, "Укажите фамилию куратора"))
        oid = self.order(self.W1, [(p, 1)], curator="Сидорова")
        o = self.c.get(f"/api/orders/{oid}")
        self.assertEqual((o["curator"], o["contractor_id"], o["contractor"]), ("Сидорова", self.A, "ТОО Альфа"))
        r = self.c.call("PUT", f"/api/orders/{oid}", dict(o, curator=" "), ok=False)
        self.assertEqual(r["error"], "Укажите фамилию куратора")
        self.c.put(f"/api/orders/{oid}", dict(o, curator="Ахметов"))
        self.assertTrue(any(h["field"] == "curator" and h["new"] == "Ахметов" for h in self.c.get(f"/api/orders/{oid}")["history"]))

    # ---------- 2. Приход на склад 2 по заказу на склад 1 ----------
    def test_02_receipt_to_other_warehouse(self):
        c = self.c
        p, code = self.product()
        self.stock([(self.W1, code, 0), (self.W2, code, 0)])
        po = c.post("/api/pos", {"date": D(-3), "supplier_id": self.S, "warehouse_id": self.W1["id"], "expected_date": D(5),
                                 "lines": [{"product_id": p, "qty": 50, "price": 100}]})["id"]
        c.post(f"/api/pos/{po}/status", {"status": "ordered"})
        o1 = self.order(self.W1, [(p, 20)])
        o2 = self.order(self.W2, [(p, 30)])
        self.assertEqual(self.card(p, self.W1)["expected_ok"], 50)
        self.assertEqual(self.card(p, self.W2)["shortage"], 30)
        r = c.post("/api/receipts", {"po_id": po, "warehouse_id": self.W2["id"], "doc_date": D(0),
                                     "lines": [{"product_id": p, "qty": 40}]})
        self.assertTrue(r["doc_no"].startswith("ПР-"))
        w1, w2 = self.card(p, self.W1), self.card(p, self.W2)
        self.assertEqual((w2["on_hand"], w2["received"], w2["reserved"], w2["available"], w2["shortage"]), (40, 40, 30, 10, 0))
        self.assertEqual((w1["on_hand"], w1["expected_ok"], w1["shortage"]), (0, 10, 20))     # дефицит склада 1 не закрыт
        self.assertEqual(c.get(f"/api/orders/{o2}")["total_reserved"], 30)
        self.assertEqual(c.get(f"/api/orders/{o1}")["total_reserved"], 0)
        self.assertEqual(c.get(f"/api/pos/{po}")["total_remaining"], 10)
        # срок оплаты поставщику = дата + отсрочка поставщика
        self.assertEqual(c.get(f"/api/receipts/{r['id']}")["due_date"], D(7))

    # ---------- 3. auto_cover: самая ранняя желаемая дата ----------
    def test_03_auto_cover_order(self):
        c = self.c
        p, code = self.product()
        self.stock([(self.W3, code, 0)])
        late = self.order(self.W3, [(p, 10)], desired_date=D(10), date=D(-9))
        none_ = self.order(self.W3, [(p, 10)], date=D(-10))
        early = self.order(self.W3, [(p, 10)], desired_date=D(3), date=D(-1))
        c.post("/api/receipts", {"counterparty_id": self.S, "warehouse_id": self.W3["id"], "lines": [{"product_id": p, "qty": 15, "price": 100}]})
        res = {oid: c.get(f"/api/orders/{oid}") for oid in (late, none_, early)}
        self.assertEqual([res[x]["total_reserved"] for x in (early, late, none_)], [10, 5, 0])
        self.assertEqual(res[early]["eff_status"], "reserve")
        self.assertTrue(any(h["field"] == "auto_reserve" and h["new"].startswith("Автоматически по приходу") for h in res[early]["history"]))
        # настройка отключает автоматическое резервирование
        c.put("/api/settings", {"auto_reserve_on_receipt": 0})
        c.post("/api/receipts", {"counterparty_id": self.S, "warehouse_id": self.W3["id"], "lines": [{"product_id": p, "qty": 5, "price": 100}]})
        self.assertEqual(c.get(f"/api/orders/{late}")["total_reserved"], 5)
        c.put("/api/settings", {"auto_reserve_on_receipt": 1})

    # ---------- 4. Перемещение ----------
    def test_04_transfer(self):
        c = self.c
        p, code = self.product(price=100, markup=50)
        self.stock([(self.W1, code, 30), (self.W3, code, 0)])
        oid = self.order(self.W3, [(p, 10)])
        r = c.call("POST", "/api/transfers", {"from_wh": self.W1["id"], "to_wh": self.W1["id"], "lines": [{"product_id": p, "qty": 1}]}, ok=False)
        self.assertEqual(r["_status"], 400)
        r = c.call("POST", "/api/transfers", {"from_wh": self.W1["id"], "to_wh": self.W3["id"], "ttn_no": "ТТН-5",
                                              "lines": [{"product_id": p, "qty": 1}]}, ok=False)
        self.assertIn("вместе", r["error"])
        t = c.post("/api/transfers", {"from_wh": self.W1["id"], "to_wh": self.W3["id"], "delivery_cost": 5000, "order_id": oid,
                                      "lines": [{"product_id": p, "qty": 10}]})
        self.assertTrue(t["number"].startswith("ПМ-"))
        w1, w3 = self.card(p, self.W1), self.card(p, self.W3)
        self.assertEqual((w1["on_hand"], w1["moved_out"]), (20, 10))
        self.assertEqual((w3["on_hand"], w3["in_transit"], w3["shortage"], w3["shortage_after"]), (0, 10, 10, 0))
        self.assertIn("Перемещения без ТТН", self.blocks(t["number"]))
        r = c.call("POST", f"/api/transfers/{t['id']}/receive", {"date": D(-1)}, ok=False)
        self.assertIn("раньше даты отправки", r["error"])
        c.post(f"/api/transfers/{t['id']}/receive", {"date": D(0)})
        w3 = self.card(p, self.W3)
        self.assertEqual((w3["on_hand"], w3["in_transit"], w3["moved_in"], w3["reserved"]), (10, 0, 10, 10))   # + auto_cover
        ex = c.get(f"/api/expenses?from={D(-1)}&to={D(0)}")
        it = next(e for e in ex["items"] if e["transfer_id"] == t["id"])
        self.assertEqual((it["type"], it["amount"], it["order_id"]), ("transfer_delivery", 5000, oid))
        o = c.get(f"/api/orders/{oid}")
        self.assertEqual(sum(e["amount"] for e in o["expenses"]), 5000)
        self.assertEqual(o["plan_profit_after"], o["plan_profit"] - 5000)
        # после приёмки меняются только стоимость, ТТН, заявка и комментарий
        c.put(f"/api/transfers/{t['id']}", {"delivery_cost": 6000, "ttn_no": "ТТН-5", "ttn_date": D(0), "order_id": oid,
                                            "to_wh": self.W2["id"], "lines": [{"product_id": p, "qty": 99}]})
        tr = c.get(f"/api/transfers/{t['id']}")
        self.assertEqual((tr["delivery_cost"], tr["to_wh"], tr["lines"][0]["qty"]), (6000, self.W3["id"], 10))
        self.assertNotIn("Перемещения без ТТН", self.blocks(t["number"]))
        self.assertEqual(c.call("POST", f"/api/transfers/{t['id']}/cancel", {}, ok=False)["_status"], 400)

    # ---------- 5. Доверенность и ТТН ----------
    def test_05_shipment_proxy_ttn(self):
        c = self.c
        p, code = self.product()
        self.stock([(self.W2, code, 10)])
        oid = self.order(self.W2, [(p, 10)])
        self.assertEqual(self.ship(oid, [(p, 1)], ok=False, proxy_no="")["_status"], 400)
        self.assertIn("ТТН", self.ship(oid, [(p, 1)], ok=False, ttn_no="", ttn_date="")["error"])
        self.assertIn("вместе", self.ship(oid, [(p, 1)], ok=False, invoice_no="Н-1")["error"])
        self.assertIn("раньше даты отгрузки", self.ship(oid, [(p, 1)], ok=False, ttn_date=D(-1))["error"])
        self.assertTrue(self.ship(oid, [(p, 1)])["doc_no"].startswith("ОТ-"))
        sales = ("Дата;Номер;Контрагент;Склад;Код;Количество;Цена;Заявка\n"
                 f"{RU(0)};РН-500;ТОО Альфа;{self.W2['name']};{code};2;150;{c.get(f'/api/orders/{oid}')['number']}\n")
        c.import_csv("sales", sales)
        sh = next(s for s in c.get("/api/shipments") if s["doc_no"] == "РН-500")
        self.assertEqual(sh["source"], "1c")
        self.assertIn("Отгрузки без доверенности или ТТН", self.blocks("РН-500"))
        r = c.call("PUT", f"/api/shipments/{sh['id']}/docs", {"ttn_no": "Т-9", "ttn_date": ""}, ok=False)
        self.assertEqual(r["_status"], 400)
        c.put(f"/api/shipments/{sh['id']}/docs", {"proxy_no": "Д-9", "proxy_date": D(-2), "ttn_no": "Т-9", "ttn_date": D(0)})
        self.assertNotIn("Отгрузки без доверенности или ТТН", self.blocks("РН-500"))
        self.assertEqual(c.get(f"/api/shipments/{sh['id']}")["docs_label"], "Накладная, ЭСФ")

    # ---------- 6. ЭСФ и накладная ----------
    def test_06_esf_deadline(self):
        c = self.c
        c.put("/api/settings", {"docs_control_from": D(-60)})
        p, code = self.product()
        self.stock([(self.W1, code, 0)])
        oid = self.order(self.W1, [(p, 10)], date=D(-20))
        s8 = self.ship(oid, [(p, 1)], doc_no="ЭСФ-8", doc_date=D(-8), ttn_date=D(-8))
        s11 = self.ship(oid, [(p, 1)], doc_no="ЭСФ-11", doc_date=D(-11), ttn_date=D(-11))
        today = self.ship(oid, [(p, 1)], doc_no="НАКЛ-0", doc_date=D(0))
        self.assertIn("ЭСФ: скоро срок", self.blocks("ЭСФ-8"))
        self.assertNotIn("ЭСФ: срок прошёл", self.blocks("ЭСФ-8"))
        self.assertIn("ЭСФ: срок прошёл", self.blocks("ЭСФ-11"))
        att = {(i["block"], i["level"]) for i in c.get("/api/attention?role=all") if "НАКЛ-0" in i["text"]}
        self.assertIn(("Не выставлена накладная", "orange"), att)
        att = {(i["block"], i["level"]) for i in c.get("/api/attention?role=all") if "ЭСФ-8" in i["text"]}
        self.assertIn(("Не выставлена накладная", "red"), att)
        c.put(f"/api/shipments/{s11['id']}/docs", {"esf_no": "ЭСФ-1", "esf_date": D(0), "invoice_no": "Н-1", "invoice_date": D(-11)})
        self.assertEqual(self.doc_blocks("ЭСФ-11"), set())
        self.assertTrue(c.get(f"/api/shipments/{s11['id']}")["docs_complete"])
        # отгрузки до даты начала контроля сигналов не дают
        c.put("/api/settings", {"docs_control_from": D(-9)})
        self.assertEqual(self.doc_blocks("ЭСФ-11"), set())
        self.assertIn("ЭСФ: скоро срок", self.blocks("ЭСФ-8"))
        self.assertTrue(today)

    # ---------- 7. Оригиналы спецификаций ----------
    def test_07_spec_original(self):
        c = self.c
        c.put("/api/settings", {"docs_control_from": D(-60)})
        sp = c.post("/api/specs", {"kind": "customer", "counterparty_id": self.A, "number": "СП-ОРИГ", "status": "signed", "signed_date": D(-15)})["id"]
        self.assertIn("Не возвращены оригиналы спецификаций", self.blocks("СП-ОРИГ"))
        sp2 = c.post("/api/specs", {"kind": "customer", "counterparty_id": self.A, "number": "СП-АВТО", "status": "signed"})["id"]
        self.assertEqual(c.get(f"/api/specs/{sp2}")["signed_date"], D(0))       # ставится автоматически
        self.assertNotIn("Не возвращены оригиналы спецификаций", self.blocks("СП-АВТО"))
        c.put(f"/api/specs/{sp}", {"kind": "customer", "counterparty_id": self.A, "number": "СП-ОРИГ", "status": "signed",
                                   "signed_date": D(-15), "original_date": D(0)})
        self.assertNotIn("Не возвращены оригиналы спецификаций", self.blocks("СП-ОРИГ"))
        self.assertTrue(any(x["id"] == sp and not x["original_missing"] for x in c.get("/api/specs")))

    # ---------- 8. Ручной расход и прибыль после расходов ----------
    def test_08_expense_profit(self):
        c = self.c
        q = f"?from={D(-30)}&to={D(0)}"
        before = c.get("/api/dashboard" + q)
        self.assertEqual(c.call("POST", "/api/expenses", {"date": D(0), "type": "other", "amount": 10}, ok=False)["_status"], 400)
        self.assertEqual(c.call("POST", "/api/expenses", {"date": D(0), "type": "transfer_delivery", "amount": 10}, ok=False)["_status"], 400)
        self.assertEqual(c.call("POST", "/api/expenses", {"date": D(0), "type": "loading", "amount": 0}, ok=False)["_status"], 400)
        eid = c.post("/api/expenses", {"date": D(0), "type": "loading", "amount": 1000, "warehouse_id": self.W1["id"], "doc_no": "АКТ-1"})["id"]
        after = c.get("/api/dashboard" + q)
        self.assertEqual(after["profit_after"], before["profit_after"] - 1000)
        self.assertEqual(after["expenses_total"], before["expenses_total"] + 1000)
        self.assertTrue(any(t["type"] == "loading" for t in after["expenses_by_type"]))
        c.call("DELETE", f"/api/expenses/{eid}")
        self.assertEqual(c.get("/api/dashboard" + q)["profit_after"], before["profit_after"])

    # ---------- 9. Выгрузка в Excel ----------
    def test_09_export_xlsx(self):
        import importer
        import io
        import re
        import zipfile
        headers, data = self.raw("/api/export.xlsx")
        self.assertIn("spreadsheetml", headers["Content-Type"])
        self.assertIn(f"dannye_{D(0)}.xlsx", headers["Content-Disposition"])
        z = zipfile.ZipFile(io.BytesIO(data))
        names = re.findall(r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode())
        for want in ("Номенклатура", "Контрагенты", "Склады", "Резервы по заявкам", "Заявки", "Строки заявок", "Спецификации",
                     "Отгрузки", "Строки отгрузок", "Заказы поставщикам", "Строки заказов", "Приходы", "Строки приходов",
                     "Перемещения", "Строки перемещений", "Оплаты", "Дебиторка", "Обязательства поставщикам", "Расходы",
                     "Прибыль по отгрузкам", "История изменений"):
            self.assertIn(want, names)
        self.assertTrue(any(n.startswith("Остатки") for n in names))
        self.assertTrue(any(n.startswith("Требует внимания") for n in names))
        table = importer.read_xlsx(data)
        self.assertEqual(table[0][:3], ["Код", "Наименование", "Ед."])
        self.assertTrue(any(r[0] == "F-001" for r in table[1:]))
        blob = b"".join(z.read(n) for n in z.namelist()).decode()
        u = db.row(server.CON, "SELECT pw_hash, salt FROM users WHERE login='director'")
        self.assertNotIn(u["pw_hash"], blob)
        self.assertNotIn(u["salt"], blob)
        self.assertNotIn("changeme", blob)

    # ---------- 10. Миграция существующей базы ----------
    def test_10_migration(self):
        path = os.path.join(self.tmp, "old.db")
        con = db.connect(path)
        con.executescript(db.SCHEMA)          # схема MVP без новых колонок и таблиц
        con.execute("INSERT INTO warehouses(name) VALUES('Склад 1')")
        con.execute("INSERT INTO counterparties(name, type) VALUES('ТОО Старый', 'customer')")
        con.execute("INSERT INTO products(code, name) VALUES('OLD-1', 'Старый товар')")
        con.execute("INSERT INTO orders(number, date, customer_id, warehouse_id) VALUES('З-0100', '2026-11-01', 1, 1)")
        con.execute("INSERT INTO stock(warehouse_id, product_id, qty) VALUES(1, 1, 7)")
        con.execute("INSERT INTO imports(kind, at) VALUES('stock', '2026-12-10T09:00:00')")
        con.execute("INSERT INTO shipments(doc_no, doc_date, counterparty_id, warehouse_id) VALUES('РН-1', '2026-12-01', 1, 1)")
        con.commit()
        self.assertNotIn("curator", {r[1] for r in con.execute("PRAGMA table_info(orders)")})
        db.init(con)
        db.init(con)                          # повторный запуск ничего не ломает
        self.assertTrue({"curator", "contractor_id"} <= {r[1] for r in con.execute("PRAGMA table_info(orders)")})
        self.assertIn("esf_date", {r[1] for r in con.execute("PRAGMA table_info(shipments)")})
        self.assertEqual(con.execute("SELECT number FROM orders").fetchone()[0], "З-0100")
        self.assertEqual(con.execute("SELECT at FROM stock_snap WHERE warehouse_id=1").fetchone()[0], "2026-12-10T09:00:00")
        self.assertEqual(con.execute("SELECT source FROM shipments").fetchone()[0], "1c")
        import logic
        s = logic.Snap(con)
        self.assertEqual(s.on_hand[(1, 1)], 7)          # отгрузка до снимка уже учтена в остатке 1С
        self.assertEqual(s.orders[1]["contractor_eff"], 1)
        con.close()

    # ---------- 11. Импорт реализаций с колонками документов ----------
    def test_11_import_shipment_docs(self):
        c = self.c
        p, code = self.product()
        head = "Дата;Номер;Контрагент;Склад;Код;Количество;Цена"
        line = f"{RU(-1)};РН-700;ТОО Альфа;{self.W1['name']};{code};1;150"
        full = (head + ";Доверенность №;Дата доверенности;ТТН №;Дата ТТН;Накладная №;Дата накладной;ЭСФ №;Дата ЭСФ\n"
                + line + f";Д-77;{RU(-2)};ТТН-77;{RU(-1)};Н-77;{RU(-1)};;\n")
        c.import_csv("sales", full)
        sh = next(s for s in c.get("/api/shipments") if s["doc_no"] == "РН-700")
        self.assertEqual((sh["proxy_no"], sh["proxy_date"], sh["ttn_no"], sh["ttn_date"], sh["invoice_no"]),
                         ("Д-77", D(-2), "ТТН-77", D(-1), "Н-77"))
        c.put(f"/api/shipments/{sh['id']}/docs", {"esf_no": "ЭСФ-77", "esf_date": D(0)})
        c.import_csv("sales", head + "\n" + line + "\n")         # повторный импорт без колонок документов
        sh = c.get(f"/api/shipments/{sh['id']}")
        self.assertEqual((sh["ttn_no"], sh["esf_no"], sh["docs_complete"]), ("ТТН-77", "ЭСФ-77", True))

    # ---------- 12. Ручная отгрузка: две части закрывают заявку ----------
    def test_12_manual_shipment_flow(self):
        c = self.c
        p, code = self.product(price=100, markup=50)
        self.stock([(self.W2, code, 10)])
        oid = self.order(self.W2, [(p, 10)])
        c.post(f"/api/orders/{oid}/reserve", {"mode": "all"})
        r = self.ship(oid, [(p, 4)])
        o = c.get(f"/api/orders/{oid}")
        self.assertEqual((o["total_shipped"], o["total_reserved"], o["eff_status"]), (4, 6, "partial"))
        sh = c.get(f"/api/shipments/{r['id']}")
        self.assertEqual((sh["amount"], sh["due_date"], sh["source"]), (600.0, D(10), "manual"))   # цена из заявки, отсрочка 10 дн.
        self.assertEqual(self.card(p, self.W2)["on_hand"], 6)
        bad = self.ship(oid, [(p, 7)], ok=False, doc_no="ОТ-лишнее")
        self.assertEqual(bad["_status"], 400)
        self.assertIn("осталось 6", bad["error"])
        self.ship(oid, [(p, 6)], doc_no="ОТ-ВТОРАЯ")
        o = c.get(f"/api/orders/{oid}")
        self.assertEqual((o["total_remaining"], o["total_reserved"], o["eff_status"]), (0, 0, "shipped"))
        self.assertEqual(self.card(p, self.W2)["on_hand"], 0)
        # изменение и удаление пишутся в историю; с оплатой удалить нельзя
        c.post("/api/payments", {"date": D(0), "counterparty_id": self.A, "amount": 1, "direction": "in",
                                 "target_type": "shipment", "target_id": r["id"]})
        self.assertEqual(c.call("DELETE", f"/api/shipments/{r['id']}", ok=False)["_status"], 400)
        second = next(s for s in c.get("/api/shipments") if s["doc_no"] == "ОТ-ВТОРАЯ")
        c.call("DELETE", f"/api/shipments/{second['id']}")
        self.assertTrue(c.get(f"/api/history?entity=shipment&id={second['id']}"))
        self.assertEqual(c.get(f"/api/orders/{oid}")["total_remaining"], 6)

    # ---------- 13. Импорт не перезаписывает ручную отгрузку ----------
    def test_13_import_keeps_manual(self):
        c = self.c
        p, code = self.product()
        self.stock([(self.W1, code, 5)])
        oid = self.order(self.W1, [(p, 5)])
        r = self.ship(oid, [(p, 2)], doc_no="РН-800")
        sales = f"Дата;Номер;Контрагент;Склад;Код;Количество;Цена\n{RU(0)};РН-800;ТОО Альфа;{self.W1['name']};{code};5;1\n"
        data = base64.b64encode(sales.encode()).decode()
        pv = c.post("/api/import/preview", {"kind": "sales", "filename": "s.csv", "data": data})
        self.assertEqual((pv["exists_manual"], pv["new"], pv["updated"]), (1, 0, 0))
        c.post("/api/import/apply", {"token": pv["token"]})
        sh = c.get(f"/api/shipments/{r['id']}")
        self.assertEqual((sh["source"], sh["lines"][0]["qty"], sh["order_id"]), ("manual", 2, oid))

    # ---------- 14. Заказчик и подрядчик ----------
    def test_14_customer_and_contractor(self):
        c = self.c
        p, code = self.product()
        self.stock([(self.W3, code, 10)])
        oid = self.order(self.W3, [(p, 8)], contractor_id=self.B, curator="Касымов")
        c.post(f"/api/orders/{oid}/reserve", {"mode": "all"})
        o = c.get(f"/api/orders/{oid}")
        self.assertEqual((o["customer"], o["contractor"]), ("ТОО Альфа", "ТОО Бета-Монтаж"))
        res = next(r for r in self.card(p)["reserves"] if r["order_id"] == oid)
        self.assertEqual((res["customer"], res["contractor"], res["curator"]), ("ТОО Альфа", "ТОО Бета-Монтаж", "Касымов"))
        r = self.ship(oid, [(p, 3)], doc_no="ОТ-ПОДР")
        sh = c.get(f"/api/shipments/{r['id']}")
        self.assertEqual((sh["counterparty_id"], sh["contractor"], sh["due_date"]), (self.A, "ТОО Бета-Монтаж", D(10)))
        rv = c.get("/api/receivables")
        self.assertTrue(any(x["id"] == r["id"] and x["counterparty_id"] == self.A for x in rv["items"]))
        self.assertFalse(any(b["counterparty"] == "ТОО Бета-Монтаж" for b in rv["by_counterparty"]))
        _, data = self.raw("/api/export.xlsx")
        import io
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIn("ТОО Бета-Монтаж", "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/worksheets")))
        o2 = self.order(self.W3, [(p, 1)])
        self.assertEqual(c.get(f"/api/orders/{o2}")["contractor_id"], self.A)



    # ---------- Инвентаризация: фактические остатки вручную ----------
    def test_20_inventory(self):
        c = self.c
        p, code = self.product()
        p2, code2 = self.product()
        self.stock([(self.W1, code, 10), (self.W1, code2, 4)])
        # отгрузка после загрузки: по учёту 10 − 3 = 7
        oid = self.order(self.W1, [(p, 3)])
        self.ship(oid, [(p, 3)])
        form = c.get(f"/api/inventory/{self.W1['id']}")
        self.assertEqual(next(l for l in form["lines"] if l["product_id"] == p)["qty"], 7)
        # пересчитали склад: факт 5 по первой позиции, вторую не трогали
        r = c.post("/api/inventories", {"warehouse_id": self.W1["id"], "comment": "Пересчёт", "lines": [{"product_id": p, "qty": 5}]})
        self.assertEqual(r["changed"], 1)
        self.assertEqual(self.card(p, self.W1)["on_hand"], 5)
        self.assertEqual(self.card(p2, self.W1)["on_hand"], 4)          # непересчитанная позиция — как по учёту
        inv = c.get(f"/api/inventories/{r['id']}")
        self.assertEqual((inv["lines"][0]["qty_before"], inv["lines"][0]["qty"], inv["lines"][0]["diff"]), (7, 5, -2))
        # ручная отгрузка после инвентаризации учитывается сверху
        o2 = self.order(self.W1, [(p, 1)])
        self.ship(o2, [(p, 1)], doc_no="ОТ-ПОСЛЕ-ИНВ")
        self.assertEqual(self.card(p, self.W1)["on_hand"], 4)
        # отрицательный факт и пустой список не принимаются
        self.assertEqual(c.call("POST", "/api/inventories", {"warehouse_id": self.W1["id"], "lines": [{"product_id": p, "qty": -1}]}, ok=False)["_status"], 400)
        self.assertEqual(c.call("POST", "/api/inventories", {"warehouse_id": self.W1["id"], "lines": []}, ok=False)["_status"], 400)
        self.assertTrue(any(i["id"] == r["id"] for i in c.get("/api/inventories")))
        # в Excel — лист инвентаризаций и отгрузки по складам
        import io
        import zipfile
        _, data = self.raw("/api/export.xlsx")
        z = zipfile.ZipFile(io.BytesIO(data))
        wb = z.read("xl/workbook.xml").decode()
        self.assertIn("Отгрузки по складам", wb)
        self.assertIn("Инвентаризации", wb)
        sheets = {x[0]: x for x in server.export_sheets(server.CON)}
        head, rows_ = sheets["Отгрузки по складам"][1], sheets["Отгрузки по складам"][2]
        mine = [r_ for r_ in rows_ if r_[0] == self.W1["name"] and r_[1] == code]
        self.assertEqual(mine[0][head.index("Отгружено, кол-во")], 4)   # 3 + 1 с этого склада
        self.assertTrue(any(str(r_[0]).startswith("Итого по складу") for r_ in rows_))
        self.assertIn("Склад", sheets["Строки отгрузок"][1])

    # ---------- Пользователи: права, удаление, вход руководителя в аккаунт ----------
    def test_21_users_access(self):
        d = self.c
        uid = d.post("/api/users", {"login": "mgr1", "name": "Менеджер Один", "role": "sales", "password": "secret1",
                                    "perms": ["catalog"]})["id"]
        m = Client(self.c.base)
        m.post("/api/login", {"login": "mgr1", "password": "secret1"})
        self.assertEqual(m.get("/api/me")["perms"], ["catalog"])
        # товар без цены — можно (catalog), с ценой — нет права prices
        m.post("/api/products", {"name": "Без цены"})
        self.assertEqual(m.call("POST", "/api/products", {"name": "С ценой", "purchase_price": 10}, ok=False)["_status"], 403)
        for path in ("/api/dashboard", "/api/profit", "/api/export.xlsx"):
            self.assertEqual(m.call("GET", path, ok=False)["_status"], 403, path)
        self.assertEqual(m.call("POST", "/api/inventories", {"warehouse_id": self.W1["id"], "lines": []}, ok=False)["_status"], 403)
        self.assertEqual(m.call("POST", "/api/expenses", {"type": "other", "amount": 1, "date": D(0)}, ok=False)["_status"], 403)
        self.assertEqual(m.call("POST", "/api/users", {"login": "x"}, ok=False)["_status"], 403)
        # руководитель выдаёт права — действуют сразу
        d.put(f"/api/users/{uid}", {"perms": ["catalog", "prices", "profit"]})
        m.post("/api/products", {"name": "С ценой", "purchase_price": 10, "sale_price": 15})
        m.get("/api/dashboard")
        # вход руководителя в аккаунт менеджера (без пароля) и возврат
        dd = Client(self.c.base)
        dd.post("/api/login", {"login": "director", "password": db.DEFAULT_PASSWORD})
        dd.post(f"/api/users/{uid}/login-as")
        me = dd.get("/api/me")
        self.assertEqual((me["login"], me["impersonator"]), ("mgr1", "Руководитель"))
        pid = dd.post("/api/products", {"name": "От имени менеджера"})["id"]
        hist = dd.get(f"/api/history?entity=product&id={pid}")
        self.assertIn("вход руководителя", hist[0]["user"])
        self.assertEqual(dd.call("POST", "/api/password", {"old": "x", "new": "yyyyyy"}, ok=False)["_status"], 400)
        self.assertEqual(dd.call("POST", f"/api/users/{uid}/login-as", ok=False)["_status"], 403)   # в аккаунте менеджера — не руководитель
        dd.post("/api/login-back")
        self.assertEqual(dd.get("/api/me")["role"], "director")
        self.assertEqual(dd.call("POST", f"/api/users/{d.get('/api/me')['id']}/login-as", ok=False)["_status"], 400)
        # удаление: доступ закрыт сразу, логин свободен, в истории имя остаётся
        d.call("DELETE", f"/api/users/{uid}")
        self.assertEqual(m.call("GET", "/api/me", ok=False)["_status"], 401)
        self.assertEqual(Client(self.c.base).call("POST", "/api/login", {"login": "mgr1", "password": "secret1"}, ok=False)["_status"], 401)
        self.assertNotIn("mgr1", [u["login"] for u in d.get("/api/users")])
        self.assertIn("(удалён)", d.get(f"/api/history?entity=product&id={pid}")[0]["user"])
        d.post("/api/users", {"login": "mgr1", "name": "Новый", "role": "supply", "password": "secret2"})


class Projects(unittest.TestCase):
    """Несколько проектов: у каждого своя номенклатура, цены, контрагенты и документы; пользователи общие."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.saved = (server.CON, server.CORE_PATH, dict(server.PROJECT_CONS))
        server.PROJECT_CONS.clear()
        server.open_db(os.path.join(cls.tmp, "proj.db"))
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.d = Client(cls.base)
        cls.d.post("/api/login", {"login": "director", "password": db.DEFAULT_PASSWORD})
        cls.s = Client(cls.base)
        cls.s.post("/api/login", {"login": "sales", "password": db.DEFAULT_PASSWORD})

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        for c in server.PROJECT_CONS.values():
            c.close()
        server.PROJECT_CONS.clear()
        server.CON, server.CORE_PATH = cls.saved[0], cls.saved[1]
        server.PROJECT_CONS.update(cls.saved[2])

    def test_projects(self):
        d, s = self.d, self.s
        meta = d.get("/api/meta")
        self.assertEqual([p["name"] for p in meta["projects"]], [db.MAIN_PROJECT_NAME])
        self.assertEqual(meta["project"]["id"], 1)
        # в основном проекте — своя позиция и цена
        d.post("/api/products", {"code": "X-1", "name": "Кабель", "purchase_price": 100, "markup": 20})
        # менеджер не может создать проект
        r = s.call("POST", "/api/projects", {"name": "Чужой"}, ok=False)
        self.assertEqual(r["_status"], 403)
        # руководитель создаёт проект с копией номенклатуры — и сразу в него переключается
        pid = d.post("/api/projects", {"name": "Объект Б", "copy_catalog": True})["id"]
        self.assertEqual(d.get("/api/meta")["project"]["name"], "Объект Б")
        self.assertTrue(os.path.exists(os.path.join(self.tmp, f"proj_p{pid}.db")))
        self.assertEqual([w["name"] for w in d.get("/api/warehouses")], ["Склад 1", "Склад 2", "Склад 3"])
        p2 = next(p for p in d.get("/api/products") if p["code"] == "X-1")
        # в новом проекте своё ценообразование: меняем цену — основной проект не затронут
        d.put(f"/api/products/{p2['id']}", {"code": "X-1", "name": "Кабель", "purchase_price": 150, "sale_price": 300})
        self.assertAlmostEqual(next(p for p in d.get("/api/products") if p["code"] == "X-1")["markup"], 100, places=2)
        # менеджер (в своей сессии всё ещё основной проект) видит старую цену и сам заводит контрагента
        self.assertEqual(s.get("/api/meta")["project"]["id"], 1)
        self.assertEqual(next(p for p in s.get("/api/products") if p["code"] == "X-1")["purchase_price"], 100)
        s.post("/api/counterparties", {"name": "ТОО Только в основном", "type": "supplier"})
        # менеджер переключается в проект Б — контрагента основного проекта там нет
        s.post(f"/api/projects/{pid}/switch")
        self.assertNotIn("ТОО Только в основном", [c["name"] for c in s.get("/api/counterparties")])
        self.assertEqual(next(p for p in s.get("/api/products") if p["code"] == "X-1")["purchase_price"], 150)
        # заявка в проекте Б не видна в основном
        cust = s.post("/api/counterparties", {"name": "ТОО Заказчик Б", "type": "customer"})["id"]
        wh = s.get("/api/warehouses")[0]["id"]
        s.post("/api/orders", {"date": D(0), "customer_id": cust, "warehouse_id": wh, "curator": "Ли",
                               "lines": [{"product_id": p2["id"], "qty": 2, "sale_price": 300}]})
        self.assertEqual(len(s.get("/api/orders")), 1)
        d.post("/api/projects/1/switch")
        self.assertEqual(len(d.get("/api/orders")), 0)
        # переименование — только руководитель
        self.assertEqual(s.call("PUT", f"/api/projects/{pid}", {"name": "Х"}, ok=False)["_status"], 403)
        d.put(f"/api/projects/{pid}", {"name": "Объект «Б»"})
        # сводка руководителя — по каждому проекту отдельно; менеджеру недоступна
        dash = d.get("/api/dashboard/projects")
        self.assertEqual([x["project"] for x in dash], [db.MAIN_PROJECT_NAME, "Объект «Б»"])
        self.assertTrue(dash[0]["current"])
        self.assertIn("profit_calc", dash[1])
        self.assertEqual(s.call("GET", "/api/dashboard/projects", ok=False)["_status"], 403)
        # пользователи общие: новый пользователь сразу видит оба проекта
        d.post("/api/users", {"login": "novik", "name": "Новик", "role": "supply", "password": "secret1"})
        n = Client(self.base)
        n.post("/api/login", {"login": "novik", "password": "secret1"})
        self.assertEqual(len(n.get("/api/projects")), 2)
        # повторное открытие базы (перезапуск сервера) сохраняет проекты и их данные
        server.open_db(os.path.join(self.tmp, "proj.db"))
        s2 = Client(self.base)
        s2.post("/api/login", {"login": "sales", "password": db.DEFAULT_PASSWORD})
        s2.post(f"/api/projects/{pid}/switch")
        self.assertEqual(len(s2.get("/api/orders")), 1)
        # после выхода и нового входа открывается последний выбранный проект
        s2.post("/api/logout")
        s2.post("/api/login", {"login": "sales", "password": db.DEFAULT_PASSWORD})
        self.assertEqual(s2.get("/api/meta")["project"]["id"], pid)


if __name__ == "__main__":
    unittest.main()
