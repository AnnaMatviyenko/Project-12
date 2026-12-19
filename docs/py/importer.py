"""Импорт отчётов 1С (xlsx/csv) и перенос данных из Excel / Google-таблицы.

Двухшаговый процесс: preview() разбирает файл и показывает, что будет сделано,
apply() применяет. Повторная загрузка безопасна: документ (номер + дата)
обновляется, а не дублируется; остатки заменяются снимком.
"""
import csv
import io
import json
import re
import secrets
import zipfile
from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET

import logic
from db import get_settings, now_ts, row, rows, set_setting

# поле: (подпись, обязательное, синонимы заголовков по умолчанию)
FIELDS = {
    "stock": OrderedDict([
        ("warehouse", ("Склад", True, ["склад"])),
        ("code", ("Код / артикул", True, ["код", "артикул", "код номенклатуры"])),
        ("name", ("Номенклатура", False, ["номенклатура", "наименование", "товар"])),
        ("qty", ("Количество", True, ["количество", "остаток", "конечный остаток", "кол-во"])),
    ]),
    "sales": OrderedDict([
        ("date", ("Дата", True, ["дата", "дата документа"])),
        ("doc_no", ("Номер документа", True, ["номер", "номер документа", "документ"])),
        ("counterparty", ("Контрагент", True, ["контрагент", "покупатель", "клиент"])),
        ("warehouse", ("Склад", True, ["склад"])),
        ("code", ("Код / артикул", True, ["код", "артикул", "код номенклатуры"])),
        ("name", ("Номенклатура", False, ["номенклатура", "наименование", "товар"])),
        ("qty", ("Количество", True, ["количество", "кол-во"])),
        ("price", ("Цена", False, ["цена"])),
        ("amount", ("Сумма", False, ["сумма", "сумма с ндс", "сумма продажи"])),
        ("cost", ("Себестоимость (сумма)", False, ["себестоимость"])),
        ("key", ("Ключ заявки (заказ / комментарий)", False, ["заявка", "заказ покупателя", "заказ", "комментарий", "основание"])),
        # даты документов стоят раньше номеров, иначе «Дата ТТН» сопоставится с номером ТТН
        ("proxy_date", ("Дата доверенности", False, ["дата доверенности"])),
        ("ttn_date", ("Дата ТТН", False, ["дата ттн"])),
        ("invoice_date", ("Дата накладной", False, ["дата накладной"])),
        ("esf_date", ("Дата ЭСФ", False, ["дата эсф"])),
        ("proxy_no", ("Доверенность №", False, ["доверенность №", "номер доверенности", "доверенность"])),
        ("ttn_no", ("ТТН №", False, ["ттн №", "номер ттн", "ттн"])),
        ("invoice_no", ("Накладная №", False, ["накладная №", "номер накладной", "накладная"])),
        ("esf_no", ("ЭСФ №", False, ["эсф №", "номер эсф", "эсф"])),
    ]),
    "receipts": OrderedDict([
        ("date", ("Дата", True, ["дата", "дата документа"])),
        ("doc_no", ("Номер документа", True, ["номер", "номер документа", "документ"])),
        ("counterparty", ("Поставщик", True, ["поставщик", "контрагент"])),
        ("warehouse", ("Склад", True, ["склад"])),
        ("code", ("Код / артикул", True, ["код", "артикул", "код номенклатуры"])),
        ("name", ("Номенклатура", False, ["номенклатура", "наименование", "товар"])),
        ("qty", ("Количество", True, ["количество", "кол-во"])),
        ("price", ("Цена", False, ["цена"])),
        ("amount", ("Сумма", False, ["сумма", "сумма с ндс"])),
        ("key", ("Ключ заказа поставщику", False, ["заказ поставщику", "заказ", "комментарий", "основание"])),
    ]),
    "payments": OrderedDict([
        ("date", ("Дата", True, ["дата"])),
        ("doc_no", ("Номер документа", False, ["номер", "номер документа", "документ"])),
        ("counterparty", ("Контрагент", True, ["контрагент", "плательщик", "получатель"])),
        ("amount", ("Сумма", True, ["сумма"])),
        ("direction", ("Направление (входящая/исходящая)", True, ["направление", "вид операции", "вид", "тип"])),
        ("basis", ("Основание / назначение", False, ["основание", "назначение платежа", "назначение", "комментарий"])),
    ]),
    "products": OrderedDict([
        ("code", ("Код / артикул 1С", True, ["код", "артикул"])),
        ("name", ("Наименование", True, ["наименование", "номенклатура", "товар"])),
        ("unit", ("Ед. изм.", False, ["ед. изм.", "ед.изм.", "единица", "ед"])),
        ("group", ("Группа", False, ["группа"])),
        ("purchase_price", ("Цена закупа", True, ["цена закупа", "закуп", "закупочная цена"])),
        ("markup", ("Наценка %", False, ["наценка %", "наценка", "наценка, %"])),
        ("min_stock", ("Мин. остаток", False, ["мин. остаток", "минимальный остаток", "минимум"])),
    ]),
    "orders": OrderedDict([
        ("number", ("Номер заявки", True, ["номер заявки", "номер", "заявка", "№"])),
        ("date", ("Дата заявки", True, ["дата заявки", "дата"])),
        ("customer", ("Заказчик", True, ["заказчик", "контрагент", "клиент", "покупатель"])),
        ("contractor", ("Подрядчик", False, ["подрядчик", "получатель"])),
        ("curator", ("Куратор", False, ["куратор", "куратор (фамилия)"])),
        ("warehouse", ("Склад", True, ["склад"])),
        ("desired_date", ("Желаемая дата отгрузки", False, ["желаемая дата отгрузки", "дата отгрузки", "срок отгрузки"])),
        ("code", ("Код / артикул", True, ["код", "артикул"])),
        ("qty", ("Количество", True, ["количество", "кол-во"])),
        ("sale_price", ("Цена продажи", False, ["цена продажи", "цена"])),
        ("purchase_price", ("Закуп", False, ["закуп", "цена закупа"])),
        ("comment", ("Комментарий", False, ["комментарий", "примечание"])),
    ]),
}
KIND_LABELS = {"stock": "Остатки товаров", "sales": "Реализации", "receipts": "Поступления",
               "payments": "Оплаты", "products": "Номенклатура и цены (из Excel)",
               "orders": "Открытые заявки (из Google-таблицы)"}
DOC_KINDS = ("sales", "receipts")
SHIP_DOC_FIELDS = ["proxy_no", "proxy_date", "ttn_no", "ttn_date", "invoice_no", "invoice_date", "esf_no", "esf_date"]
CARRY = {"stock": ["warehouse"], "sales": ["date", "doc_no", "counterparty", "warehouse", "key"],
         "receipts": ["date", "doc_no", "counterparty", "warehouse", "key"],
         "orders": ["number", "date", "customer", "contractor", "curator", "warehouse", "desired_date", "comment"]}

_PENDING = {}


# ---------------- чтение файлов ----------------
def _col_index(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(data):
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    # первый лист книги
    sheet_path = "xl/worksheets/sheet1.xml"
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        first = wb.find("m:sheets/m:sheet", ns)
        rid = first.get("{%s}id" % ns["r"])
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        for rel in rels:
            if rel.get("Id") == rid:
                target = rel.get("Target").lstrip("/")
                sheet_path = target if target.startswith("xl/") else "xl/" + target
    except (KeyError, AttributeError, ET.ParseError):
        pass
    # стили, чтобы отличать даты от чисел
    date_styles = set()
    if "xl/styles.xml" in z.namelist():
        st = ET.fromstring(z.read("xl/styles.xml"))
        custom = {}
        nf = st.find("m:numFmts", ns)
        if nf is not None:
            for f in nf:
                custom[int(f.get("numFmtId"))] = f.get("formatCode", "").lower()
        xfs = st.find("m:cellXfs", ns)
        if xfs is not None:
            for i, xf in enumerate(xfs):
                fid = int(xf.get("numFmtId", 0))
                code = re.sub(r"\[[^\]]*\]|\"[^\"]*\"", "", custom.get(fid, ""))
                if 14 <= fid <= 22 or (code and re.search(r"[dy]", code) and not re.search(r"[0#]", code)):
                    date_styles.add(i)
    root = ET.fromstring(z.read(sheet_path))
    out = []
    for r in root.iter("{%s}row" % ns["m"]):
        vals = {}
        for c in r.findall("m:c", ns):
            ref = c.get("r")
            t = c.get("t")
            v = c.find("m:v", ns)
            if t == "s" and v is not None:
                val = shared[int(v.text)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
            elif v is not None:
                val = v.text
                if t not in ("str", "b", "e"):
                    try:
                        num = float(val)
                        if c.get("s") and int(c.get("s")) in date_styles:
                            val = (date(1899, 12, 30) + timedelta(days=int(num))).isoformat()
                        else:
                            val = num
                    except ValueError:
                        pass
            else:
                val = ""
            vals[_col_index(ref) if ref else len(vals)] = val
        if vals:
            row_ = [""] * (max(vals) + 1)
            for i, v in vals.items():
                row_[i] = v
            out.append(row_)
    return out


def read_csv(data):
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:5000]
    delim = max([";", ",", "\t"], key=lambda c: sample.count(c))
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim)]


def read_table(filename, data):
    if filename.lower().endswith((".xlsx", ".xlsm")) or data[:2] == b"PK":
        return read_xlsx(data)
    return read_csv(data)


# ---------------- нормализация значений ----------------
def norm(s):
    return re.sub(r"\s+", " ", str(s or "").replace("\xa0", " ")).strip().lower()


def to_num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace("\xa0", "").replace(" ", "").replace("₸", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def to_date(v):
    if v is None or v == "":
        return None
    if isinstance(v, float):
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()
    s = str(v).strip()
    m = re.match(r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})", s)
    if m:
        dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        yy += 2000 if yy < 100 else 0
        return date(yy, mm, dd).isoformat()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return s[:10]
    try:
        num = float(s.replace(",", "."))
        return (date(1899, 12, 30) + timedelta(days=int(num))).isoformat()
    except ValueError:
        return None


def to_str(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v if v is not None else "").replace("\xa0", " ").strip()


def to_direction(v):
    s = norm(v)
    if s in ("in", "+") or any(x in s for x in ("вход", "поступ", "приход", "от покупат", "оплата от")):
        return "in"
    if s in ("out", "-") or any(x in s for x in ("исход", "списан", "расход", "поставщику", "оплата поставщ")):
        return "out"
    return None


# ---------------- шаблоны колонок ----------------
def get_template(con, kind):
    st = get_settings(con)
    return st.get(f"template_{kind}") or {}


def save_template(con, kind, tpl):
    set_setting(con, f"template_{kind}", {k: v for k, v in tpl.items() if v})


def detect_columns(table, kind, template):
    """Находит строку заголовков и сопоставляет колонки полям."""
    fields = FIELDS[kind]
    best = (-1, None, {})
    for ri, r in enumerate(table[:30]):
        headers = [norm(to_str(x)) for x in r]
        mapping = {}
        for f, (_label, _req, syn) in fields.items():
            wanted = [norm(template[f])] if template.get(f) else []
            wanted += syn
            for w in wanted:
                if w in headers and headers.index(w) not in mapping.values():
                    mapping[f] = headers.index(w)
                    break
            else:
                for w in wanted:
                    hit = next((i for i, h in enumerate(headers) if h and w in h and i not in mapping.values()), None)
                    if hit is not None:
                        mapping[f] = hit
                        break
        score = sum(2 if fields[f][1] else 1 for f in mapping)
        if score > best[0]:
            best = (score, ri, mapping)
    _, header_row, mapping = best
    headers = [to_str(x) for x in table[header_row]] if header_row is not None else []
    missing = [fields[f][0] for f, (l, req, s) in fields.items() if req and f not in mapping]
    return header_row, mapping, headers, missing


def extract(table, kind, template):
    header_row, mapping, headers, missing = detect_columns(table, kind, template)
    recs = []
    if missing:
        return recs, headers, mapping, missing
    last = {}
    for r in table[header_row + 1:]:
        get = lambda f: r[mapping[f]] if f in mapping and mapping[f] < len(r) else ""
        first = norm(to_str(r[0])) if r else ""
        if not any(to_str(x) for x in r) or first.startswith("итог"):
            continue
        rec = {}
        for f in FIELDS[kind]:
            v = get(f)
            if f in ("qty", "price", "amount", "cost", "purchase_price", "markup", "min_stock", "sale_price"):
                rec[f] = to_num(v)
            elif f in ("date", "desired_date") or f.endswith("_date"):
                rec[f] = to_date(v)
            elif f == "direction":
                rec[f] = to_direction(v)
            else:
                rec[f] = to_str(v)
        for f in CARRY.get(kind, []):
            if rec.get(f) in (None, ""):
                rec[f] = last.get(f)
            else:
                last[f] = rec[f]
        # строка-группа (например, «Склад 1» без количества) — только запомнить
        if kind != "payments" and "qty" in FIELDS[kind] and rec.get("qty") is None:
            continue
        recs.append(rec)
    return recs, headers, mapping, missing


# ---------------- сопоставление ----------------
class Resolver:
    def __init__(self, con):
        self.prod_code = {norm(p["code"]): p["id"] for p in rows(con, "SELECT id, code FROM products")}
        self.prod_name = {norm(p["name"]): p["id"] for p in rows(con, "SELECT id, name FROM products")}
        self.wh = {norm(w["name"]): w["id"] for w in rows(con, "SELECT id, name FROM warehouses")}
        self.cp = {norm(c["name"]): c["id"] for c in rows(con, "SELECT id, name FROM counterparties")}
        self.alias = defaultdict(dict)
        for a in rows(con, "SELECT * FROM aliases"):
            self.alias[a["kind"]][norm(a["ext"])] = a["target_id"]
        self.orders = sorted(rows(con, "SELECT id, number FROM orders"), key=lambda o: -len(o["number"]))
        self.pos = sorted(rows(con, "SELECT id, number FROM purchase_orders"), key=lambda o: -len(o["number"]))

    def product(self, code, name=""):
        c = norm(code)
        if c and c in self.prod_code:
            return self.prod_code[c]
        if c and c in self.alias["product"]:
            return self.alias["product"][c]
        n = norm(name)
        if n and n in self.alias["product"]:
            return self.alias["product"][n]
        if n and n in self.prod_name:
            return self.prod_name[n]
        return None

    def warehouse(self, name):
        n = norm(name)
        return self.wh.get(n) or self.alias["warehouse"].get(n)

    def counterparty(self, name):
        n = norm(name)
        return self.cp.get(n) or self.alias["counterparty"].get(n)

    @staticmethod
    def _find_number(key, docs):
        k = norm(key)
        if not k:
            return None
        for o in docs:
            num = norm(o["number"])
            if k == num:
                return o["id"]
        for o in docs:
            num = re.escape(norm(o["number"]))
            if re.search(r"(?<![\w-])" + num + r"(?![\w])", k):
                return o["id"]
        return None

    def order(self, key):
        return self._find_number(key, self.orders)

    def po(self, key):
        return self._find_number(key, self.pos)


def _unmatched(kind, recs, res):
    out = {"product": OrderedDict(), "warehouse": OrderedDict(), "counterparty": OrderedDict()}
    for r in recs:
        if "code" in r and kind not in ("products",):
            if not res.product(r.get("code"), r.get("name", "")):
                ext = r.get("code") or r.get("name")
                if ext:
                    out["product"][ext] = r.get("name", "")
        if "warehouse" in r and r.get("warehouse") and not res.warehouse(r["warehouse"]):
            out["warehouse"][r["warehouse"]] = ""
        for cpf in (("customer", "contractor") if kind == "orders" else ("counterparty",)):
            if r.get(cpf) and not res.counterparty(r[cpf]):
                out["counterparty"][r[cpf]] = ""
    return {k: [{"ext": e, "name": n} for e, n in v.items()] for k, v in out.items()}


def _group_docs(recs):
    docs = OrderedDict()
    for r in recs:
        if not r.get("doc_no") or not r.get("date"):
            continue
        docs.setdefault((r["doc_no"], r["date"]), []).append(r)
    return docs


# ---------------- предпросмотр ----------------
def preview(con, kind, filename, data, token=None):
    if kind not in FIELDS:
        raise ValueError("Неизвестный тип импорта")
    if token and token in _PENDING:
        p = _PENDING[token]
        recs, headers, mapping, missing = p["recs"], p["headers"], p["mapping"], []
        filename = p["filename"]
    else:
        table = read_table(filename, data)
        recs, headers, mapping, missing = extract(table, kind, get_template(con, kind))
        token = secrets.token_hex(8)
    res = Resolver(con)
    result = dict(token=token, kind=kind, kind_label=KIND_LABELS[kind], filename=filename, headers=headers,
                  mapping={f: headers[i] if i < len(headers) else "" for f, i in mapping.items()},
                  fields={f: v[0] for f, v in FIELDS[kind].items()},
                  missing=missing, rows=len(recs), unmatched=_unmatched(kind, recs, res), sample=recs[:15])
    if missing:
        result["error"] = "Не найдены обязательные колонки: " + ", ".join(missing) + \
                          ". Проверьте файл или настройте шаблон колонок."
        return result
    _PENDING[token] = dict(kind=kind, filename=filename, recs=recs, headers=headers, mapping=mapping)
    if kind in DOC_KINDS:
        table = "shipments" if kind == "sales" else "receipts"
        docs = _group_docs(recs)
        new = upd = unlinked = manual = 0
        for (no, dt), lines in docs.items():
            ex = row(con, f"SELECT * FROM {table} WHERE doc_no=? AND doc_date=?", (no, dt))
            if ex and ex.get("source") == "manual":
                manual += 1          # внесён вручную в приложении — импорт его не перезаписывает
                continue
            if ex:
                upd += 1
            else:
                new += 1
            key = lines[0].get("key")
            link = res.order(key) if kind == "sales" else res.po(key)
            if not link and not (ex and ex.get("order_id" if kind == "sales" else "po_id")):
                unlinked += 1
        result.update(docs=len(docs), new=new, updated=upd, unlinked=unlinked, exists_manual=manual)
    elif kind == "stock":
        whs = {r["warehouse"] for r in recs if r.get("warehouse")}
        result.update(new=len(recs), updated=0, warehouses=sorted(whs))
    elif kind == "payments":
        new = upd = 0
        for r in recs:
            if _find_payment(con, res, r):
                upd += 1
            else:
                new += 1
        result.update(new=new, updated=upd, bad_direction=sum(1 for r in recs if not r.get("direction")))
    elif kind == "products":
        codes = {norm(p["code"]) for p in rows(con, "SELECT code FROM products")}
        new = sum(1 for r in recs if norm(r["code"]) not in codes)
        result.update(new=new, updated=len(recs) - new)
    elif kind == "orders":
        nums = {norm(o["number"]) for o in rows(con, "SELECT number FROM orders")}
        groups = {r["number"] for r in recs if r.get("number")}
        exist = sum(1 for n in groups if norm(n) in nums)
        result.update(docs=len(groups), new=len(groups) - exist, updated=0, skipped_existing=exist)
    return result


def _find_payment(con, res, r):
    cp = res.counterparty(r.get("counterparty"))
    if not cp or not r.get("date") or not r.get("direction"):
        return None
    if r.get("doc_no"):
        return row(con, "SELECT id FROM payments WHERE source='1c' AND doc_no=? AND date=? AND direction=? AND counterparty_id=?",
                   (r["doc_no"], r["date"], r["direction"], cp))
    return row(con, "SELECT id FROM payments WHERE source='1c' AND doc_no='' AND date=? AND direction=? AND counterparty_id=? AND amount=?",
               (r["date"], r["direction"], cp, r.get("amount")))


# ---------------- применение ----------------
def apply(con, token, user_id, now=None, update_prices=False):
    p = _PENDING.get(token)
    if not p:
        raise ValueError("Предпросмотр устарел — загрузите файл ещё раз")
    kind, recs = p["kind"], p["recs"]
    res = Resolver(con)
    now = now or datetime.now().isoformat(timespec="seconds")
    stats = defaultdict(int)
    if kind == "stock":
        agg = defaultdict(float)
        whs = set()
        for r in recs:
            w, pr = res.warehouse(r["warehouse"]), res.product(r["code"], r.get("name"))
            if w:
                whs.add(w)
            if not w or not pr:
                stats["skipped"] += 1
                continue
            agg[(w, pr)] += r["qty"] or 0
        for w in whs:
            con.execute("DELETE FROM stock WHERE warehouse_id=?", (w,))
        for (w, pr), q in agg.items():
            con.execute("INSERT INTO stock(warehouse_id, product_id, qty) VALUES(?,?,?)", (w, pr, q))
        snap_at = now_ts()
        for w in whs:
            con.execute("INSERT INTO stock_snap(warehouse_id, at) VALUES(?,?) ON CONFLICT(warehouse_id) DO UPDATE SET at=excluded.at",
                        (w, snap_at))
        stats["applied"] = len(agg)
        stats["warehouses"] = len(whs)
        stats["auto_reserved"] = len(logic.auto_cover(con, user_id, whs))
    elif kind in DOC_KINDS:
        whs = _apply_docs(con, kind, recs, res, now, stats)
        if kind == "receipts" and whs:
            stats["auto_reserved"] = len(logic.auto_cover(con, user_id, whs))
    elif kind == "payments":
        for r in recs:
            cp = res.counterparty(r.get("counterparty"))
            if not cp or not r.get("date") or not r.get("direction") or not r.get("amount"):
                stats["skipped"] += 1
                continue
            tt, tid = _payment_target(con, res, r, cp)
            ex = _find_payment(con, res, r)
            if ex:
                con.execute("UPDATE payments SET amount=?, basis=? WHERE id=?", (r["amount"], r.get("basis", ""), ex["id"]))
                stats["updated"] += 1
            else:
                con.execute("INSERT INTO payments(date, counterparty_id, amount, direction, basis, doc_no, source, target_type, target_id, created_at)"
                            " VALUES(?,?,?,?,?,?,'1c',?,?,?)",
                            (r["date"], cp, r["amount"], r["direction"], r.get("basis", ""), r.get("doc_no", ""), tt, tid, now))
                stats["new"] += 1
    elif kind == "products":
        for r in recs:
            if not r.get("code") or not r.get("name"):
                stats["skipped"] += 1
                continue
            ex = row(con, "SELECT * FROM products WHERE code=?", (r["code"],))
            vals = dict(name=r["name"], unit=r.get("unit") or "шт", grp=r.get("group") or "",
                        purchase_price=r.get("purchase_price") or 0, markup=r.get("markup") or 0,
                        min_stock=r.get("min_stock") or 0)
            if ex:
                if abs((ex["purchase_price"] or 0) - vals["purchase_price"]) > 0.001:
                    con.execute("INSERT INTO history(at, user_id, entity, entity_id, field, old, new) VALUES(?,?,?,?,?,?,?)",
                                (now, user_id, "product", ex["id"], "purchase_price", str(ex["purchase_price"]), str(vals["purchase_price"])))
                con.execute("UPDATE products SET name=:name, unit=:unit, grp=:grp, purchase_price=:purchase_price,"
                            " markup=:markup, min_stock=:min_stock WHERE id=:id", dict(vals, id=ex["id"]))
                stats["updated"] += 1
            else:
                con.execute("INSERT INTO products(code, name, unit, grp, purchase_price, markup, min_stock)"
                            " VALUES(:code,:name,:unit,:grp,:purchase_price,:markup,:min_stock)", dict(vals, code=r["code"]))
                stats["new"] += 1
    elif kind == "orders":
        _apply_orders(con, recs, res, user_id, now, stats)
    log_kind = kind if kind in ("stock", "sales", "receipts", "payments") else "migration_" + kind
    con.execute("INSERT INTO imports(kind, at, user_id, filename, stats) VALUES(?,?,?,?,?)",
                (log_kind, now, user_id, p["filename"], json.dumps(dict(stats), ensure_ascii=False)))
    con.commit()
    _PENDING.pop(token, None)
    return dict(stats)


def _payment_target(con, res, r, cp):
    basis = r.get("basis") or ""
    if not basis:
        return None, None
    table = "shipments" if r["direction"] == "in" else "receipts"
    for d in rows(con, f"SELECT id, doc_no FROM {table} WHERE counterparty_id=?", (cp,)):
        if d["doc_no"] and re.search(r"(?<![\w])" + re.escape(norm(d["doc_no"])) + r"(?![\w])", norm(basis)):
            return ("shipment" if table == "shipments" else "receipt"), d["id"]
    if r["direction"] == "in":
        oid = res.order(basis)
        if oid:
            return "order", oid
    else:
        pid = res.po(basis)
        if pid:
            return "po", pid
    return None, None


def _apply_docs(con, kind, recs, res, now, stats):
    head, lines_t, fk, link_col, key_col = (
        ("shipments", "shipment_lines", "shipment_id", "order_id", "order_key") if kind == "sales"
        else ("receipts", "receipt_lines", "receipt_id", "po_id", "po_key"))
    touched = set()
    for (no, dt), lines in _group_docs(recs).items():
        first = lines[0]
        cp, wh = res.counterparty(first.get("counterparty")), res.warehouse(first.get("warehouse"))
        if not cp or not wh:
            stats["skipped_docs"] += 1
            continue
        key = first.get("key") or ""
        link = res.order(key) if kind == "sales" else res.po(key)
        ex = row(con, f"SELECT * FROM {head} WHERE doc_no=? AND doc_date=?", (no, dt))
        if ex and ex.get("source") == "manual":
            stats["exists_manual"] += 1          # внесён вручную — не перезаписываем
            continue
        touched.add(wh)
        if ex:
            link = link or ex[link_col]          # ручная привязка сохраняется
            con.execute(f"UPDATE {head} SET counterparty_id=?, warehouse_id=?, {link_col}=?, {key_col}=?, imported_at=? WHERE id=?",
                        (cp, wh, link, key, now, ex["id"]))
            con.execute(f"DELETE FROM {lines_t} WHERE {fk}=?", (ex["id"],))
            doc_id = ex["id"]
            stats["updated"] += 1
        else:
            cur = con.execute(f"INSERT INTO {head}(doc_no, doc_date, counterparty_id, warehouse_id, {link_col}, {key_col}, imported_at)"
                              " VALUES(?,?,?,?,?,?,?)", (no, dt, cp, wh, link, key, now))
            doc_id = cur.lastrowid
            stats["new"] += 1
        if not link:
            stats["unlinked"] += 1
        if kind == "sales":
            # колонки документов: пустые значения в файле не затирают введённые вручную
            docs = {f: first.get(f) for f in SHIP_DOC_FIELDS if first.get(f)}
            if docs:
                con.execute(f"UPDATE shipments SET {', '.join(f + '=?' for f in docs)} WHERE id=?", (*docs.values(), doc_id))
        for l in lines:
            pr = res.product(l.get("code"), l.get("name"))
            if not pr or not l.get("qty"):
                stats["skipped_lines"] += 1
                continue
            q = l["qty"]
            amount = l.get("amount")
            price = l.get("price")
            if amount is None and price is not None:
                amount = price * q
            if price is None and amount is not None:
                price = amount / q if q else 0
            if kind == "sales":
                con.execute("INSERT INTO shipment_lines(shipment_id, product_id, qty, price, amount, cost) VALUES(?,?,?,?,?,?)",
                            (doc_id, pr, q, price or 0, amount or 0, l.get("cost")))
            else:
                con.execute("INSERT INTO receipt_lines(receipt_id, product_id, qty, price, amount) VALUES(?,?,?,?,?)",
                            (doc_id, pr, q, price or 0, amount or 0))
    return touched


def _apply_orders(con, recs, res, user_id, now, stats):
    groups = OrderedDict()
    for r in recs:
        if r.get("number"):
            groups.setdefault(r["number"], []).append(r)
    for num, lines in groups.items():
        if row(con, "SELECT id FROM orders WHERE number=?", (num,)):
            stats["skipped_existing"] += 1
            continue
        f = lines[0]
        cp, wh = res.counterparty(f.get("customer")), res.warehouse(f.get("warehouse"))
        if not cp or not wh or not f.get("date"):
            stats["skipped"] += 1
            continue
        has_price = any(l.get("sale_price") for l in lines)
        status = "calc" if has_price else "new"
        contractor = res.counterparty(f.get("contractor")) if f.get("contractor") else None
        cur = con.execute("INSERT INTO orders(number, date, customer_id, contractor_id, curator, warehouse_id, desired_date, manager_id, comment, status, status_changed_at, created_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                          (num, f["date"], cp, contractor or cp, f.get("curator") or "", wh, f.get("desired_date"), user_id,
                           f.get("comment") or "", status, now, now))
        oid = cur.lastrowid
        for i, l in enumerate(lines):
            pid = res.product(l.get("code"))
            if not pid or not l.get("qty"):
                stats["skipped_lines"] += 1
                continue
            prod = row(con, "SELECT * FROM products WHERE id=?", (pid,))
            pp = l.get("purchase_price") if l.get("purchase_price") is not None else prod["purchase_price"]
            sp = l.get("sale_price") if l.get("sale_price") is not None else round(pp * (1 + (prod["markup"] or 0) / 100), 2)
            con.execute("INSERT INTO order_lines(order_id, product_id, qty, purchase_price, sale_price, pos) VALUES(?,?,?,?,?,?)",
                        (oid, pid, l["qty"], pp, sp, i))
        stats["new"] += 1
