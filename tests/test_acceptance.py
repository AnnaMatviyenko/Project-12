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
        oid = c.post("/api/orders", {"date": D(-25), "customer_id": self.cust, "warehouse_id": self.wh["id"], "desired_date": D(-10),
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
        oid = c.post("/api/orders", {"date": D(0), "customer_id": self.cust, "warehouse_id": self.wh["id"], "desired_date": D(7),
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
        oid = c.post("/api/orders", {"date": D(-3), "customer_id": self.cust, "warehouse_id": self.wh["id"]})["id"]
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
        # продажник не может менять закуп
        r = c2.call("PUT", f"/api/products/{self.p1}", {"code": "A-1", "name": "Кабель", "purchase_price": 1, "markup": 20}, ok=False)
        self.assertEqual(r["_status"], 403)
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


if __name__ == "__main__":
    unittest.main()
