'use strict';
/* Версия для GitHub Pages: серверный код на Python выполняется прямо в браузере (Pyodide),
   база SQLite хранится в IndexedDB этого браузера. Запросы интерфейса к /api/... перехватываются здесь. */
(function () {
  const PY_FILES = ['db.py', 'logic.py', 'importer.py', 'xlsx_writer.py', 'server.py', 'demo.py'];
  const DB = '/data/data.db';
  const SID = 'sales_sid';

  const loader = document.createElement('div');
  loader.id = 'pyLoader';
  loader.innerHTML = '<div class="card" style="max-width:420px;text-align:center"><h2 style="margin-top:0">Загрузка приложения…</h2>' +
    '<p class="muted">Первый запуск занимает 10–30 секунд: в браузер загружается движок расчётов. Потом открывается быстрее.</p>' +
    '<p class="muted small" id="pyStep">Подготовка…</p></div>';
  loader.style.cssText = 'position:fixed;inset:0;background:#f4f6f9;display:flex;align-items:center;justify-content:center;z-index:100;padding:16px';
  document.addEventListener('DOMContentLoaded', () => document.body.appendChild(loader));
  const step = (t) => { const el = document.getElementById('pyStep'); if (el) el.textContent = t; };

  let py = null;
  const sync = (populate) => new Promise((res, rej) => py.FS.syncfs(populate, (e) => (e ? rej(e) : res())));

  const ready = (async () => {
    step('Загрузка Python…');
    py = await loadPyodide();
    step('Загрузка SQLite…');
    await py.loadPackage(['sqlite3', 'hashlib']);
    py.FS.mkdirTree('/data');
    py.FS.mount(py.FS.filesystems.IDBFS, {}, '/data');
    await sync(true);
    step('Загрузка модулей приложения…');
    py.FS.mkdirTree('/app');
    for (const f of PY_FILES) {
      const r = await fetch('py/' + f, { cache: 'no-cache' });
      if (!r.ok) throw new Error('Не удалось загрузить ' + f);
      py.FS.writeFile('/app/' + f, await r.text());
    }
    step('Открытие базы…');
    py.runPython(`
import os, sys
os.environ["SALES_NO_WAL"] = "1"
sys.path.insert(0, "/app")
import server, demo
server.open_db("${DB}")
demo.seed(server.CON)

import base64, io, zipfile, glob

def close_all():
    for c in list(server.PROJECT_CONS.values()):
        c.close()
    server.PROJECT_CONS.clear()
    server.CON.close()

def backup_js():
    """Все проекты одним файлом: zip с основной базой и базами проектов."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(glob.glob("/data/*.db")):
            z.write(f, os.path.basename(f))
    return base64.b64encode(buf.getvalue()).decode("ascii")

def restore_js(b64):
    data = base64.b64decode(b64)
    if data[:15] == b"SQLite format 3":
        files = {"data.db": data}                       # копия старого формата — один проект
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = {os.path.basename(n): z.read(n) for n in z.namelist() if n.endswith(".db")}
        if "data.db" not in files:
            return "В архиве нет основной базы data.db"
    close_all()
    for f in glob.glob("/data/*.db*"):
        os.remove(f)
    for n, b in files.items():
        with open("/data/" + n, "wb") as fh:
            fh.write(b)
    return ""

def dispatch_js(method, path, cookie, body):
    code, ctype, data, extra = server.dispatch(method, path, cookie, body.encode("utf-8") if body else b"", False)
    text_like = ctype.startswith("text/") or "json" in ctype or "javascript" in ctype
    payload = data.decode("utf-8", "replace") if text_like else base64.b64encode(data).decode("ascii")
    return [code, ctype, payload, extra.get("Set-Cookie", ""), 0 if text_like else 1, extra.get("Content-Disposition", "")]
`);
    await sync(false);
    loader.remove();
    return py;
  })().catch((e) => {
    step('Ошибка: ' + e.message + '. Обновите страницу.');
    throw e;
  });

  const realFetch = window.fetch.bind(window);
  let saving = Promise.resolve();
  window.fetch = async (url, opts = {}) => {
    if (typeof url !== 'string' || !url.startsWith('/api/')) return realFetch(url, opts);
    await ready;
    const method = (opts.method || 'GET').toUpperCase();
    const sid = localStorage.getItem(SID);
    const fn = py.globals.get('dispatch_js');
    const res = fn(method, url, sid ? 'sid=' + sid : '', opts.body || '');
    const [code, ctype, text, setCookie, isB64, disp] = res.toJs();
    res.destroy(); fn.destroy();
    if (setCookie) {
      const m = setCookie.match(/^sid=([^;]*)/);
      if (m && m[1]) localStorage.setItem(SID, m[1]); else localStorage.removeItem(SID);
    }
    if (method !== 'GET') { saving = saving.then(() => sync(false)).catch(() => {}); await saving; }
    if (isB64) {
      const bin = atob(text); const buf = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
      const h = { 'Content-Type': ctype }; if (disp) h['Content-Disposition'] = disp;
      return new Response(buf, { status: code, headers: h });
    }
    return new Response(text, { status: code, headers: { 'Content-Type': ctype } });
  };

  /* резервная копия, восстановление, сброс */
  window.PAGES = {
    async backup() {
      await ready;
      const bin = atob(py.globals.get('backup_js')());
      const data = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) data[i] = bin.charCodeAt(i);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([data], { type: 'application/zip' }));
      a.download = 'sales-control-' + new Date().toISOString().slice(0, 10) + '.zip';
      a.click(); URL.revokeObjectURL(a.href);
    },
    async restore(file) {
      await ready;
      const buf = new Uint8Array(await file.arrayBuffer());
      const head = new TextDecoder().decode(buf.slice(0, 15));
      if (head !== 'SQLite format 3' && !(buf[0] === 0x50 && buf[1] === 0x4b)) { alert('Это не файл резервной копии'); return; }
      if (!confirm('Заменить все данные (все проекты) в этом браузере данными из файла?')) return;
      let s = ''; const CH = 0x8000;
      for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
      const err = py.globals.get('restore_js')(btoa(s));
      if (err) { alert(err); return; }
      await sync(false);
      localStorage.removeItem(SID);
      location.reload();
    },
    async reset() {
      if (!confirm('Удалить все данные в этом браузере и загрузить демо-данные заново?')) return;
      await ready;
      py.runPython('close_all()');
      for (const f of py.FS.readdir('/data')) if (f !== '.' && f !== '..') py.FS.unlink('/data/' + f);
      await sync(false);
      localStorage.removeItem(SID);
      location.reload();
    },
  };

  document.addEventListener('DOMContentLoaded', () => {
    const card = document.getElementById('loginForm');
    if (card) {
      const hint = document.createElement('div');
      hint.className = 'warn small';
      hint.innerHTML = '<b>Демо-версия.</b> Логины: <b>director</b>, <b>sales</b>, <b>supply</b>, пароль <b>changeme</b>.<br>' +
        'Данные хранятся только в этом браузере на этом устройстве и не видны другим пользователям.';
      card.appendChild(hint);
    }
    const me = document.querySelector('.topbar .me');
    if (me) {
      const tools = document.createElement('span');
      tools.innerHTML = '<button class="btn link" style="color:#cfe0ff" onclick="PAGES.backup()" title="Скачать файл со всеми данными всех проектов">Копия</button> · ' +
        '<label class="btn link" style="color:#cfe0ff;display:inline;min-width:0;font-size:inherit;cursor:pointer" title="Загрузить данные из файла копии">Восстановить<input type="file" accept=".zip,.db" hidden onchange="PAGES.restore(this.files[0])"></label> · ' +
        '<button class="btn link" style="color:#cfe0ff" onclick="PAGES.reset()" title="Удалить данные и загрузить демо">Сброс</button> · ';
      me.prepend(tools);
    }
  });
})();
