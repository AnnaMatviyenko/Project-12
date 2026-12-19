'use strict';
/* ============ утилиты ============ */
const S = { meta: null, user: null, prefill: null, dirty: false };
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const NF = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const NF0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
const NF3 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 3 });
const money = (x) => (x === null || x === undefined || x === '') ? '—' : NF.format(Math.round(x * 100) / 100) + ' ₸';
const money0 = (x) => (x === null || x === undefined) ? '—' : NF0.format(x) + ' ₸';
const qty = (x) => (x === null || x === undefined) ? '—' : NF3.format(x);
const fmtD = (s) => { if (!s) return '—'; s = String(s); const d = `${s.slice(8, 10)}.${s.slice(5, 7)}.${s.slice(0, 4)}`; return s.length > 10 ? d + ' ' + s.slice(11, 16) : d; };
const num = (v) => { if (v === null || v === undefined || v === '') return 0; const n = parseFloat(String(v).replace(/\s/g, '').replace(',', '.')); return isNaN(n) ? 0 : n; };
const today = () => S.meta?.today || new Date().toISOString().slice(0, 10);
const addDays = (iso, n) => { const d = new Date(iso + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
const ROLE = { sales: 'Продажи', supply: 'Снабжение', director: 'Руководитель' };
const CPTYPE = { customer: 'Заказчик', supplier: 'Поставщик', both: 'Заказчик и поставщик' };
const cpName = (id) => S.meta.counterparties.find((c) => c.id === id)?.name || '—';
const isCustomer = (c) => c.type === 'customer' || c.type === 'both';
const isSupplier = (c) => c.type === 'supplier' || c.type === 'both';
const can = (p) => S.user.role === 'director' || (S.user.perms || []).includes(p);  // права доступа, задаёт руководитель
const canPrice = () => can('prices');
const isDir = () => S.user.role === 'director';

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined, credentials: 'same-origin' });
  let data = null;
  try { data = await r.json(); } catch (e) { /* пусто */ }
  if (r.status === 401 && url !== '/api/login') { showLogin(); throw new Error('Требуется вход'); }
  if (!r.ok) throw new Error((data && data.error) || `Ошибка ${r.status}`);
  return data;
}
const GET = (u) => api('GET', u);
const POST = (u, b) => api('POST', u, b || {});
const PUT = (u, b) => api('PUT', u, b || {});
const DEL = (u) => api('DELETE', u);

let toastTimer;
function toast(msg, err) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (err ? ' error' : '');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add('hidden'), err ? 6000 : 3000);
}
async function run(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; } catch (e) { toast(e.message, true); throw e; }
}
function openModal(html) { $('#modalBody').innerHTML = html; $('#modal').classList.remove('hidden'); const f = $('#modalBody input, #modalBody select'); if (f) f.focus(); }
function closeModal() { $('#modal').classList.add('hidden'); $('#modalBody').innerHTML = ''; }
$('#modal').addEventListener('mousedown', (e) => { if (e.target.id === 'modal') closeModal(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

function options(list, sel, { val = (x) => x.id, label = (x) => x.name, empty } = {}) {
  let h = empty !== undefined ? `<option value="">${esc(empty)}</option>` : '';
  for (const x of list) { const v = val(x); h += `<option value="${esc(v)}" ${String(v) === String(sel ?? '') ? 'selected' : ''}>${esc(label(x))}</option>`; }
  return h;
}
function formData(form) {
  const o = {};
  for (const el of form.elements) { if (el.name) o[el.name] = el.type === 'checkbox' ? el.checked : el.value; }
  return o;
}
const pill = (text, cls = '') => `<span class="pill ${cls}">${esc(text)}</span>`;
const ORDER_PILL = { new: 'blue', calc: 'blue', spec: 'orange', reserve: '', partial: 'orange', shipped: 'green', closed: 'green', cancelled: '' };
const PO_PILL = { draft: '', spec: 'orange', ordered: 'blue', partial: 'orange', received: 'green', cancelled: '' };
const SPEC_PILL = { draft: 'orange', sent: 'blue', signed: 'green', not_required: '', annulled: '' };

/* ============ таблица: поиск, сортировка, итоги, выгрузка ============ */
const TBL = {};
function table(id, cols, rows, opts = {}) {
  TBL[id] = { cols, rows, opts, q: '', sort: opts.sort ?? null, dir: opts.dir ?? 1 };
  const tools = opts.noTools ? '' : `<div class="tbl-tools">
    ${opts.noSearch ? '' : `<input type="search" placeholder="Поиск…" oninput="tblSearch('${id}', this.value)">`}
    ${opts.tools || ''}<span class="spacer"></span>
    <span class="muted small" id="tblcnt-${id}"></span>
    <button class="btn small" onclick="tblExport('${id}')">⇩ Excel/CSV</button></div>`;
  return `<div class="tbl">${tools}<div class="tbl-wrap"><table id="tbl-${id}">${tblHead(id)}<tbody></tbody><tfoot></tfoot></table></div></div>`;
}
function tblHead(id) {
  const t = TBL[id];
  return '<thead><tr>' + t.cols.map((c, i) => `<th class="${c.num ? 'num' : ''}" onclick="tblSort('${id}', ${i})">${esc(c.t)}${t.sort === i ? (t.dir > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('') + '</tr></thead>';
}
const cellVal = (c, r) => (c.v ? c.v(r) : r[c.k]);
const cellHtml = (c, r) => (c.f ? c.f(r) : (c.num ? qty(r[c.k]) : esc(r[c.k] ?? '')));
const strip = (h) => { const d = document.createElement('div'); d.innerHTML = h; return d.textContent.trim(); };
function tblRows(id) {
  const t = TBL[id];
  let rs = t.rows;
  if (t.q) {
    const q = t.q.toLowerCase();
    rs = rs.filter((r) => t.cols.some((c) => strip(String(cellHtml(c, r))).toLowerCase().includes(q)));
  }
  if (t.sort !== null) {
    const c = t.cols[t.sort];
    rs = [...rs].sort((a, b) => { const x = cellVal(c, a), y = cellVal(c, b); return (x > y ? 1 : x < y ? -1 : 0) * t.dir; });
  }
  return rs;
}
function tblRender(id) {
  const t = TBL[id]; const el = $(`#tbl-${id}`); if (!el) return;
  const rs = tblRows(id);
  el.querySelector('thead').outerHTML = tblHead(id);
  const href = t.opts.href;
  el.querySelector('tbody').innerHTML = rs.length ? rs.map((r) => {
    const cls = [(href ? 'click' : ''), (t.opts.rowCls ? t.opts.rowCls(r) : '')].join(' ');
    const on = href ? ` onclick="if(!event.target.closest('a,button,input,select'))location.hash='${esc(href(r))}'"` : '';
    return `<tr class="${cls}"${on}>` + t.cols.map((c) => `<td class="${c.num ? 'num' : ''} ${c.cls ? c.cls(r) : ''}">${cellHtml(c, r)}</td>`).join('') + '</tr>';
  }).join('') : `<tr><td colspan="${t.cols.length}" class="empty">${esc(t.opts.empty || 'Нет данных')}</td></tr>`;
  if (t.cols.some((c) => c.sum)) {
    el.querySelector('tfoot').innerHTML = '<tr>' + t.cols.map((c, i) => {
      if (i === 0) return '<td>Итого</td>';
      if (!c.sum) return '<td></td>';
      const s = rs.reduce((a, r) => a + (num(cellVal(c, r)) || 0), 0);
      return `<td class="num">${c.money ? money(s) : qty(s)}</td>`;
    }).join('') + '</tr>';
  }
  const cnt = $(`#tblcnt-${id}`); if (cnt) cnt.textContent = `${rs.length} из ${t.rows.length}`;
}
function tblSearch(id, q) { TBL[id].q = q; tblRender(id); }
function tblSort(id, i) { const t = TBL[id]; if (t.sort === i) t.dir = -t.dir; else { t.sort = i; t.dir = 1; } tblRender(id); }
function tblExport(id) {
  const t = TBL[id]; const rs = tblRows(id);
  const q = (s) => { s = String(s ?? ''); return /[";\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
  const lines = [t.cols.map((c) => q(c.t)).join(';')];
  for (const r of rs) {
    lines.push(t.cols.map((c) => {
      const v = cellVal(c, r);
      if (c.num && typeof v === 'number') return String(v).replace('.', ',');
      return q(strip(String(cellHtml(c, r))));
    }).join(';'));
  }
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
  a.download = `${t.opts.file || id}_${today()}.csv`; a.click(); URL.revokeObjectURL(a.href);
}
function mount(html, after) { $('#main').innerHTML = html; for (const id of Object.keys(TBL)) if ($(`#tbl-${id}`)) tblRender(id); if (after) after(); window.scrollTo(0, 0); }

/* ============ навигация ============ */
const NAV = [
  ['Главное', [['#/', 'Требует внимания', null, 'att'], ['#/dashboard', 'Сводка руководителя', 'profit']]],
  ['Продажи', [['#/orders', 'Заявки'], ['#/specs', 'Спецификации'], ['#/shipments', 'Отгрузки'], ['#/receivables', 'Дебиторка']]],
  ['Снабжение', [['#/stock', 'Остатки и дефицит'], ['#/pos', 'Заказы поставщикам'], ['#/receipts', 'Приходы'], ['#/transfers', 'Перемещения'], ['#/inventory', 'Инвентаризация'], ['#/payables', 'Оплаты поставщикам']]],
  ['Деньги', [['#/payments', 'Оплаты'], ['#/expenses', 'Расходы'], ['#/profit', 'Прибыль', 'profit']]],
  ['Справочники', [['#/products', 'Номенклатура и цены'], ['#/counterparties', 'Контрагенты'], ['#/warehouses', 'Склады']]],
  ['Данные', [['#/import', 'Импорт из 1С', 'import'], ['#/migration', 'Перенос данных', 'import'], ['#/history', 'История изменений'], ['#/settings', 'Настройки']]],
];
function renderNav() {
  const cur = location.hash || '#/';
  $('#nav').innerHTML = NAV.map(([g, items]) => `<div class="grp">${esc(g)}</div>` + items.filter(([, , perm]) => !perm || can(perm)).map(([h, t, _r, badge]) => {
    const active = h === '#/' ? (cur === '#/' || cur === '') : cur.startsWith(h);
    return `<a href="${h}" class="${active ? 'active' : ''}">${esc(t)}${badge ? `<span class="cnt hidden" id="badge-${badge}"></span>` : ''}</a>`;
  }).join('')).join('');
  updateBadge();
}
async function updateBadge() {
  try {
    const items = await GET('/api/attention');
    const red = items.filter((i) => i.level === 'red').length;
    const b = $('#badge-att'); if (b) { b.textContent = red; b.classList.toggle('hidden', !red); }
  } catch (e) { /* ignore */ }
}
function renderImportBadge() {
  const li = S.meta.last_import; const last = [li.stock, li.sales, li.receipts].filter(Boolean).sort().pop();
  const el = $('#importBadge');
  el.textContent = last ? `Данные обновлены: ${fmtD(last)}` : 'Остатки не внесены';
  el.classList.toggle('stale', !!S.meta.import_stale);
  el.title = (S.meta.import_stale ? 'Остатки давно не обновлялись — данные могут быть неактуальны. ' : '') + 'Последняя инвентаризация, загрузка остатков или документов из 1С';
  el.onclick = () => { location.hash = can('inventory') || !can('import') ? '#/inventory' : '#/import'; };
  el.style.cursor = 'pointer';
}
async function loadMeta() { S.meta = await GET('/api/meta'); S.user = S.meta.user; renderImportBadge(); renderProjects(); renderImpersonation(); }
function renderImpersonation() {
  let b = $('#impBar');
  $('#exportAll').classList.toggle('hidden', !can('export'));
  if (!S.user.impersonator) { if (b) b.remove(); document.body.classList.remove('imp'); return; }
  if (!b) { b = document.createElement('div'); b.id = 'impBar'; b.className = 'imp-bar'; document.body.prepend(b); }
  document.body.classList.add('imp');
  b.innerHTML = `Вы в аккаунте <b>${esc(S.user.name)}</b> (${ROLE[S.user.role]}) — вход руководителя ${esc(S.user.impersonator)}. Всё, что вы делаете, записывается в историю с этой пометкой.
    <button class="btn small" onclick="loginBack()">Вернуться в свой аккаунт</button>`;
}
async function loginBack() { await run(() => POST('/api/login-back')); location.hash = '#/settings'; await start(); }
async function loginAs(id) {
  const u = S.meta.users.find((x) => x.id === id);
  if (!confirm(`Войти в аккаунт «${u.name}»? Вы увидите приложение так, как видит его этот менеджер, и сможете работать от его имени.`)) return;
  await run(() => POST(`/api/users/${id}/login-as`)); closeModal(); location.hash = '#/'; await start();
}

/* ============ проекты ============ */
function renderProjects() {
  const sel = $('#projSel'); if (!sel) return;
  const cur = S.meta.project ? S.meta.project.id : null;
  sel.innerHTML = options(S.meta.projects || [], cur) + (isDir() ? '<option value="__new">+ Новый проект…</option><option value="__manage">Управление проектами…</option>' : '');
  sel.onchange = () => {
    const v = sel.value; sel.value = cur;
    if (v === '__new') return projForm();
    if (v === '__manage') { location.hash = '#/projects'; return; }
    projSwitch(+v);
  };
  document.title = (S.meta.project && (S.meta.projects || []).length > 1 ? S.meta.project.name + ' · ' : '') + 'Контроль продаж и снабжения';
}
async function projSwitch(id) {
  if (S.dirty && !confirm('Есть несохранённые изменения. Переключить проект?')) return;
  await run(() => POST(`/api/projects/${id}/switch`));
  S.dirty = false; IMP.preview = null;
  const p = (S.meta.projects || []).find((x) => x.id === id);
  const h = location.hash || '#/';
  // карточки документов относятся к прежнему проекту — возвращаемся к списку
  const m = h.match(/^#(\/[a-z]+)\/(\d+|new)/);
  if (m) location.hash = '#' + m[1]; else router();
  toast('Проект: ' + (p ? p.name : id));
}
function projForm(id) {
  const p = id ? S.meta.projects.find((x) => x.id === id) : null;
  openModal(`<h2>${p ? 'Переименовать проект' : 'Новый проект'}</h2><form id="projF" onsubmit="event.preventDefault();projSave(${id || 'null'})"><div class="form-grid">
    <label class="wide">Название проекта<input name="name" value="${esc(p ? p.name : '')}" required placeholder="Например: ЖК «Алатау»"></label>
    ${p ? '' : `<label class="wide check"><input type="checkbox" name="copy_catalog"> Скопировать номенклатуру с ценами и контрагентов из текущего проекта «${esc(S.meta.project ? S.meta.project.name : '')}»</label>
    <div class="wide muted small">У проекта будут свои товары, цены закупа и продажи, контрагенты, заявки, склады и остатки. Склады и настройки копируются из текущего проекта. Пользователи общие для всех проектов.</div>`}
    </div><div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">${p ? 'Сохранить' : 'Создать и перейти'}</button></div></form>`);
}
async function projSave(id) {
  const b = formData($('#projF'));
  if (id) { await run(() => PUT('/api/projects/' + id, b), 'Сохранено'); closeModal(); router(); return; }
  await run(() => POST('/api/projects', b), 'Проект создан');
  closeModal(); location.hash = '#/products'; router();
}

const ROUTES = [];
const R = (rx, fn) => ROUTES.push([new RegExp('^' + rx + '$'), fn]);
async function router() {
  closeModal();
  $('#nav').classList.remove('open');
  const h = (location.hash || '#/').slice(1).split('?')[0] || '/';
  for (const k of Object.keys(TBL)) delete TBL[k];
  renderNav();
  for (const [rx, fn] of ROUTES) {
    const m = h.match(rx);
    if (m) {
      $('#main').innerHTML = '<div class="empty">Загрузка…</div>';
      try { await loadMeta(); await fn(...m.slice(1)); } catch (e) { $('#main').innerHTML = `<div class="warn red">${esc(e.message)}</div>`; }
      return;
    }
  }
  $('#main').innerHTML = '<div class="empty">Страница не найдена</div>';
}
window.addEventListener('hashchange', router);
$('#burger').onclick = () => $('#nav').classList.toggle('open');

/* ============ вход ============ */
function showLogin() { $('#app').classList.add('hidden'); $('#login').classList.remove('hidden'); }
$('#loginForm').onsubmit = async (e) => {
  e.preventDefault(); $('#loginErr').textContent = '';
  try { await POST('/api/login', formData(e.target)); start(); } catch (err) { $('#loginErr').textContent = err.message; }
};
$('#logout').onclick = async () => { await POST('/api/logout'); showLogin(); };
async function start() {
  try { await loadMeta(); } catch (e) { return showLogin(); }
  $('#login').classList.add('hidden'); $('#app').classList.remove('hidden');
  $('#meName').textContent = `${S.user.name} · ${ROLE[S.user.role]}`;
  router();
}
// обновление данных: раз в минуту для экранов без редактирования
setInterval(() => { if (!S.dirty && $('#modal').classList.contains('hidden') && !$('#app').classList.contains('hidden') && !document.hidden) { const y = window.scrollY; router().then(() => window.scrollTo(0, y)); } }, 60000);
document.addEventListener('input', (e) => { if (e.target.closest('.editor')) S.dirty = true; });
window.addEventListener('hashchange', () => { S.dirty = false; });

R('/projects', async () => {
  if (!isDir()) { mount('<div class="warn">Управлять проектами может только руководитель.</div>'); return; }
  const list = await GET('/api/projects');
  mount(`<div class="row"><h1>Проекты</h1><span class="spacer"></span><button class="btn primary" onclick="projForm()">+ Новый проект</button></div>
    ${table('projs', [{ k: 'name', t: 'Проект', f: (p) => esc(p.name) + (p.current ? ' ' + pill('текущий', 'green') : '') }, { k: 'created_at', t: 'Создан', f: (p) => fmtD(p.created_at) },
    { k: 'id', t: '', f: (p) => `${p.current ? '' : `<button class="btn small" onclick="projSwitch(${p.id})">Перейти</button> `}<button class="btn small" onclick="projForm(${p.id})">Переименовать</button>` }], list, { noSearch: true })}
    <div class="card small muted">Каждый проект ведётся отдельно: своя номенклатура и цены, контрагенты, заявки, заказы, склады, остатки, оплаты и настройки. Менеджеры выбирают проект в шапке. Создавать проекты может только руководитель; сводка по всем проектам — в «Сводке руководителя».</div>`);
});

/* ============ Требует внимания ============ */
let ATT_ROLE = null;
R('/', async () => {
  const role = S.user.role === 'director' ? (ATT_ROLE || 'all') : S.user.role;
  const items = await GET('/api/attention?role=' + role);
  const blocks = {};
  for (const i of items) (blocks[i.block] = blocks[i.block] || []).push(i);
  const red = items.filter((i) => i.level === 'red').length;
  const tabs = S.user.role === 'director' ? `<div class="tabs">${[['all', 'Все'], ['sales', 'Продажи'], ['supply', 'Снабжение']].map(([k, t]) =>
    `<button class="btn ${role === k ? 'on' : ''}" onclick="ATT_ROLE='${k}';router()">${t}</button>`).join('')}</div>` : '';
  mount(`<h1>Требует внимания <span class="muted small">на ${fmtD(today())}</span></h1>${tabs}
    <div class="row" style="margin-bottom:14px"><span>${pill('Критично: ' + red, 'red')} ${pill('Внимание: ' + (items.length - red), 'orange')}</span></div>
    ${items.length ? Object.entries(blocks).map(([b, list]) => `<div class="att-block"><h3><span class="dot ${list[0].level}"></span>${esc(b)} <span class="muted small">${list.length}</span></h3>
      ${list.map((i) => `<a class="att-item ${i.level}" href="${esc(i.link)}">${esc(i.text)}</a>`).join('')}</div>`).join('')
      : '<div class="card empty">Всё в порядке — ничего не требует внимания 🎉</div>'}`);
});

/* ============ Сводка руководителя ============ */
let DASH_PERIOD = 'month';
function periodRange(p, from, to) {
  const t = today(); const y = +t.slice(0, 4), m = +t.slice(5, 7);
  const pad = (n) => String(n).padStart(2, '0');
  if (p === 'month') return [`${y}-${pad(m)}-01`, t];
  if (p === 'prev') { const py = m === 1 ? y - 1 : y, pm = m === 1 ? 12 : m - 1; const last = new Date(Date.UTC(py, pm, 0)).getUTCDate(); return [`${py}-${pad(pm)}-01`, `${py}-${pad(pm)}-${pad(last)}`]; }
  if (p === 'year') return [`${y}-01-01`, t];
  return [from || `${y}-${pad(m)}-01`, to || t];
}
function periodPicker(cb) {
  const [f, t] = periodRange(DASH_PERIOD, S.pf, S.pt);
  return `<div class="row" style="margin-bottom:16px">
    <div class="tabs" style="margin:0">${[['month', 'Текущий месяц'], ['prev', 'Прошлый месяц'], ['year', 'Год'], ['custom', 'Произвольный']].map(([k, l]) =>
    `<button class="btn ${DASH_PERIOD === k ? 'on' : ''}" onclick="DASH_PERIOD='${k}';router()">${l}</button>`).join('')}</div>
    ${DASH_PERIOD === 'custom' ? `<label>С<input type="date" value="${f}" onchange="S.pf=this.value;router()"></label><label>По<input type="date" value="${t}" onchange="S.pt=this.value;router()"></label>` : `<span class="muted">${fmtD(f)} — ${fmtD(t)}</span>`}
  </div>`;
}
R('/dashboard', async () => {
  const [f, t] = periodRange(DASH_PERIOD, S.pf, S.pt);
  const [d, all] = await Promise.all([GET(`/api/dashboard?from=${f}&to=${t}`), isDir() ? GET(`/api/dashboard/projects?from=${f}&to=${t}`) : null]);
  const ac = d.attention_counts || {};
  const many = all && all.length > 1;
  const PC = [['revenue', 'Выручка'], ['profit_calc', 'Прибыль (расчёт)'], ['expenses_total', 'Доп. расходы'], ['profit_after', 'Прибыль после расходов'],
    ['receivable', 'Долг заказчиков'], ['receivable_overdue', 'в т. ч. просрочено'], ['payable', 'Долг поставщикам'], ['payable_overdue', 'в т. ч. просрочено']];
  const sum = (k) => all.reduce((a, x) => a + (x[k] || 0), 0);
  const projTable = many ? `<h2>По проектам</h2><div class="card tbl-wrap"><table class="proj-grid"><thead><tr><th>Проект</th>${PC.map(([, t]) => `<th class="num">${t}</th>`).join('')}<th>Внимание</th><th></th></tr></thead><tbody>
    ${all.map((x) => `<tr class="${x.current ? 'cur' : ''}"><td><b>${esc(x.project)}</b>${x.current ? ' <span class="muted small">(открыт)</span>' : ''}</td>
      ${PC.map(([k]) => `<td class="num ${(k.endsWith('overdue') || k === 'profit_after') && x[k] < 0 || (k.endsWith('overdue') && x[k] > 0) ? 'neg' : ''}">${money0(x[k])}</td>`).join('')}
      <td>${pill(String((x.attention_counts || {}).red || 0), 'red')} ${pill(String((x.attention_counts || {}).orange || 0), 'orange')}</td>
      <td>${x.current ? '' : `<button class="btn small" onclick="projSwitch(${x.project_id})">Открыть</button>`}</td></tr>`).join('')}</tbody>
    <tfoot><tr><td>Итого по ${all.length} проектам</td>${PC.map(([k]) => `<td class="num">${money0(sum(k))}</td>`).join('')}<td></td><td></td></tr></tfoot></table></div>
    <h2>Проект «${esc(S.meta.project ? S.meta.project.name : '')}» подробно</h2>` : '';
  mount(`<h1>Сводка руководителя</h1>${periodPicker()}${projTable}
  <div class="kpis">
    <div class="kpi"><div class="t">Прибыль за период (по закупу из расчёта)</div><div class="v">${money0(d.profit_calc)}</div>
      <div class="s">Выручка ${money0(d.revenue)} · строк отгрузок ${d.profit_lines}</div>
      <div class="s">По себестоимости 1С: <b>${d.profit_1c === null ? 'нет данных' : money0(d.profit_1c)}</b>
      ${d.profit_1c !== null ? `<br><span class="muted small">по ${d.profit_1c_coverage} строкам с себестоимостью; разница с расчётом ${money0(d.profit_diff)}</span>` : ''}</div>
      ${d.estimated_lines ? `<div class="s muted small">${d.estimated_lines} строк без привязки к заявке — закуп взят из номенклатуры</div>` : ''}
      <div class="s"><a href="#/profit">Детализация →</a></div></div>
    <div class="kpi"><div class="t">Долг заказчиков</div><div class="v">${money0(d.receivable)}</div>
      <div class="s">из них просрочено: <b class="${d.receivable_overdue > 0 ? 'neg' : ''}">${money0(d.receivable_overdue)}</b></div>
      ${d.customer_advance > 0 ? `<div class="s muted">Авансы заказчиков: ${money0(d.customer_advance)}</div>` : ''}
      <div class="s"><a href="#/receivables">Дебиторка →</a></div></div>
    <div class="kpi"><div class="t">Обязательства перед поставщиками</div><div class="v">${money0(d.payable)}</div>
      <div class="s">из них просрочено: <b class="${d.payable_overdue > 0 ? 'neg' : ''}">${money0(d.payable_overdue)}</b></div>
      ${d.supplier_advance > 0 ? `<div class="s muted">Переплата поставщикам: ${money0(d.supplier_advance)}</div>` : ''}
      <div class="s"><a href="#/payables">График оплат →</a></div></div>
    <div class="kpi"><div class="t">Доп. расходы за период</div><div class="v">${money0(d.expenses_total)}</div>
      ${(d.expenses_by_type || []).map((x) => `<div class="s">${esc(x.label)}: <b>${money0(x.amount)}</b></div>`).join('') || '<div class="s muted">Расходов нет</div>'}
      <div class="s">Прибыль после расходов: <b class="${d.profit_after < 0 ? 'neg' : ''}">${money0(d.profit_after)}</b></div>
      <div class="s"><a href="#/expenses">Расходы →</a></div></div>
  </div>
  <div class="card"><a href="#/">Требует внимания</a>: ${pill('Критично: ' + (ac.red || 0), 'red')} ${pill('Внимание: ' + (ac.orange || 0), 'orange')}</div>`);
});

/* ============ Заявки ============ */
let ORD_FILTER = 'active';
R('/orders', async () => {
  const all = await GET('/api/orders');
  const f = {
    active: (o) => o.active, noreserve: (o) => o.active && o.total_reserved < o.total_remaining - 0.001,
    overdue: (o) => o.overdue_ship, debt: (o) => o.debt > 0.005, all: () => true,
  };
  const list = all.filter(f[ORD_FILTER]);
  const cols = [
    { k: 'number', t: '№', f: (o) => `<a href="#/orders/${o.id}">${esc(o.number)}</a>` },
    { k: 'date', t: 'Дата', f: (o) => fmtD(o.date) },
    { k: 'customer', t: 'Заказчик' },
    { k: 'contractor', t: 'Подрядчик', f: (o) => o.contractor_id !== o.customer_id ? esc(o.contractor) : '<span class="muted">= заказчик</span>' },
    { k: 'curator', t: 'Куратор', f: (o) => o.curator ? esc(o.curator) : '<span class="neg small">не указан</span>' },
    { k: 'warehouse', t: 'Склад' },
    { k: 'desired_date', t: 'Отгрузить до', f: (o) => o.overdue_ship ? `<span class="neg">${fmtD(o.desired_date)}</span>` : fmtD(o.desired_date) },
    { k: 'eff_status', t: 'Статус', v: (o) => o.status_label, f: (o) => pill(o.status_label, ORDER_PILL[o.eff_status]) },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (o) => money(o.amount) },
    { k: 'plan_profit', t: 'План. прибыль', num: true, sum: true, money: true, f: (o) => money(o.plan_profit) },
    { k: 'total_reserved', t: 'Резерв', num: true },
    { k: 'total_shipped', t: 'Отгружено', num: true },
    { k: 'total_remaining', t: 'Осталось', num: true },
    { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (o) => o.debt > 0 ? money(o.debt) : '—' },
    { k: 'spec', t: 'Спецификация', f: (o) => o.spec ? esc(o.spec) : '<span class="muted">нет</span>' },
    { k: 'warnings', t: '⚠', v: (o) => o.warnings.length, f: (o) => o.warnings.length ? `<span title="${esc(o.warnings.join('\n'))}">⚠️ ${o.warnings.length}</span>` : '' },
  ];
  const tabs = [['active', 'В работе'], ['noreserve', 'Без резерва'], ['overdue', 'Просрочена отгрузка'], ['debt', 'С долгом'], ['all', 'Все']];
  mount(`<div class="row"><h1>Заявки заказчиков</h1><span class="spacer"></span><a class="btn primary" href="#/orders/new">+ Новая заявка</a></div>
    <div class="tabs">${tabs.map(([k, t]) => `<button class="btn ${ORD_FILTER === k ? 'on' : ''}" onclick="ORD_FILTER='${k}';router()">${t}</button>`).join('')}</div>
    ${table('orders', cols, list, { href: (o) => `#/orders/${o.id}`, file: 'zayavki', rowCls: (o) => o.overdue_ship ? 'red' : '' })}`);
});

let ED = null; // редактируемый документ
function lineRowOrder(l, i) {
  const prods = S.meta.products;
  const p = prods.find((x) => x.id === +l.product_id);
  const pp = num(l.purchase_price), sp = num(l.sale_price), q = num(l.qty);
  const mk = pp ? ((sp / pp - 1) * 100) : 0;
  const ex = l.id !== undefined && l.shipped !== undefined;
  return `<tr data-i="${i}">
    <td style="min-width:200px"><select onchange="ordLineProduct(${i}, this.value)">${options(prods, l.product_id, { empty: '— выберите —', label: (x) => `${x.name} (${x.code})` })}</select></td>
    <td><input value="${esc(l.qty ?? '')}" inputmode="decimal" oninput="ordLine(${i},'qty',this.value)"></td>
    <td class="num">${p ? esc(p.unit) : ''}</td>
    <td class="num">${money(pp)}${p && Math.abs(p.purchase_price - pp) > 0.001 ? `<div class="small muted" title="Текущая цена закупа в номенклатуре">сейчас ${money(p.purchase_price)}</div>` : ''}</td>
    <td><input value="${pp ? Math.round(mk * 100) / 100 : ''}" inputmode="decimal" oninput="ordLine(${i},'markup',this.value)" title="Наценка %"></td>
    <td><input value="${esc(l.sale_price ?? '')}" inputmode="decimal" oninput="ordLine(${i},'sale_price',this.value)"></td>
    <td class="num" id="ls-${i}">${money(q * sp)}</td>
    <td class="num ${sp < pp ? 'neg' : ''}" id="lm-${i}">${money((sp - pp) * q)}${sp < pp ? '<div class="small">ниже закупа!</div>' : ''}</td>
    ${ex ? `<td class="num">${qty(l.reserved_eff)}</td><td class="num">${qty(l.shipped)}</td><td class="num"><b>${qty(l.remaining)}</b></td>
      <td class="num ${l.available < l.unreserved ? 'neg' : ''}">${qty(l.available)}</td>` : '<td colspan="4" class="muted small">будет после сохранения</td>'}
    <td><button class="btn small danger" onclick="ordLineDel(${i})" title="Удалить строку">✕</button></td></tr>`;
}
function ordRenderLines() {
  const tb = $('#ordLines'); if (!tb) return;
  tb.innerHTML = ED.lines.map(lineRowOrder).join('') || '<tr><td colspan="13" class="empty">Добавьте позиции</td></tr>';
  ordTotals();
}
function ordTotals() {
  let a = 0, c = 0;
  for (const l of ED.lines) { a += num(l.qty) * num(l.sale_price); c += num(l.qty) * num(l.purchase_price); }
  const el = $('#ordTotals');
  if (el) el.innerHTML = `Сумма: <b>${money(a)}</b> · Закуп: ${money(c)} · Плановая прибыль: <b class="${a - c < 0 ? 'neg' : ''}">${money(a - c)}</b>${c ? ` · Маржа ${NF.format((a / c - 1) * 100)} %` : ''}`;
}
function ordLineProduct(i, pid) {
  const p = S.meta.products.find((x) => x.id === +pid); const l = ED.lines[i];
  l.product_id = +pid || '';
  if (p) { l.purchase_price = p.purchase_price; l.sale_price = Math.round(p.purchase_price * (1 + p.markup / 100) * 100) / 100; }
  delete l.shipped; S.dirty = true; ordRenderLines();
}
function ordLine(i, field, v) {
  const l = ED.lines[i]; S.dirty = true;
  if (field === 'markup') { l.sale_price = Math.round(num(l.purchase_price) * (1 + num(v) / 100) * 100) / 100; const inp = $(`#ordLines tr[data-i="${i}"] td:nth-child(6) input`); if (inp) inp.value = l.sale_price; }
  else l[field] = v;
  const q = num(l.qty), sp = num(l.sale_price), pp = num(l.purchase_price);
  if (field === 'sale_price') { const mi = $(`#ordLines tr[data-i="${i}"] td:nth-child(5) input`); if (mi && pp) mi.value = Math.round((sp / pp - 1) * 10000) / 100; }
  $(`#ls-${i}`).innerHTML = money(q * sp);
  $(`#lm-${i}`).innerHTML = money((sp - pp) * q) + (sp < pp ? '<div class="small">ниже закупа!</div>' : '');
  $(`#lm-${i}`).className = 'num ' + (sp < pp ? 'neg' : '');
  ordTotals();
}
function ordLineAdd() { ED.lines.push({ product_id: '', qty: '', purchase_price: 0, sale_price: '' }); ordRenderLines(); }
function ordLineDel(i) { ED.lines.splice(i, 1); S.dirty = true; ordRenderLines(); }

R('/orders/(new|\\d+)', async (id) => {
  const isNew = id === 'new';
  const o = isNew ? { date: today(), lines: [], warehouse_id: S.meta.warehouses[0]?.id, manager_id: S.user.id, status: 'new', eff_status: 'new', warnings: [], shipments: [], history: [] } : await GET('/api/orders/' + id);
  ED = { kind: 'order', id: isNew ? null : o.id, lines: o.lines.map((l) => ({ ...l })) };
  const customers = S.meta.counterparties.filter(isCustomer);
  const specs = S.meta.specs.filter((s) => s.kind === 'customer' && (!o.customer_id || s.counterparty_id === o.customer_id));
  const st = S.meta.order_statuses;
  const shipCols = [
    { k: 'doc_no', t: 'Документ', f: (s) => `<a href="#/shipments/${s.id}">${esc(s.doc_no)}</a>` },
    { k: 'doc_date', t: 'Дата', f: (s) => fmtD(s.doc_date) },
    { k: 'source', t: 'Источник', v: (s) => s.source_label, f: (s) => pill(s.source_label, s.source === 'manual' ? 'blue' : '') },
    { k: 'docs_label', t: 'Документы', f: (s) => s.docs_complete ? pill('все', 'green') : `<span class="small">нет: ${esc(s.docs_label)}</span>` },
    { k: 'lines', t: 'Позиции', v: (s) => s.lines.length, f: (s) => s.lines.map((l) => `${esc(l.product)} — ${qty(l.qty)} ${esc(l.unit || '')}`).join('<br>') },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (s) => money(s.amount) },
    { k: 'due_date', t: 'Срок оплаты', f: (s) => s.overdue ? `<span class="neg">${fmtD(s.due_date)}</span>` : fmtD(s.due_date) },
    { k: 'paid', t: 'Оплачено', num: true, sum: true, money: true, f: (s) => money(s.paid) },
    { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (s) => money(s.debt) },
  ];
  mount(`<div class="editor">
    <div class="row"><h1>${isNew ? 'Новая заявка' : 'Заявка ' + esc(o.number)}</h1>
      ${isNew ? '' : pill(o.status_label, ORDER_PILL[o.eff_status])}<span class="spacer"></span><a href="#/orders" class="btn">← К списку</a></div>
    ${o.warnings.map((w) => `<div class="warn red">⚠️ ${esc(w)}</div>`).join('')}
    <form id="ordForm" class="card" onsubmit="event.preventDefault();ordSave()">
      <div class="form-grid">
        <label>Номер<input name="number" value="${esc(o.number || '')}" placeholder="автоматически"></label>
        <label>Дата<input name="date" type="date" value="${esc(o.date)}" required></label>
        <label>Заказчик (платит)<select name="customer_id" required onchange="ordCustomerChanged(this.value)">${options(customers, o.customer_id, { empty: '— выберите —' })}</select></label>
        <label title="Получает товар по доверенности; по умолчанию — заказчик">Подрядчик (получатель)<select name="contractor_id" id="ordContractor">${options([...S.meta.counterparties].sort((a, b) => (b.is_contractor || 0) - (a.is_contractor || 0) || a.name.localeCompare(b.name, 'ru')), o.contractor_id || o.customer_id, { empty: '— как заказчик —', label: (c) => c.name + (c.is_contractor ? ' · подрядчик' : '') })}</select></label>
        <label>Куратор (фамилия) *<input name="curator" value="${esc(o.curator || '')}" required placeholder="обязательно"></label>
        <label>Склад<select name="warehouse_id" required>${options(S.meta.warehouses, o.warehouse_id)}</select></label>
        <label>Желаемая дата отгрузки<input name="desired_date" type="date" value="${esc(o.desired_date || '')}"></label>
        <label>Спецификация<select name="spec_id" id="ordSpec">${options(specs, o.spec_id, { empty: '— нет —', label: (s) => `${s.number} (${S.meta.spec_statuses[s.status]})` })}</select></label>
        <label>Менеджер<select name="manager_id">${options(S.meta.users, o.manager_id, { empty: '—' })}</select></label>
        <label class="wide">Комментарий<input name="comment" value="${esc(o.comment || '')}"></label>
      </div>
      <h3>Расчёт цены</h3>
      <div class="tbl-wrap"><table><thead><tr><th>Позиция</th><th>Кол-во</th><th></th><th class="num">Закуп</th><th>Наценка %</th><th>Цена продажи</th><th class="num">Сумма</th><th class="num">Маржа</th>
        <th class="num">В резерве</th><th class="num">Отгружено</th><th class="num">Осталось</th><th class="num" title="Доступно на складе для резерва">Доступно</th><th></th></tr></thead>
        <tbody id="ordLines"></tbody></table></div>
      <div class="row" style="margin-top:10px"><button type="button" class="btn" onclick="ordLineAdd()">+ Строка</button><span class="spacer"></span><span id="ordTotals"></span></div>
      <div class="row" style="margin-top:14px"><button class="btn primary" type="submit">Сохранить</button>
        <span class="muted small">Закуп фиксируется при добавлении позиции. Цену продажи можно скорректировать — маржа пересчитается.</span></div>
    </form>
    ${isNew ? '' : `<div class="card"><div class="row">
      <label>Статус<select id="ordStatus">${S.meta.order_manual.map((k) => `<option value="${k}" ${o.status === k ? 'selected' : ''}>${st[k]}</option>`).join('')}</select></label>
      <button class="btn" onclick="ordSetStatus()">Установить статус</button>
      <span class="spacer"></span>
      ${o.active && o.total_remaining > 0 ? `<button class="btn primary" onclick="S.prefill={kind:'ship',order_id:${o.id}};location.hash='#/shipments/new'">Оформить отгрузку</button>` : ''}
      <button class="btn primary" onclick="ordReserve('all')">Зарезервировать</button>
      <button class="btn" onclick="ordReserve('clear')">Снять резерв</button>
      <button class="btn" onclick="ordReprice()">Пересчитать по текущему закупу</button>
      <button class="btn danger" onclick="ordDelete()">Удалить</button></div>
      <div class="muted small" style="margin-top:8px">«Частично отгружена», «Отгружена» и «Закрыта» выставляются автоматически по отгрузкам и оплатам. Резерв действует только на неотгруженную часть; приход на склад заявки резервирует товар автоматически.</div>
      <div id="ordReserveMsg"></div></div>
    <h2>Отгрузки</h2>${table('oship', shipCols, o.shipments, { empty: 'Отгрузок ещё не было', noSearch: true, file: 'otgruzki_' + o.number })}
    <div class="card small">Отгружено на ${money(o.shipped_amount)} · оплачено ${money(o.paid)} · долг <b>${money(o.debt)}</b> (числится на заказчике)</div>
    <div class="row"><h2>Дополнительные расходы</h2><span class="spacer"></span><button class="btn small" onclick="expForm(null, {order_id:${o.id}, warehouse_id:${o.warehouse_id}})">+ Расход</button></div>
    ${table('oexp', expCols(), o.expenses, { empty: 'Расходов по заявке нет', noSearch: true, noTools: true })}
    <div class="card small">Плановая прибыль ${money(o.plan_profit)} − расходы ${money(o.expenses_total)} = <b class="${o.plan_profit_after < 0 ? 'neg' : ''}">${money(o.plan_profit_after)}</b> (плановая прибыль после расходов)</div>
    ${historyBlock(o.history)}`}
  </div>`, () => { ordRenderLines(); if (isNew) ordLineAdd(); });
});
function historyBlock(h) {
  if (!h || !h.length) return '';
  return `<h2>История изменений</h2><div class="card"><table><thead><tr><th>Когда</th><th>Кто</th><th>Что</th><th>Было</th><th>Стало</th></tr></thead><tbody>
    ${h.map((x) => `<tr><td class="nowrap">${fmtD(x.at)}</td><td>${esc(x.user || '')}</td><td>${esc(FIELD_LABEL[x.field] || x.field)}</td><td>${esc(x.old)}</td><td>${esc(x.new)}</td></tr>`).join('')}</tbody></table></div>`;
}
const FIELD_LABEL = { status: 'Статус', purchase_price: 'Цена закупа', markup: 'Наценка %', spec_id: 'Спецификация', reserve: 'Резерв', reprice: 'Пересчёт', expected_date: 'Ожидаемая дата прихода', order_id: 'Привязка к заявке', po_id: 'Привязка к заказу', deferral_days: 'Отсрочка, дн.', target: 'Основание оплаты',
  curator: 'Куратор', contractor: 'Подрядчик', auto_reserve: 'Авторезерв', shipment: 'Отгрузка', receipt: 'Приход', created: 'Создан', deleted: 'Удалён', lines: 'Позиции',
  doc_no: 'Номер', doc_date: 'Дата', warehouse_id: 'Склад', counterparty_id: 'Контрагент', proxy_no: 'Доверенность №', proxy_date: 'Дата доверенности',
  ttn_no: 'ТТН №', ttn_date: 'Дата ТТН', invoice_no: 'Накладная №', invoice_date: 'Дата накладной', esf_no: 'ЭСФ №', esf_date: 'Дата ЭСФ',
  signed_date: 'Дата подписания', original_date: 'Оригинал получен', delivery_cost: 'Стоимость доставки', comment: 'Комментарий',
  date: 'Дата', type: 'Тип', amount: 'Сумма', from_wh: 'Откуда', to_wh: 'Куда' };
function ordCustomerChanged(cid) {
  const c = $('#ordContractor'); if (c && (!c.value || c.dataset.prev === c.value)) { c.value = cid; }
  if (c) c.dataset.prev = cid;
  const specs = S.meta.specs.filter((s) => s.kind === 'customer' && s.counterparty_id === +cid);
  $('#ordSpec').innerHTML = options(specs, null, { empty: '— нет —', label: (s) => `${s.number} (${S.meta.spec_statuses[s.status]})` });
}
async function ordSave() {
  const b = formData($('#ordForm'));
  b.lines = ED.lines.map((l) => ({ id: l.id, product_id: l.product_id, qty: l.qty, sale_price: l.sale_price }));
  const r = await run(() => ED.id ? PUT('/api/orders/' + ED.id, b) : POST('/api/orders', b), 'Заявка сохранена');
  S.dirty = false;
  if (!ED.id) location.hash = '#/orders/' + r.id; else router();
}
async function ordSetStatus() { await run(() => POST(`/api/orders/${ED.id}/status`, { status: $('#ordStatus').value }), 'Статус изменён'); router(); }
async function ordReserve(mode) {
  if (S.dirty && !confirm('Есть несохранённые изменения строк. Продолжить без сохранения?')) return;
  const r = await run(() => POST(`/api/orders/${ED.id}/reserve`, { mode }), mode === 'clear' ? 'Резерв снят' : 'Резерв выполнен');
  S.dirty = false; await router();
  if (r.warnings.length) $('#ordReserveMsg').innerHTML = r.warnings.map((w) => `<div class="warn">⚠️ ${esc(w)}</div>`).join('');
}
async function ordReprice() {
  if (!confirm('Обновить закуп в строках по текущим ценам номенклатуры и пересчитать цену продажи по наценке?')) return;
  await run(() => POST(`/api/orders/${ED.id}/reprice`, {}), 'Пересчитано'); router();
}
async function ordDelete() { if (!confirm('Удалить заявку? Если по ней есть отгрузки — используйте статус «Отменена».')) return; await run(() => DEL('/api/orders/' + ED.id), 'Удалено'); location.hash = '#/orders'; }

/* ============ Заказы поставщикам ============ */
let PO_FILTER = 'active';
R('/pos', async () => {
  const all = await GET('/api/pos');
  const f = { active: (p) => p.active, late: (p) => p.late, all: () => true };
  const cols = [
    { k: 'number', t: '№', f: (p) => `<a href="#/pos/${p.id}">${esc(p.number)}</a>` },
    { k: 'date', t: 'Дата', f: (p) => fmtD(p.date) },
    { k: 'supplier', t: 'Поставщик' }, { k: 'warehouse', t: 'Склад' },
    { k: 'expected_date', t: 'Ожидается', f: (p) => p.late ? `<span class="neg">${fmtD(p.expected_date)}</span>` : fmtD(p.expected_date) },
    { k: 'eff_status', t: 'Статус', v: (p) => p.status_label, f: (p) => pill(p.status_label, PO_PILL[p.eff_status]) },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (p) => money(p.amount) },
    { k: 'total_qty', t: 'Заказано', num: true }, { k: 'total_received', t: 'Получено', num: true },
    { k: 'total_remaining', t: 'Ожидается, кол-во', num: true },
    { k: 'prepay_date', t: 'Предоплата', f: (p) => p.prepay_date ? `${fmtD(p.prepay_date)} · ${money(p.prepay_amount)}` : '—' },
    { k: 'spec', t: 'Спецификация', f: (p) => p.spec ? esc(p.spec) : '<span class="muted">нет</span>' },
  ];
  mount(`<div class="row"><h1>Заказы поставщикам</h1><span class="spacer"></span><a class="btn primary" href="#/pos/new">+ Новый заказ</a></div>
    <div class="tabs">${[['active', 'Активные'], ['late', 'Опаздывают'], ['all', 'Все']].map(([k, t]) => `<button class="btn ${PO_FILTER === k ? 'on' : ''}" onclick="PO_FILTER='${k}';router()">${t}</button>`).join('')}</div>
    ${table('pos', cols, all.filter(f[PO_FILTER]), { href: (p) => `#/pos/${p.id}`, file: 'zakazy_postavschikam', rowCls: (p) => p.late ? 'red' : '' })}`);
});
function poRenderLines() {
  const prods = S.meta.products;
  $('#poLines').innerHTML = ED.lines.map((l, i) => {
    const p = prods.find((x) => x.id === +l.product_id);
    const ex = l.received !== undefined;
    return `<tr><td style="min-width:200px"><select onchange="poLine(${i},'product_id',this.value,true)">${options(prods, l.product_id, { empty: '— выберите —', label: (x) => `${x.name} (${x.code})` })}</select></td>
      <td><input value="${esc(l.qty ?? '')}" inputmode="decimal" oninput="poLine(${i},'qty',this.value)"></td><td>${p ? esc(p.unit) : ''}</td>
      <td><input value="${esc(l.price ?? '')}" inputmode="decimal" oninput="poLine(${i},'price',this.value)"></td>
      <td class="num" id="pls-${i}">${money(num(l.qty) * num(l.price))}</td>
      ${ex ? `<td class="num">${qty(l.received)}</td><td class="num"><b>${qty(l.remaining)}</b></td>` : '<td colspan="2" class="muted small">—</td>'}
      <td><button class="btn small danger" onclick="ED.lines.splice(${i},1);poRenderLines()">✕</button></td></tr>`;
  }).join('') || '<tr><td colspan="8" class="empty">Добавьте позиции</td></tr>';
  poTotal();
}
function poTotal() { const s = ED.lines.reduce((a, l) => a + num(l.qty) * num(l.price), 0); $('#poTotal').innerHTML = `Сумма заказа: <b>${money(s)}</b>`; }
function poLine(i, f, v, rerender) {
  const l = ED.lines[i]; l[f] = v; S.dirty = true;
  if (f === 'product_id') { const p = S.meta.products.find((x) => x.id === +v); if (p) l.price = p.purchase_price; delete l.received; }
  if (rerender) return poRenderLines();
  $(`#pls-${i}`).innerHTML = money(num(l.qty) * num(l.price)); poTotal();
}
R('/pos/(new|\\d+)', async (id) => {
  const isNew = id === 'new';
  let p;
  if (isNew) {
    p = { date: today(), lines: [], warehouse_id: S.meta.warehouses[0]?.id, status: 'draft', receipts: [], ledger: [], history: [] };
    if (S.prefill && S.prefill.kind === 'po') { Object.assign(p, S.prefill.data); S.prefill = null; }
  } else p = await GET('/api/pos/' + id);
  ED = { kind: 'po', id: isNew ? null : p.id, lines: p.lines.map((l) => ({ ...l })) };
  const suppliers = S.meta.counterparties.filter(isSupplier);
  const specs = S.meta.specs.filter((s) => s.kind === 'supplier' && (!p.supplier_id || s.counterparty_id === p.supplier_id));
  const rcCols = [
    { k: 'doc_no', t: 'Документ', f: (r) => `<a href="#/receipts/${r.id}">${esc(r.doc_no)}</a>` },
    { k: 'doc_date', t: 'Дата', f: (r) => fmtD(r.doc_date) },
    { k: 'warehouse', t: 'Склад' },
    { k: 'source', t: 'Источник', v: (r) => r.source_label, f: (r) => pill(r.source_label, r.source === 'manual' ? 'blue' : '') },
    { k: 'lines', t: 'Позиции', v: (r) => r.lines.length, f: (r) => r.lines.map((l) => `${esc(l.product)} — ${qty(l.qty)} × ${money(l.price)}`).join('<br>') },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (r) => money(r.amount) },
    { k: 'due_date', t: 'Срок оплаты', f: (r) => fmtD(r.due_date) },
    { k: 'debt', t: 'К оплате', num: true, sum: true, money: true, f: (r) => money(r.debt) },
  ];
  mount(`<div class="editor"><div class="row"><h1>${isNew ? 'Новый заказ поставщику' : 'Заказ ' + esc(p.number)}</h1>
    ${isNew ? '' : pill(p.status_label, PO_PILL[p.eff_status])}<span class="spacer"></span><a href="#/pos" class="btn">← К списку</a></div>
    ${p.late ? '<div class="warn red">⚠️ Приход опаздывает: ожидаемая дата прошла, получено не всё</div>' : ''}
    ${!isNew && p.total_received > 0 && !p.spec_ok ? '<div class="warn red">⚠️ Есть приход, а спецификация с поставщиком не подписана</div>' : ''}
    <form id="poForm" class="card" onsubmit="event.preventDefault();poSave()"><div class="form-grid">
      <label>Номер<input name="number" value="${esc(p.number || '')}" placeholder="автоматически"></label>
      <label>Дата<input name="date" type="date" value="${esc(p.date)}" required></label>
      <label>Поставщик<select name="supplier_id" required onchange="poSupplierChanged(this.value)">${options(suppliers, p.supplier_id, { empty: '— выберите —' })}</select></label>
      <label>Склад<select name="warehouse_id">${options(S.meta.warehouses, p.warehouse_id)}</select></label>
      <label>Ожидаемая дата прихода<input name="expected_date" type="date" value="${esc(p.expected_date || '')}"></label>
      <label>Спецификация<select name="spec_id" id="poSpec">${options(specs, p.spec_id, { empty: '— нет —', label: (s) => `${s.number} (${S.meta.spec_statuses[s.status]})` })}</select></label>
      <label>Дата предоплаты<input name="prepay_date" type="date" value="${esc(p.prepay_date || '')}" title="Если оплата раньше прихода"></label>
      <label>Сумма предоплаты, ₸<input name="prepay_amount" inputmode="decimal" value="${esc(p.prepay_amount || '')}"></label>
      <label class="wide">Комментарий<input name="comment" value="${esc(p.comment || '')}"></label></div>
      <h3>Позиции</h3><div class="tbl-wrap"><table><thead><tr><th>Позиция</th><th>Кол-во</th><th></th><th>Цена закупа</th><th class="num">Сумма</th><th class="num">Получено</th><th class="num">Ожидается</th><th></th></tr></thead><tbody id="poLines"></tbody></table></div>
      <div class="row" style="margin-top:10px"><button type="button" class="btn" onclick="ED.lines.push({product_id:'',qty:'',price:''});poRenderLines()">+ Строка</button><span class="spacer"></span><span id="poTotal"></span></div>
      <div class="row" style="margin-top:14px"><button class="btn primary">Сохранить</button><span class="muted small">Срок оплаты поставщику = дата прихода + отсрочка поставщика. Предоплата — отдельной датой.</span></div>
    </form>
    ${isNew ? '' : `<div class="card"><div class="row"><label>Статус<select id="poStatus">${S.meta.po_manual.map((k) => `<option value="${k}" ${p.status === k ? 'selected' : ''}>${S.meta.po_statuses[k]}</option>`).join('')}</select></label>
      <button class="btn" onclick="poSetStatus()">Установить статус</button><span class="spacer"></span>
      ${p.active && p.total_remaining > 0 ? `<button class="btn primary" onclick="S.prefill={kind:'rc',po_id:${p.id}};location.hash='#/receipts/new'">Принять приход</button>` : ''}
      <button class="btn danger" onclick="poDelete()">Удалить</button></div>
      <div class="muted small" style="margin-top:8px">«Частично получен» и «Получен» выставляются автоматически по приходам. Приход можно принять на любой склад — «Ожидается» уменьшится по заказу, товар появится на фактическом складе. Черновики не учитываются в «Ожидается».</div></div>
    <h2>Приходы</h2>${table('porc', rcCols, p.receipts, { empty: 'Приходов ещё не было', noSearch: true })}
    ${p.ledger.length ? `<h2>Оплаты по заказу</h2>${table('poled', [
      { k: 'doc', t: 'Обязательство' }, { k: 'due', t: 'Срок', f: (x) => x.overdue ? `<span class="neg">${fmtD(x.due)}</span>` : fmtD(x.due) },
      { k: 'amount', t: 'Сумма', num: true, money: true, f: (x) => money(x.amount) }, { k: 'paid', t: 'Оплачено', num: true, money: true, f: (x) => money(x.paid) },
      { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (x) => money(x.debt) }], p.ledger, { noSearch: true })}` : ''}
    ${historyBlock(p.history)}`}</div>`, () => { poRenderLines(); if (isNew && !ED.lines.length) { ED.lines.push({ product_id: '', qty: '', price: '' }); poRenderLines(); } });
});
function poSupplierChanged(cid) {
  $('#poSpec').innerHTML = options(S.meta.specs.filter((s) => s.kind === 'supplier' && s.counterparty_id === +cid), null, { empty: '— нет —', label: (s) => `${s.number} (${S.meta.spec_statuses[s.status]})` });
}
async function poSave() {
  const b = formData($('#poForm')); b.lines = ED.lines.map((l) => ({ product_id: l.product_id, qty: l.qty, price: l.price }));
  const r = await run(() => ED.id ? PUT('/api/pos/' + ED.id, b) : POST('/api/pos', b), 'Заказ сохранён'); S.dirty = false;
  if (!ED.id) location.hash = '#/pos/' + r.id; else router();
}
async function poSetStatus() { await run(() => POST(`/api/pos/${ED.id}/status`, { status: $('#poStatus').value }), 'Статус изменён'); router(); }
async function poDelete() { if (!confirm('Удалить заказ?')) return; await run(() => DEL('/api/pos/' + ED.id), 'Удалено'); location.hash = '#/pos'; }

/* ============ Спецификации ============ */
let SPEC_FILTER = 'unsigned';
R('/specs', async () => {
  const all = await GET('/api/specs');
  const f = { unsigned: (s) => !['signed', 'not_required', 'annulled'].includes(s.status), nooriginal: (s) => s.original_missing, customer: (s) => s.kind === 'customer', supplier: (s) => s.kind === 'supplier', all: () => true };
  const cols = [
    { k: 'number', t: '№', f: (s) => `<a href="#/specs/${s.id}">${esc(s.number)}</a>` },
    { k: 'kind', t: 'Тип', f: (s) => s.kind === 'customer' ? 'С заказчиком' : 'С поставщиком' },
    { k: 'counterparty', t: 'Контрагент' }, { k: 'date', t: 'Дата', f: (s) => fmtD(s.date) },
    { k: 'sign_deadline', t: 'Срок подписания', f: (s) => s.sign_overdue ? `<span class="neg">${fmtD(s.sign_deadline)}</span>` : fmtD(s.sign_deadline) },
    { k: 'valid_until', t: 'Действует до', f: (s) => s.expired ? `<span class="neg">${fmtD(s.valid_until)}</span>` : fmtD(s.valid_until) },
    { k: 'status', t: 'Статус', v: (s) => S.meta.spec_statuses[s.status], f: (s) => pill(S.meta.spec_statuses[s.status], SPEC_PILL[s.status]) },
    { k: 'signed_date', t: 'Подписана', f: (s) => fmtD(s.signed_date) },
    { k: 'original_date', t: 'Оригинал', v: (s) => s.original_date || (s.original_missing ? '0' : ''), f: (s) => s.original_date ? fmtD(s.original_date) : (s.original_missing ? `<span class="${s.original_overdue ? 'neg' : 'muted'}">не получен${s.original_wait_days !== null ? ', ' + s.original_wait_days + ' дн.' : ''}</span>` : '—') },
    { k: 'docs_active', t: 'Активных документов', num: true }, { k: 'docs_total', t: 'Всего документов', num: true },
    { k: 'comment', t: 'Комментарий' },
  ];
  mount(`<div class="row"><h1>Спецификации</h1><span class="spacer"></span><a class="btn primary" href="#/specs/new">+ Новая спецификация</a></div>
    <div class="tabs">${[['unsigned', 'Не подписанные'], ['nooriginal', 'Без оригинала'], ['customer', 'С заказчиками'], ['supplier', 'С поставщиками'], ['all', 'Все']].map(([k, t]) => `<button class="btn ${SPEC_FILTER === k ? 'on' : ''}" onclick="SPEC_FILTER='${k}';router()">${t}</button>`).join('')}</div>
    ${table('specs', cols, all.filter(f[SPEC_FILTER]), { href: (s) => `#/specs/${s.id}`, file: 'specifikacii', rowCls: (s) => s.sign_overdue ? 'red' : (s.original_overdue ? 'orange' : '') })}`);
});
R('/specs/(new|\\d+)', async (id) => {
  const isNew = id === 'new';
  const s = isNew ? { kind: S.user.role === 'supply' ? 'supplier' : 'customer', status: 'draft', date: today(), sign_deadline: addDays(today(), 7), docs: [], history: [] } : await GET('/api/specs/' + id);
  mount(`<div class="editor"><div class="row"><h1>${isNew ? 'Новая спецификация' : 'Спецификация ' + esc(s.number)}</h1><span class="spacer"></span><a href="#/specs" class="btn">← К списку</a></div>
    <form id="specForm" class="card" onsubmit="event.preventDefault();specSave(${isNew ? 'null' : s.id})"><div class="form-grid">
      <label>Тип<select name="kind" onchange="specKind(this.value)"><option value="customer" ${s.kind === 'customer' ? 'selected' : ''}>С заказчиком</option><option value="supplier" ${s.kind === 'supplier' ? 'selected' : ''}>С поставщиком</option></select></label>
      <label>Контрагент<select name="counterparty_id" id="specCp" required>${options(S.meta.counterparties.filter(s.kind === 'customer' ? isCustomer : isSupplier), s.counterparty_id, { empty: '— выберите —' })}</select></label>
      <label>Номер<input name="number" value="${esc(s.number || '')}" required></label>
      <label>Дата<input type="date" name="date" value="${esc(s.date || '')}"></label>
      <label>Срок подписания<input type="date" name="sign_deadline" value="${esc(s.sign_deadline || '')}"></label>
      <label>Срок действия до<input type="date" name="valid_until" value="${esc(s.valid_until || '')}"></label>
      <label>Статус<select name="status">${Object.entries(S.meta.spec_statuses).map(([k, v]) => `<option value="${k}" ${s.status === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label title="Ставится автоматически при статусе «Подписана», если не указана">Дата подписания<input type="date" name="signed_date" value="${esc(s.signed_date || '')}"></label>
      <label title="Когда вернулся наш экземпляр с оригинальными подписями">Оригинал получен<input type="date" name="original_date" value="${esc(s.original_date || '')}"></label>
      <label class="wide">Комментарий<input name="comment" value="${esc(s.comment || '')}"></label></div>
      <div class="row" style="margin-top:14px"><button class="btn primary">Сохранить</button><span class="muted small">Рамочная: к одной спецификации можно привязать несколько заявок или заказов (в самой заявке/заказе).</span></div></form>
    ${isNew ? '' : `<h2>Привязанные документы</h2>${table('specdocs', [
      { k: 'number', t: '№', f: (d) => `<a href="${d.link}">${esc(d.number)}</a>` }, { k: 'date', t: 'Дата', f: (d) => fmtD(d.date) },
      { k: 'status', t: 'Статус' }, { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (d) => money(d.amount) }], s.docs, { noSearch: true, empty: 'Нет привязанных документов' })}
      ${historyBlock(s.history)}`}</div>`);
});
function specKind(k) { $('#specCp').innerHTML = options(S.meta.counterparties.filter(k === 'customer' ? isCustomer : isSupplier), null, { empty: '— выберите —' }); }
async function specSave(id) {
  const b = formData($('#specForm'));
  const r = await run(() => id ? PUT('/api/specs/' + id, b) : POST('/api/specs', b), 'Спецификация сохранена'); S.dirty = false;
  if (!id) location.hash = '#/specs/' + r.id; else router();
}

/* ============ Остатки и дефицит ============ */
let STOCK_TAB = 'deficit', STOCK_WH = '';
R('/stock', async () => {
  const [pf, pt] = periodRange(DASH_PERIOD, S.pf, S.pt);
  const d = await GET(`/api/stock?from=${pf}&to=${pt}`);
  const pick = (r) => STOCK_WH ? r.warehouses.find((w) => w.warehouse_id === +STOCK_WH) : r.total;
  let rowsData = d.rows.map((r) => ({ ...r, c: pick(r) }));
  if (STOCK_TAB === 'deficit') rowsData = rowsData.filter((r) => STOCK_WH ? r.c.deficit : (r.deficit_any || r.total.reorder > 0));
  const N = (k, t, extra = {}) => ({ k, t, num: true, v: (r) => r.c[k], f: (r) => `<span class="${r.c[k] < -0.0001 ? 'neg' : ''}">${qty(r.c[k])}</span>`, ...extra });
  const cols = [
    { k: 'name', t: 'Позиция', f: (r) => `${esc(r.name)} <span class="muted small">${esc(r.code)}</span>` },
    N('on_hand', 'В наличии'), N('reserved', 'В резерве'), N('available', 'Свободно'), N('demand', 'Потребность без резерва'),
    N('shipped', 'Отгружено'), N('received', 'Пришло'), N('expected_ok', 'Ожидается'), N('delayed', 'Задерживается'), N('in_transit', 'В пути'),
    N('shortage', 'Не хватает'), N('shortage_after', 'Не хватает с учётом приходов'), N('forecast', 'Прогноз'),
  ];
  if (!STOCK_WH) {
    cols.push({ k: 'min_stock', t: 'Мин. остаток', num: true });
    cols.push({ k: 'reorder', t: 'К дозаказу', num: true, v: (r) => r.total.reorder, f: (r) => r.total.reorder > 0 ? `<b class="neg">${qty(r.total.reorder)}</b>` : '—' });
    cols.push({ k: 'wh', t: 'Дефицит по складам', v: (r) => r.warehouses.filter((w) => w.deficit).length, f: (r) => r.warehouses.filter((w) => w.deficit).map((w) => `${esc(w.warehouse)}: <b class="neg">${qty(-w.forecast)}</b>`).join('<br>') || '—' });
  }
  cols.push({ k: 'unit', t: 'Ед.' });
  mount(`<h1>Остатки и дефицит</h1>${periodPicker()}
    <div class="row" style="margin-bottom:12px"><div class="tabs" style="margin:0">${[['deficit', 'Дефицит и к дозаказу'], ['all', 'Все позиции']].map(([k, t]) => `<button class="btn ${STOCK_TAB === k ? 'on' : ''}" onclick="STOCK_TAB='${k}';router()">${t}</button>`).join('')}</div>
    <label>Склад<select onchange="STOCK_WH=this.value;router()">${options(d.warehouses, STOCK_WH, { empty: 'Все склады' })}</select></label>
    <span class="spacer"></span>${STOCK_TAB === 'deficit' && !STOCK_WH ? '<button class="btn primary" onclick="stockMakePO()">Создать заказ поставщику на «К дозаказу»</button>' : ''}</div>
    ${table('stock', cols, rowsData, { file: 'ostatki', href: (r) => `#/stock/${r.product_id}`, rowCls: (r) => (r.c.deficit ? 'red' : (!STOCK_WH && r.total.reorder > 0 ? 'orange' : '')), empty: STOCK_TAB === 'deficit' ? 'Дефицита нет' : 'Нет позиций' })}
    <div class="card small muted">В наличии = остаток последней загрузки 1С + приходы − отгрузки ± перемещения после неё · Свободно = В наличии − В резерве ·
      Отгружено и Пришло — за выбранный период · Ожидается — заказано − получено по заказам поставщикам, срок не прошёл; Задерживается — срок прошёл ·
      В пути — перемещения на этот склад · Не хватает = max(0, В резерве + Потребность − В наличии) ·
      Не хватает с учётом приходов = max(0, −(Свободно − Потребность + Ожидается + Задерживается + В пути)) · Прогноз = Свободно − Потребность + Ожидается + Задерживается + В пути ·
      К дозаказу = max(0, Мин. остаток − Прогноз). Нажмите на позицию, чтобы открыть карточку товара.</div>`);
  S.stockRows = d.rows;
});
function stockMakePO() {
  const lines = S.stockRows.filter((r) => r.total.reorder > 0).map((r) => {
    const p = S.meta.products.find((x) => x.id === r.product_id);
    return { product_id: r.product_id, qty: Math.ceil(r.total.reorder * 1000) / 1000, price: p ? p.purchase_price : 0 };
  });
  if (!lines.length) return toast('Нечего дозаказывать', true);
  S.prefill = { kind: 'po', data: { lines } }; location.hash = '#/pos/new';
}

/* ============ Отгрузки и приходы ============ */
R('/shipments', async () => {
  const all = await GET('/api/shipments');
  mount(`<div class="row"><h1>Отгрузки</h1><span class="spacer"></span><a class="btn primary" href="#/shipments/new">+ Новая отгрузка</a></div>${table('ships', [
    { k: 'doc_no', t: 'Документ', f: (s) => `<a href="#/shipments/${s.id}">${esc(s.doc_no)}</a>` }, { k: 'doc_date', t: 'Дата', f: (s) => fmtD(s.doc_date) },
    { k: 'source', t: 'Источник', v: (s) => s.source_label, f: (s) => pill(s.source_label, s.source === 'manual' ? 'blue' : '') },
    { k: 'counterparty', t: 'Заказчик' }, { k: 'contractor', t: 'Подрядчик', f: (s) => s.contractor_id !== s.counterparty_id ? esc(s.contractor) : '<span class="muted">= заказчик</span>' },
    { k: 'warehouse', t: 'Склад' },
    { k: 'docs_label', t: 'Документы', f: (s) => s.docs_complete ? pill('все', 'green') : `<span class="small ${s.docs_controlled ? 'neg' : 'muted'}">нет: ${esc(s.docs_label)}</span>` },
    { k: 'order_number', t: 'Заявка', f: (s) => s.order_id ? `<a href="#/orders/${s.order_id}">${esc(s.order_number)}</a>` : pill('Требует привязки', 'orange') },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (s) => money(s.amount) },
    { k: 'due_date', t: 'Срок оплаты', f: (s) => s.overdue ? `<span class="neg">${fmtD(s.due_date)}</span>` : fmtD(s.due_date) },
    { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (s) => s.debt > 0 ? money(s.debt) : '—' },
  ], all, { href: (s) => `#/shipments/${s.id}`, file: 'otgruzki', rowCls: (s) => (!s.order_id ? 'orange' : '') })}`);
});
R('/shipments/(\\d+)', async (id) => {
  const s = await GET('/api/shipments/' + id);
  const manual = s.source === 'manual';
  const docRow = (k, label) => `<label>${label} №<input name="${k}_no" value="${esc(s[k + '_no'] || '')}"></label><label>Дата<input type="date" name="${k}_date" value="${esc(s[k + '_date'] || '')}"></label>`;
  const esfLeft = Math.round((new Date(s.esf_due) - new Date(today())) / 864e5);
  mount(`<div class="row"><h1>Отгрузка ${esc(s.doc_no)} от ${fmtD(s.doc_date)}</h1>${pill(s.source_label, manual ? 'blue' : '')}<span class="spacer"></span>
      ${manual ? `<a class="btn" href="#/shipments/${s.id}/edit">Изменить</a> <button class="btn danger" onclick="shipDel(${s.id})" ${s.has_payments ? 'disabled title="К отгрузке привязана оплата"' : ''}>Удалить</button>` : ''}
      <a class="btn" href="#/shipments">← К списку</a></div>
    <div class="card"><div class="form-grid"><div><span class="muted small">Заказчик (долг)</span><br>${esc(s.counterparty)}</div>
    <div><span class="muted small">Подрядчик (получатель)</span><br>${esc(s.contractor || '—')}</div><div><span class="muted small">Склад</span><br>${esc(s.warehouse)}</div>
    <div><span class="muted small">Куратор</span><br>${esc(s.curator || '—')}</div>
    <div><span class="muted small">Ключ заявки</span><br>${esc(s.order_key || '—')}</div><div><span class="muted small">Срок оплаты</span><br>${fmtD(s.due_date)}</div>
    <div><span class="muted small">Сумма / оплачено / долг</span><br>${money(s.amount)} / ${money(s.paid)} / <b>${money(s.debt)}</b></div>
    ${s.comment ? `<div class="wide"><span class="muted small">Комментарий</span><br>${esc(s.comment)}</div>` : ''}</div>
    ${manual ? '' : `<div class="row" style="margin-top:14px"><label>Привязка к заявке<select id="shLink">${options(s.candidates, s.order_id, { empty: '— не привязана —', label: (o) => `${o.number} от ${fmtD(o.date)} (осталось ${qty(o.remaining)})` })}</select></label>
      <button class="btn primary" onclick="shipLink(${s.id})">Сохранить привязку</button></div>`}</div>
    <form id="docF" class="card editor" onsubmit="event.preventDefault();shipDocs(${s.id})"><h3 style="margin-top:0">Документы отгрузки ${s.docs_complete ? pill('полностью оформлена', 'green') : pill('нет: ' + s.docs_label, s.docs_controlled ? 'orange' : '')}</h3>
      <div class="form-grid">${docRow('proxy', 'Доверенность')}${docRow('ttn', 'ТТН')}${docRow('invoice', 'Накладная')}${docRow('esf', 'ЭСФ')}</div>
      <div class="row" style="margin-top:12px"><button class="btn primary">Сохранить документы</button>
      <span class="muted small">Номер и дата заполняются парой. Накладная — в день отгрузки; ЭСФ — до ${fmtD(s.esf_due)}${!s.esf_no && s.docs_controlled ? ` (${esfLeft >= 0 ? 'осталось ' + esfLeft + ' дн.' : '<b class="neg">просрочено на ' + (-esfLeft) + ' дн.</b>'})` : ''}.
      ${s.docs_controlled ? '' : 'Отгрузка раньше даты начала контроля документов — сигналы не формируются.'}</span></div></form>
    <h2>Позиции</h2>${table('shl', [{ k: 'product', t: 'Позиция' }, { k: 'qty', t: 'Кол-во', num: true }, { k: 'price', t: 'Цена', num: true, f: (l) => money(l.price) },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (l) => money(l.amount) }, { k: 'cost', t: 'Себестоимость 1С', num: true, f: (l) => l.cost === null ? '—' : money(l.cost) }], s.lines, { noSearch: true })}
    ${historyBlock(s.history)}`);
});
async function shipDocs(id) { await run(() => PUT(`/api/shipments/${id}/docs`, formData($('#docF'))), 'Документы сохранены'); S.dirty = false; router(); }
async function shipDel(id) { if (!confirm('Удалить отгрузку? Количество вернётся в остаток к отгрузке по заявке.')) return; await run(() => DEL('/api/shipments/' + id), 'Отгрузка удалена'); location.hash = '#/shipments'; }
async function shipLink(id) { await run(() => POST(`/api/shipments/${id}/link`, { order_id: $('#shLink').value }), 'Привязка сохранена'); router(); }
R('/receipts', async () => {
  const all = await GET('/api/receipts');
  mount(`<div class="row"><h1>Приходы</h1><span class="spacer"></span><a class="btn primary" href="#/receipts/new">+ Новый приход</a></div>${table('rcs', [
    { k: 'doc_no', t: 'Документ', f: (r) => `<a href="#/receipts/${r.id}">${esc(r.doc_no)}</a>` }, { k: 'doc_date', t: 'Дата', f: (r) => fmtD(r.doc_date) },
    { k: 'source', t: 'Источник', v: (r) => r.source_label, f: (r) => pill(r.source_label, r.source === 'manual' ? 'blue' : '') },
    { k: 'counterparty', t: 'Поставщик' }, { k: 'warehouse', t: 'Склад' },
    { k: 'po_number', t: 'Заказ', f: (r) => r.po_id ? `<a href="#/pos/${r.po_id}">${esc(r.po_number)}</a>` : pill('Требует привязки', 'orange') },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (r) => money(r.amount) },
    { k: 'due_date', t: 'Срок оплаты', f: (r) => fmtD(r.due_date) },
    { k: 'debt', t: 'К оплате', num: true, sum: true, money: true, f: (r) => r.debt > 0 ? money(r.debt) : '—' },
  ], all, { href: (r) => `#/receipts/${r.id}`, file: 'prihody', rowCls: (r) => (!r.po_id ? 'orange' : '') })}`);
});
R('/receipts/(\\d+)', async (id) => {
  const r = await GET('/api/receipts/' + id);
  const diff = r.lines.filter((l) => l.price && Math.abs(l.price - l.current_purchase) > 0.001);
  const manual = r.source === 'manual';
  mount(`<div class="row"><h1>Приход ${esc(r.doc_no)} от ${fmtD(r.doc_date)}</h1>${pill(r.source_label, manual ? 'blue' : '')}<span class="spacer"></span>
    ${manual ? `<a class="btn" href="#/receipts/${r.id}/edit">Изменить</a> <button class="btn danger" onclick="rcDel(${r.id})" ${r.has_payments ? 'disabled title="К приходу привязана оплата"' : ''}>Удалить</button>` : ''}
    <a class="btn" href="#/receipts">← К списку</a></div>
    <div class="card"><div class="form-grid"><div><span class="muted small">Поставщик</span><br>${esc(r.counterparty)}</div><div><span class="muted small">Склад</span><br>${esc(r.warehouse)}</div>
    <div><span class="muted small">Ключ заказа из 1С</span><br>${esc(r.po_key || '—')}</div><div><span class="muted small">Срок оплаты</span><br>${fmtD(r.due_date)}</div>
    <div><span class="muted small">Сумма / к оплате</span><br>${money(r.amount)} / <b>${money(r.debt)}</b></div></div>
    <div class="row" style="margin-top:14px"><label>Привязка к заказу поставщику<select id="rcLink">${options(r.candidates, r.po_id, { empty: '— не привязан —', label: (p) => `${p.number} от ${fmtD(p.date)} (ожидается ${qty(p.remaining)})` })}</select></label>
      <button class="btn primary" onclick="rcLink(${r.id})">Сохранить привязку</button></div></div>
    <h2>Позиции</h2>${table('rcl', [{ k: 'product', t: 'Позиция' }, { k: 'qty', t: 'Кол-во', num: true }, { k: 'price', t: 'Цена прихода', num: true, f: (l) => money(l.price) },
    { k: 'current_purchase', t: 'Закуп в номенклатуре', num: true, f: (l) => `<span class="${Math.abs(l.price - l.current_purchase) > 0.001 ? 'neg' : ''}">${money(l.current_purchase)}</span>` },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (l) => money(l.amount) }], r.lines, { noSearch: true })}
    ${diff.length && canPrice() ? `<div class="warn">Цена прихода отличается от цены закупа в номенклатуре по ${diff.length} поз. <button class="btn small" onclick="rcPrices(${r.id})">Обновить цену закупа в номенклатуре</button></div>` : ''}
    ${historyBlock(r.history)}`);
});
async function rcDel(id) { if (!confirm('Удалить приход? Остаток склада и «Ожидается» по заказу пересчитаются.')) return; await run(() => DEL('/api/receipts/' + id), 'Приход удалён'); location.hash = '#/receipts'; }
async function rcLink(id) { await run(() => POST(`/api/receipts/${id}/link`, { po_id: $('#rcLink').value }), 'Привязка сохранена'); router(); }
async function rcPrices(id) { const r = await run(() => POST(`/api/receipts/${id}/update-prices`, {})); toast(`Обновлено цен: ${r.updated}`); router(); }

/* ============ Дебиторка / кредиторка ============ */
R('/receivables', async () => {
  const d = await GET('/api/receivables');
  mount(`<h1>Дебиторка — долги заказчиков</h1>
    <h2>По заказчикам</h2>${table('recby', [{ k: 'counterparty', t: 'Заказчик' }, { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (b) => money(b.debt) },
    { k: 'overdue', t: 'Просрочено', num: true, sum: true, money: true, f: (b) => b.overdue > 0 ? `<b class="neg">${money(b.overdue)}</b>` : '—' },
    { k: 'items', t: 'Отгрузок с долгом', num: true }, { k: 'advance', t: 'Аванс', num: true, f: (b) => b.advance ? money(b.advance) : '—' }], d.by_counterparty, { noSearch: true, file: 'debitorka_svod' })}
    <h2>По отгрузкам</h2>${table('recit', [
    { k: 'counterparty', t: 'Заказчик' }, { k: 'doc_no', t: 'Отгрузка', f: (s) => `<a href="#/shipments/${s.id}">${esc(s.doc_no)}</a> от ${fmtD(s.doc_date)}` },
    { k: 'order_number', t: 'Заявка', f: (s) => s.order_id ? `<a href="#/orders/${s.order_id}">${esc(s.order_number)}</a>` : '—' },
    { k: 'amount', t: 'Сумма', num: true, money: true, f: (s) => money(s.amount) }, { k: 'paid', t: 'Оплачено', num: true, money: true, f: (s) => money(s.paid) },
    { k: 'debt', t: 'Долг', num: true, sum: true, money: true, f: (s) => money(s.debt) },
    { k: 'due_date', t: 'Срок оплаты', f: (s) => fmtD(s.due_date) },
    { k: 'overdue_days', t: 'Просрочка, дн.', num: true, f: (s) => s.overdue ? `<b class="neg">${s.overdue_days}</b>` : '—' }],
    d.items, { file: 'debitorka', rowCls: (s) => s.overdue ? 'red' : (s.due_date <= addDays(today(), S.meta.settings.threshold_receivable_soon) ? 'orange' : '') })}`);
});
R('/payables', async () => {
  const d = await GET('/api/payables');
  mount(`<h1>Оплаты поставщикам — график и обязательства</h1>
    <h2>По поставщикам</h2>${table('payby', [{ k: 'counterparty', t: 'Поставщик' }, { k: 'debt', t: 'Обязательства', num: true, sum: true, money: true, f: (b) => money(b.debt) },
    { k: 'overdue', t: 'Просрочено', num: true, sum: true, money: true, f: (b) => b.overdue > 0 ? `<b class="neg">${money(b.overdue)}</b>` : '—' },
    { k: 'future_prepay', t: 'Будущие предоплаты', num: true, sum: true, money: true, f: (b) => b.future_prepay ? money(b.future_prepay) : '—' }], d.by_counterparty, { noSearch: true, file: 'kreditorka_svod' })}
    <h2>График оплат</h2>${table('payit', [
    { k: 'due', t: 'Срок оплаты', f: (x) => fmtD(x.due) }, { k: 'counterparty', t: 'Поставщик' },
    { k: 'doc', t: 'Основание', f: (x) => x.receipt_id ? `<a href="#/receipts/${x.receipt_id}">${esc(x.doc)}</a>` : `<a href="#/pos/${x.po_id}">${esc(x.doc)}</a>` },
    { k: 'kind', t: 'Тип', f: (x) => x.kind === 'prepay' ? 'Предоплата' : 'По приходу' },
    { k: 'amount', t: 'Сумма', num: true, money: true, f: (x) => money(x.amount) }, { k: 'paid', t: 'Оплачено', num: true, money: true, f: (x) => money(x.paid) },
    { k: 'debt', t: 'К оплате', num: true, sum: true, money: true, f: (x) => money(x.debt) },
    { k: 'overdue_days', t: 'Просрочка, дн.', num: true, f: (x) => x.overdue ? `<b class="neg">${x.overdue_days}</b>` : '—' }],
    d.items, { file: 'grafik_oplat', rowCls: (x) => x.overdue ? 'red' : (x.due <= addDays(today(), S.meta.settings.threshold_payable_week) ? 'orange' : '') })}`);
});

/* ============ Оплаты ============ */
R('/payments', async () => {
  const all = await GET('/api/payments');
  mount(`<div class="row"><h1>Оплаты</h1><span class="spacer"></span><button class="btn primary" onclick="payForm()">+ Добавить оплату</button></div>
    ${table('pays', [
    { k: 'date', t: 'Дата', f: (p) => fmtD(p.date) },
    { k: 'direction', t: 'Направление', f: (p) => p.direction === 'in' ? pill('Входящая', 'green') : pill('Исходящая', 'orange') },
    { k: 'counterparty', t: 'Контрагент' }, { k: 'amount', t: 'Сумма', num: true, money: true, f: (p) => money(p.amount) },
    { k: 'target_label', t: 'Распределение' }, { k: 'basis', t: 'Основание' }, { k: 'doc_no', t: '№ док.' },
    { k: 'source', t: 'Источник', f: (p) => p.source === '1c' ? '1С' : 'Вручную' },
    { k: 'id', t: '', f: (p) => `<button class="btn small" onclick="payTarget(${p.id},${p.counterparty_id},'${p.direction}')">Основание</button> ${p.source === 'manual' ? `<button class="btn small danger" onclick="payDel(${p.id})">✕</button>` : ''}` }],
    all, { file: 'oplaty' })}
    <div class="card small muted">Оплата без явного основания распределяется по отгрузкам (приходам) контрагента по FIFO — сначала с более ранним сроком оплаты. Основание можно указать вручную.</div>`);
});
function payForm() {
  openModal(`<h2>Новая оплата</h2><form id="payF" onsubmit="event.preventDefault();paySave()"><div class="form-grid">
    <label>Направление<select name="direction" onchange="payCps()"><option value="in">Входящая (от заказчика)</option><option value="out">Исходящая (поставщику)</option></select></label>
    <label>Дата<input type="date" name="date" value="${today()}" required></label>
    <label>Контрагент<select name="counterparty_id" id="payCp" required onchange="payTargets()"></select></label>
    <label>Сумма, ₸<input name="amount" inputmode="decimal" required></label>
    <label class="wide">К чему относится<select name="target" id="payTgt"><option value="">FIFO по сроку оплаты</option></select></label>
    <label>№ документа<input name="doc_no"></label><label>Основание<input name="basis"></label></div>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
  payCps();
}
function payCps() {
  const dir = $('#payF [name=direction]').value;
  $('#payCp').innerHTML = options(S.meta.counterparties.filter(dir === 'in' ? isCustomer : isSupplier), null, { empty: '— выберите —' }); payTargets();
}
async function payTargets(sel) {
  const f = $('#payF') || $('#payT'); const dir = f.querySelector('[name=direction]').value; const cid = f.querySelector('[name=counterparty_id]').value;
  const list = cid ? await GET(`/api/payment-targets?counterparty_id=${cid}&direction=${dir}`) : [];
  f.querySelector('[name=target]').innerHTML = `<option value="">FIFO по сроку оплаты</option>` + list.map((t) => `<option value="${t.type}:${t.id}" ${sel === t.type + ':' + t.id ? 'selected' : ''}>${esc(t.label)}</option>`).join('');
}
async function paySave() {
  const b = formData($('#payF')); const [tt, tid] = (b.target || ':').split(':'); b.target_type = tt; b.target_id = tid;
  await run(() => POST('/api/payments', b), 'Оплата добавлена'); closeModal(); router();
}
async function payTarget(id, cid, dir) {
  openModal(`<h2>Основание оплаты</h2><form id="payT" onsubmit="event.preventDefault();payTargetSave(${id})">
    <input type="hidden" name="direction" value="${dir}"><input type="hidden" name="counterparty_id" value="${cid}">
    <label>К чему относится<select name="target"></select></label>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
  payTargets();
}
async function payTargetSave(id) { const [tt, tid] = ($('#payT [name=target]').value || ':').split(':'); await run(() => PUT('/api/payments/' + id, { target_type: tt, target_id: tid }), 'Сохранено'); closeModal(); router(); }
async function payDel(id) { if (!confirm('Удалить оплату?')) return; await run(() => DEL('/api/payments/' + id), 'Удалено'); router(); }

/* ============ Прибыль ============ */
R('/profit', async () => {
  const [f, t] = periodRange(DASH_PERIOD, S.pf, S.pt);
  const list = await GET(`/api/profit?from=${f}&to=${t}`);
  mount(`<h1>Фактическая прибыль по отгрузкам</h1>${periodPicker()}
    ${table('profit', [
    { k: 'date', t: 'Дата', f: (x) => fmtD(x.date) }, { k: 'doc_no', t: 'Отгрузка', f: (x) => `<a href="#/shipments/${x.shipment_id}">${esc(x.doc_no)}</a>` },
    { k: 'order_number', t: 'Заявка', f: (x) => x.order_id ? `<a href="#/orders/${x.order_id}">${esc(x.order_number)}</a>` : '—' },
    { k: 'counterparty', t: 'Заказчик' }, { k: 'product', t: 'Позиция' }, { k: 'qty', t: 'Кол-во', num: true },
    { k: 'revenue', t: 'Выручка', num: true, sum: true, money: true, f: (x) => money(x.revenue) },
    { k: 'profit_calc', t: 'Прибыль (закуп из расчёта)', num: true, sum: true, money: true, f: (x) => money(x.profit_calc) + (x.estimated ? ' <span class="muted small" title="Нет привязки к заявке — закуп из номенклатуры">*</span>' : '') },
    { k: 'profit_1c', t: 'Прибыль (себестоимость 1С)', num: true, sum: true, money: true, f: (x) => x.profit_1c === null ? '—' : money(x.profit_1c) },
    { k: 'diff', t: 'Разница', num: true, v: (x) => x.profit_1c === null ? null : x.profit_1c - x.profit_calc, f: (x) => x.profit_1c === null ? '—' : money(x.profit_1c - x.profit_calc) }],
    list, { file: 'pribyl' })}`);
});

/* ============ Справочники ============ */
R('/products', async () => {
  const list = await GET('/api/products');
  mount(`<div class="row"><h1>Номенклатура и цены</h1><span class="spacer"></span>${can('catalog') ? '<button class="btn primary" onclick="prodForm()">+ Позиция</button>' : ''}</div>
    ${table('prods', [
    { k: 'code', t: 'Код' }, { k: 'name', t: 'Наименование' }, { k: 'unit', t: 'Ед.' }, { k: 'grp', t: 'Группа' },
    { k: 'purchase_price', t: 'Закуп', num: true, f: (p) => money(p.purchase_price) }, { k: 'markup', t: 'Наценка %', num: true },
    { k: 'sale_price', t: 'Цена продажи', num: true, f: (p) => money(p.sale_price) }, { k: 'unit_profit', t: 'Прибыль/ед.', num: true, f: (p) => money(p.unit_profit) },
    { k: 'min_stock', t: 'Мин. остаток', num: true },
    { k: 'id', t: '', f: (p) => `<button class="btn small" onclick="prodForm(${p.id})">Изменить</button> <button class="btn small" onclick="prodHist(${p.id})">История цены</button>` }],
    list, { file: 'nomenklatura' })}
    <div class="card small muted">Позиции, цены закупа и продажи вносят менеджеры; цены действуют только в текущем проекте. Все изменения цен сохраняются в истории.</div>`);
  S.prods = list;
});
function prodForm(id) {
  const p = id ? S.prods.find((x) => x.id === id) : { unit: 'шт', markup: 0, purchase_price: 0, min_stock: 0 };
  const dis = canPrice() ? '' : 'disabled';
  if (!id) p.markup = num(S.meta.settings.default_markup);
  const sp = Math.round(num(p.purchase_price) * (1 + num(p.markup) / 100) * 100) / 100;
  openModal(`<h2>${id ? 'Позиция' : 'Новая позиция'}</h2><form id="prodF" onsubmit="event.preventDefault();prodSave(${id || 'null'})"><div class="form-grid">
    <label>Код / артикул 1С<input name="code" value="${esc(p.code || '')}" placeholder="${id ? '' : 'присвоится автоматически'}"></label>
    <label class="wide">Наименование<input name="name" value="${esc(p.name || '')}" required></label>
    <label>Ед. изм.<input name="unit" value="${esc(p.unit || '')}"></label><label>Группа<input name="grp" value="${esc(p.grp || '')}"></label>
    <label>Цена закупа, ₸<input name="purchase_price" inputmode="decimal" value="${esc(p.purchase_price)}" ${dis} oninput="prodCalc()"></label>
    <label>Наценка %<input name="markup" inputmode="decimal" value="${esc(Math.round(num(p.markup) * 100) / 100)}" ${dis} oninput="prodCalc()"></label>
    <label>Цена продажи, ₸<input name="sale_price" inputmode="decimal" value="${esc(sp)}" ${dis} oninput="prodCalc(true)"></label>
    <label>Мин. остаток<input name="min_stock" inputmode="decimal" value="${esc(p.min_stock)}"></label>
    <div id="prodCalc" class="wide muted"></div></div>
    <div class="modal-actions">${id ? `<button type="button" class="btn danger" onclick="prodDel(${id})">Удалить</button><span class="spacer"></span>` : ''}<button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
  prodCalc();
}
function prodCalc(fromSale) {
  const f = $('#prodF'); const pp = num(f.purchase_price.value);
  let sp;
  if (fromSale) { sp = num(f.sale_price.value); if (pp > 0) f.markup.value = Math.round((sp / pp - 1) * 10000) / 100; }
  else { sp = Math.round(pp * (1 + num(f.markup.value) / 100) * 100) / 100; f.sale_price.value = sp; }
  $('#prodCalc').innerHTML = `Прибыль на единицу: <b class="${sp - pp < 0 ? 'neg' : ''}">${money(sp - pp)}</b>${pp > 0 ? '' : ' · <span class="muted">укажите цену закупа, чтобы рассчитать наценку</span>'}`;
}
async function prodSave(id) {
  const f = $('#prodF'); const b = formData(f); b.purchase_price = num(f.purchase_price.value); b.markup = num(f.markup.value); b.min_stock = num(b.min_stock);
  b.sale_price = num(f.sale_price.value);
  await run(() => id ? PUT('/api/products/' + id, b) : POST('/api/products', b), 'Сохранено'); closeModal(); router();
}
async function prodDel(id) { if (!confirm('Удалить позицию?')) return; await run(() => DEL('/api/products/' + id), 'Удалено'); closeModal(); router(); }
async function prodHist(id) {
  const h = (await GET(`/api/history?entity=product&id=${id}`));
  openModal(`<h2>История цены закупа и наценки</h2>${h.length ? `<table><thead><tr><th>Дата</th><th>Кто</th><th>Поле</th><th>Было</th><th>Стало</th></tr></thead><tbody>${h.map((x) => `<tr><td>${fmtD(x.at)}</td><td>${esc(x.user || '')}</td><td>${esc(FIELD_LABEL[x.field] || x.field)}</td><td class="num">${esc(x.old)}</td><td class="num">${esc(x.new)}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">Изменений не было</div>'}
    <div class="modal-actions"><button class="btn" onclick="closeModal()">Закрыть</button></div>`);
}
R('/counterparties', async () => {
  const list = await GET('/api/counterparties'); S.cps = list;
  mount(`<div class="row"><h1>Контрагенты</h1><span class="spacer"></span>${can('catalog') ? '<button class="btn primary" onclick="cpForm()">+ Контрагент</button>' : ''}</div>
    ${table('cps', [{ k: 'name', t: 'Наименование (как в 1С)' }, { k: 'type', t: 'Тип', v: (c) => CPTYPE[c.type] + (c.is_contractor ? ', подрядчик' : ''), f: (c) => esc(CPTYPE[c.type]) + (c.is_contractor ? ' ' + pill('подрядчик') : '') }, { k: 'deferral_days', t: 'Отсрочка, дн.', num: true }, { k: 'contact', t: 'Контакт' },
    { k: 'id', t: '', f: (c) => `<button class="btn small" onclick="cpForm(${c.id})">Изменить</button>` }], list, { file: 'kontragenty' })}`);
});
function cpForm(id) {
  const c = id ? S.cps.find((x) => x.id === id) : { type: 'customer', deferral_days: 0, is_contractor: 0 };
  openModal(`<h2>${id ? 'Контрагент' : 'Новый контрагент'}</h2><form id="cpF" onsubmit="event.preventDefault();cpSave(${id || 'null'})"><div class="form-grid">
    <label class="wide">Наименование (как в 1С)<input name="name" value="${esc(c.name || '')}" required></label>
    <label>Тип<select name="type">${Object.entries(CPTYPE).map(([k, v]) => `<option value="${k}" ${c.type === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
    <label>Отсрочка оплаты, дней<input name="deferral_days" inputmode="numeric" value="${esc(c.deferral_days)}"></label>
    <label class="wide check"><input type="checkbox" name="is_contractor" ${c.is_contractor ? 'checked' : ''}> Подрядчик — получает товар по доверенности (выбирается в заявке как «Подрядчик»)</label>
    <label class="wide">Контакт<input name="contact" value="${esc(c.contact || '')}"></label></div>
    <div class="modal-actions">${id ? `<button type="button" class="btn danger" onclick="cpDel(${id})">Удалить</button><span class="spacer"></span>` : ''}<button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
}
async function cpSave(id) { const b = formData($('#cpF')); await run(() => id ? PUT('/api/counterparties/' + id, b) : POST('/api/counterparties', b), 'Сохранено'); closeModal(); router(); }
async function cpDel(id) { if (!confirm('Удалить контрагента?')) return; await run(() => DEL('/api/counterparties/' + id), 'Удалено'); closeModal(); router(); }
R('/warehouses', async () => {
  const list = await GET('/api/warehouses');
  mount(`<div class="row"><h1>Склады</h1><span class="spacer"></span><button class="btn primary" onclick="whForm()">+ Склад</button></div>
    ${table('whs', [{ k: 'name', t: 'Наименование (как в 1С)' }, { k: 'id', t: '', f: (w) => `<button class="btn small" onclick="whForm(${w.id}, '${esc(w.name).replace(/'/g, '&#39;')}')">Переименовать</button>` }], list, { noSearch: true })}
    <div class="card small muted">Наименования складов должны совпадать с 1С — по ним сопоставляются остатки, реализации и поступления.</div>`);
});
function whForm(id, name) {
  openModal(`<h2>${id ? 'Склад' : 'Новый склад'}</h2><form id="whF" onsubmit="event.preventDefault();whSave(${id || 'null'})"><label>Наименование<input name="name" value="${esc(name || '')}" required></label>
  <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
}
async function whSave(id) { const b = formData($('#whF')); await run(() => id ? PUT('/api/warehouses/' + id, b) : POST('/api/warehouses', b), 'Сохранено'); closeModal(); router(); }

/* ============ Импорт ============ */
let IMP = { kind: 'stock', preview: null, info: null };
const ALIAS_KIND = { product: 'Номенклатура', warehouse: 'Склады', counterparty: 'Контрагенты' };
async function importPage(kinds, title, intro) {
  IMP.info = await GET('/api/import/info');
  if (!kinds.includes(IMP.kind)) { IMP.kind = kinds[0]; IMP.preview = null; }
  const info = IMP.info;
  const fields = info.fields[IMP.kind];
  const tpl = info.templates[IMP.kind] || {};
  const p = IMP.preview && IMP.preview.kind === IMP.kind ? IMP.preview : null;
  mount(`<h1>${title}</h1>${intro}
    <div class="tabs">${kinds.map((k) => `<button class="btn ${IMP.kind === k ? 'on' : ''}" onclick="IMP.kind='${k}';IMP.preview=null;router()">${esc(info.kinds[k])}</button>`).join('')}</div>
    <div class="card"><div class="row"><label style="min-width:280px">Файл (.xlsx или .csv)<input type="file" id="impFile" accept=".xlsx,.csv,.txt"></label>
      <button class="btn primary" onclick="impPreview()">Загрузить и проверить</button><span class="spacer"></span>
      <button class="btn" onclick="impTemplate()">Шаблон колонок</button></div>
      <div class="small muted" style="margin-top:8px">Ожидаемые колонки: ${Object.entries(fields).map(([f, x]) => `${x.required ? '<b>' : ''}${esc(tpl[f] || x.label)}${x.required ? '</b>' : ''}`).join(', ')}. Жирным — обязательные.
        Строка заголовков ищется автоматически; строки «Итого» пропускаются.</div></div>
    <div id="impPrev">${p ? impPreviewHtml(p) : ''}</div>
    ${kinds.includes('stock') ? `<h2>Журнал импорта</h2>${table('implog', [{ k: 'at', t: 'Когда', f: (r) => fmtD(r.at) }, { k: 'kind', t: 'Отчёт', f: (r) => esc(info.kinds[r.kind.replace('migration_', '')] || r.kind) },
    { k: 'filename', t: 'Файл' }, { k: 'user', t: 'Кто' }, { k: 'stats', t: 'Результат', f: (r) => esc(impStats(JSON.parse(r.stats || '{}'))) }], info.log, { noSearch: true, file: 'zhurnal_importa' })}
    <h2>Запомненные сопоставления</h2>${table('aliases', [{ k: 'kind', t: 'Справочник', f: (a) => ALIAS_KIND[a.kind] }, { k: 'ext', t: 'Значение в 1С' },
    { k: 'target_id', t: 'Сопоставлено с', f: (a) => esc(aliasTarget(a)) }, { k: 'x', t: '', f: (a) => `<button class="btn small danger" onclick="aliasDel('${a.kind}', '${esc(a.ext).replace(/'/g, '&#39;')}')">✕</button>` }], info.aliases, { noSearch: true, empty: 'Пока нет' })}` : ''}`);
}
function aliasTarget(a) {
  const list = a.kind === 'product' ? S.meta.products : a.kind === 'warehouse' ? S.meta.warehouses : S.meta.counterparties;
  return list.find((x) => x.id === a.target_id)?.name || '—';
}
async function aliasDel(kind, ext) { await run(() => DEL(`/api/aliases?kind=${encodeURIComponent(kind)}&ext=${encodeURIComponent(ext)}`), 'Удалено'); router(); }
const STAT_LABEL = { new: 'новых', updated: 'обновлено', applied: 'записей', warehouses: 'складов', skipped: 'пропущено', skipped_docs: 'пропущено документов', skipped_lines: 'пропущено строк', unlinked: 'без привязки', skipped_existing: 'уже были', exists_manual: 'уже внесены вручную (не изменены)', auto_reserved: 'автоматических резервов' };
const impStats = (s) => Object.entries(s).map(([k, v]) => `${STAT_LABEL[k] || k}: ${v}`).join(', ') || '—';
function impPreviewHtml(p) {
  if (p.error) return `<div class="warn red">${esc(p.error)}</div>${p.headers?.length ? `<div class="card small">Найденные заголовки: ${p.headers.filter(Boolean).map(esc).join(' · ')}</div>` : ''}`;
  const um = p.unmatched; const umCount = um.product.length + um.warehouse.length + um.counterparty.length;
  const sumLine = p.kind === 'stock' ? `Строк: <b>${p.rows}</b> · склады в файле: ${p.warehouses.map(esc).join(', ') || '—'} (остатки по ним будут заменены)`
    : (p.docs !== undefined ? `Документов: <b>${p.docs}</b> · новых: <b>${p.new}</b> · обновится: <b>${p.updated}</b>${p.unlinked !== undefined ? ` · без привязки к ${p.kind === 'sales' ? 'заявке' : 'заказу'}: <b>${p.unlinked}</b>` : ''}${p.skipped_existing ? ` · уже есть: ${p.skipped_existing}` : ''}${p.exists_manual ? ` · <b>уже есть (внесены вручную, импорт их не изменит): ${p.exists_manual}</b>` : ''}`
      : `Строк: <b>${p.rows}</b> · новых: <b>${p.new}</b> · обновится: <b>${p.updated}</b>${p.bad_direction ? ` · <span class="neg">не распознано направление: ${p.bad_direction}</span>` : ''}`);
  const umHtml = (kind, list) => list.map((u, i) => `<tr><td>${esc(ALIAS_KIND[kind])}</td><td><b>${esc(u.ext)}</b> ${u.name ? `<span class="muted">${esc(u.name)}</span>` : ''}</td>
    <td><select id="um-${kind}-${i}">${options(kind === 'product' ? S.meta.products : kind === 'warehouse' ? S.meta.warehouses : S.meta.counterparties, null, { empty: '— выберите —', label: (x) => x.code ? `${x.name} (${x.code})` : x.name })}</select></td>
    <td class="nowrap"><button class="btn small" onclick="umBind('${kind}', ${i})">Привязать</button> <button class="btn small" onclick="umCreate('${kind}', ${i})">Создать новый</button></td></tr>`).join('');
  return `<div class="card"><h3 style="margin-top:0">Предпросмотр: ${esc(p.filename)}</h3><div>${sumLine}</div>
    ${umCount ? `<div class="warn">Не удалось сопоставить ${umCount} знач. Привяжите их один раз — дальше сопоставление запомнится. Несопоставленные строки при применении будут пропущены.</div>
      <table><thead><tr><th>Справочник</th><th>Значение в файле</th><th>Сопоставить с</th><th></th></tr></thead><tbody>${umHtml('product', um.product)}${umHtml('warehouse', um.warehouse)}${umHtml('counterparty', um.counterparty)}</tbody></table>` : '<div class="muted small" style="margin:8px 0">Все значения сопоставлены.</div>'}
    <h3>Первые строки</h3><div class="tbl-wrap"><table><thead><tr>${Object.values(p.fields).map((f) => `<th>${esc(f)}</th>`).join('')}</tr></thead><tbody>
      ${p.sample.map((r) => `<tr>${Object.keys(p.fields).map((f) => `<td>${esc(f === 'date' || f.endsWith('_date') ? (r[f] ? fmtD(r[f]) : '') : f === 'direction' ? ({ in: 'входящая', out: 'исходящая' }[r[f]] || '?') : (r[f] ?? ''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
    <div class="row" style="margin-top:14px"><button class="btn primary" onclick="impApply()">Применить импорт</button><button class="btn" onclick="IMP.preview=null;router()">Отмена</button></div></div>`;
}
async function impPreview() {
  const f = $('#impFile').files[0]; if (!f) return toast('Выберите файл', true);
  const data = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(f); });
  IMP.preview = await run(() => POST('/api/import/preview', { kind: IMP.kind, filename: f.name, data }));
  $('#impPrev').innerHTML = impPreviewHtml(IMP.preview);
}
async function impRefresh() { await loadMeta(); IMP.preview = await run(() => POST('/api/import/preview', { kind: IMP.kind, token: IMP.preview.token })); $('#impPrev').innerHTML = impPreviewHtml(IMP.preview); }
async function umBind(kind, i) {
  const v = $(`#um-${kind}-${i}`).value; if (!v) return toast('Выберите значение из справочника', true);
  await run(() => POST('/api/aliases', { kind, ext: IMP.preview.unmatched[kind][i].ext, target_id: v }), 'Сопоставление сохранено'); impRefresh();
}
async function umCreate(kind, i) {
  const u = IMP.preview.unmatched[kind][i]; const create = {};
  if (kind === 'counterparty') { const t = IMP.kind === 'receipts' || (IMP.kind === 'payments' && confirm('Это поставщик? (ОК — поставщик, Отмена — заказчик)')) ? 'supplier' : 'customer'; create.type = t; }
  if (kind === 'product') create.name = u.name || u.ext;
  await run(() => POST('/api/aliases', { kind, ext: u.ext, create }), 'Создано'); impRefresh();
}
async function impApply() {
  const r = await run(() => POST('/api/import/apply', { token: IMP.preview.token }));
  toast('Импорт выполнен: ' + impStats(r)); IMP.preview = null; router();
}
function impTemplate() {
  const fields = IMP.info.fields[IMP.kind]; const tpl = IMP.info.templates[IMP.kind] || {};
  openModal(`<h2>Шаблон колонок: ${esc(IMP.info.kinds[IMP.kind])}</h2><p class="muted small">Укажите точное название колонки в отчёте 1С. Пусто — искать по стандартным названиям (${'в скобках'}).</p>
    <form id="tplF" onsubmit="event.preventDefault();tplSave()"><div class="form-grid">${Object.entries(fields).map(([f, x]) => `<label>${esc(x.label)}${x.required ? ' *' : ''}<input name="${f}" value="${esc(tpl[f] || '')}" placeholder="${esc(x.synonyms.join(' / '))}"></label>`).join('')}</div>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
}
async function tplSave() { await run(() => POST('/api/import/template', { kind: IMP.kind, template: formData($('#tplF')) }), 'Шаблон сохранён'); closeModal(); router(); }
R('/import', () => importPage(['stock', 'sales', 'receipts', 'payments'], 'Импорт из 1С',
  `<div class="card small"><b>Фактические остатки</b> на складах вносятся вручную по итогам пересчёта — раздел <a href="#/inventory">«Инвентаризация»</a>. Загрузка остатков из 1С здесь остаётся как запасной способ (она тоже заменяет остатки склада). Из 1С удобно загружать <b>оплаты</b>. Отгрузки и приходы менеджеры вносят в приложении в день события; импорт реализаций и поступлений — запасной способ (документ, уже внесённый вручную, импорт не перезаписывает). Выгрузите отчёты в Excel или CSV и загрузите здесь. Повторная загрузка того же файла безопасна: документ с тем же номером и датой обновляется, а не дублируется.
  Чтобы реализация автоматически привязалась к заявке, укажите номер заявки (например, <b>${esc(S.meta.settings.order_prefix)}0012</b>) в «Заказе покупателя» или комментарии документа 1С; для поступлений — номер заказа поставщику.</div>`));
R('/migration', () => importPage(['products', 'orders'], 'Перенос данных из Excel и Google-таблицы',
  `<div class="card small">Однократная загрузка: текущие цены из Excel (номенклатура обновляется по коду) и открытые заявки из Google-таблицы (одна строка = одна позиция заявки; заявки с уже существующим номером пропускаются).
  Сохраните таблицу как .xlsx или .csv. Контрагенты и склады в файле заявок должны быть заведены — несопоставленные можно привязать или создать в предпросмотре.</div>`));

/* ============ История, настройки ============ */
R('/history', async () => {
  const h = await GET('/api/history');
  const ENT = { order: 'Заявка', po: 'Заказ поставщику', spec: 'Спецификация', product: 'Номенклатура', counterparty: 'Контрагент', shipment: 'Отгрузка', receipt: 'Приход', payment: 'Оплата', transfer: 'Перемещение', expense: 'Расход', inventory: 'Инвентаризация' };
  const link = (x) => ({ order: `#/orders/${x.entity_id}`, po: `#/pos/${x.entity_id}`, spec: `#/specs/${x.entity_id}`, shipment: `#/shipments/${x.entity_id}`, receipt: `#/receipts/${x.entity_id}`, transfer: `#/transfers/${x.entity_id}`, expense: '#/expenses', inventory: `#/inventory/${x.entity_id}` }[x.entity]);
  mount(`<h1>История изменений</h1>${table('hist', [{ k: 'at', t: 'Когда', f: (x) => fmtD(x.at) }, { k: 'user', t: 'Кто' },
    { k: 'entity', t: 'Объект', f: (x) => link(x) ? `<a href="${link(x)}">${ENT[x.entity] || x.entity} #${x.entity_id}</a>` : `${ENT[x.entity] || x.entity} #${x.entity_id}` },
    { k: 'field', t: 'Поле', f: (x) => esc(FIELD_LABEL[x.field] || x.field) }, { k: 'old', t: 'Было' }, { k: 'new', t: 'Стало' }], h, { file: 'istoriya' })}`);
});
R('/settings', async () => {
  const st = S.meta.settings; const dir = S.user.role === 'director';
  const T = [['threshold_receivable_soon', 'Дебиторка скоро — за сколько дней до срока'], ['threshold_payable_week', 'Оплаты поставщикам — за сколько дней'],
    ['threshold_stale_order', 'Заявка без движения — дольше скольких дней'], ['threshold_spec_expiring', 'Истекает спецификация — за сколько дней'], ['threshold_import_stale', 'Импорт устарел — больше скольких рабочих дней'],
    ['threshold_esf_days', 'ЭСФ — не позднее скольких дней с отгрузки'], ['threshold_esf_warn', 'ЭСФ — предупреждать за сколько дней до срока'], ['threshold_spec_original', 'Оригинал спецификации — ждать не дольше скольких дней']];
  const P = [['order_prefix', 'Префикс номера заявки'], ['po_prefix', 'Префикс номера заказа поставщику'], ['shipment_prefix', 'Префикс номера отгрузки'], ['receipt_prefix', 'Префикс номера прихода'], ['transfer_prefix', 'Префикс номера перемещения'], ['product_prefix', 'Префикс кода новой позиции']];
  mount(`<h1>Настройки</h1><div class="muted small" style="margin:-6px 0 10px">Пороги, префиксы и наценка — для проекта «${esc(S.meta.project ? S.meta.project.name : '')}». Пароль и пользователи — общие для всех проектов.</div>
    <form id="setF" class="card" onsubmit="event.preventDefault();setSave()"><h3 style="margin-top:0">Пороги «Требует внимания»</h3><div class="form-grid">
      ${T.map(([k, l]) => `<label>${l}<input name="${k}" inputmode="numeric" value="${esc(st[k])}" ${dir ? '' : 'disabled'}></label>`).join('')}
      ${P.map(([k, l]) => `<label>${l}<input name="${k}" value="${esc(st[k] || '')}" ${dir ? '' : 'disabled'}></label>`).join('')}
      <label title="Подставляется в новую позицию номенклатуры этого проекта">Наценка по умолчанию, %<input name="default_markup" inputmode="decimal" value="${esc(st.default_markup ?? 0)}" ${dir ? '' : 'disabled'}></label>
      <label title="Отгрузки раньше этой даты не дают сигналов по документам">Контролировать документы с даты<input type="date" name="docs_control_from" value="${esc(st.docs_control_from || '')}" ${dir ? '' : 'disabled'}></label>
      <label class="check"><input type="checkbox" name="auto_reserve_on_receipt" ${+st.auto_reserve_on_receipt ? 'checked' : ''} ${dir ? '' : 'disabled'}> Приход и перемещение автоматически закрывают дефицит (резерв под заявки)</label></div>
      ${dir ? '<div class="row" style="margin-top:14px"><button class="btn primary">Сохранить</button></div>' : '<div class="muted small" style="margin-top:8px">Меняет руководитель.</div>'}</form>
    <form id="pwF" class="card" onsubmit="event.preventDefault();pwSave()"><h3 style="margin-top:0">Сменить мой пароль</h3><div class="form-grid">
      <label>Текущий пароль<input type="password" name="old" required autocomplete="current-password"></label><label>Новый пароль (от 6 символов)<input type="password" name="new" required autocomplete="new-password"></label></div>
      <div class="row" style="margin-top:14px"><button class="btn primary">Сменить пароль</button></div></form>
    ${dir ? `<div class="card"><div class="row"><h3 style="margin-top:0">Менеджеры и права доступа</h3><span class="spacer"></span><button class="btn primary small" onclick="userNew()">+ Менеджер</button></div>
      <div class="tbl-wrap"><table><thead><tr><th>Логин</th><th>Имя</th><th>Роль</th><th>Права</th><th>Проекты</th><th></th></tr></thead><tbody>
      ${S.meta.users.map((u) => { const all = Object.keys(S.meta.perm_labels).length; const n = (u.perms || []).length;
    return `<tr><td>${esc(u.login)}</td><td>${esc(u.name)}</td><td>${ROLE[u.role]}</td>
        <td>${u.role === 'director' ? 'все' : n === all ? 'все' : n ? `<span title="${esc(u.perms.map((k) => S.meta.perm_labels[k]).join('\n'))}">${n} из ${all}</span>` : '<span class="neg">только просмотр и документы</span>'}</td>
        <td>${u.projects ? esc(u.projects.map((id) => (S.meta.projects.find((p) => p.id === id) || {}).name || id).join(', ')) : 'все'}</td>
        <td class="nowrap"><button class="btn small" onclick="userForm(${u.id})">Изменить</button>${u.role !== 'director' && u.id !== S.user.id ? ` <button class="btn small" onclick="loginAs(${u.id})" title="Открыть приложение от имени этого менеджера">Войти</button>` : ''}</td></tr>`; }).join('')}</tbody></table></div>
      <p class="muted small">«Войти» открывает аккаунт менеджера без его пароля — чтобы проверить, что он видит, или поправить его записи. Изменения пишутся в историю с пометкой «вход руководителя».</p></div>` : ''}`);
});
async function setSave() { await run(() => PUT('/api/settings', formData($('#setF'))), 'Настройки сохранены'); router(); }
async function pwSave() { await run(() => POST('/api/password', formData($('#pwF'))), 'Пароль изменён'); $('#pwF').reset(); }
const roleSelect = (sel, lock) => `<label>Роль<select name="role" ${lock ? 'disabled' : ''}>${Object.entries(ROLE).map(([k, v]) => `<option value="${k}" ${sel === k ? 'selected' : ''}>${v}</option>`).join('')}</select></label>`;
function accessFields(u) {
  const perms = u.perms || Object.keys(S.meta.perm_labels);
  const projs = u.projects;  // null — все проекты
  const allP = S.meta.projects;
  return `<div class="wide access" id="uAccess"><h3>Права доступа</h3><p class="muted small">У руководителя все права всегда. Права менеджера действуют сразу после сохранения.</p>
    ${Object.entries(S.meta.perm_labels).map(([k, t]) => `<label class="check"><input type="checkbox" name="perm_${k}" ${perms.includes(k) ? 'checked' : ''}> ${esc(t)}</label>`).join('')}
    <h3>Проекты</h3>
    <label class="check"><input type="checkbox" name="proj_all" ${projs === null || projs === undefined ? 'checked' : ''} onchange="$$('#uAccess .proj-one').forEach((e) => { e.disabled = this.checked; })"> Все проекты, включая новые</label>
    ${allP.map((p) => `<label class="check"><input type="checkbox" class="proj-one" name="proj_${p.id}" ${!projs || projs.includes(p.id) ? 'checked' : ''} ${projs ? '' : 'disabled'}> ${esc(p.name)}</label>`).join('')}</div>`;
}
function accessBody(form, b) {
  if (form.role && form.role.value === 'director') return b;
  b.perms = Object.keys(S.meta.perm_labels).filter((k) => form['perm_' + k] && form['perm_' + k].checked);
  b.projects = form.proj_all.checked ? null : S.meta.projects.filter((p) => form['proj_' + p.id].checked).map((p) => p.id);
  for (const k of Object.keys(b)) if (k.startsWith('perm_') || k.startsWith('proj_')) delete b[k];
  return b;
}
function userForm(id) {
  const u = S.meta.users.find((x) => x.id === id);
  const self = id === S.user.id;
  openModal(`<h2>Пользователь ${esc(u.login)}</h2><form id="uF" onsubmit="event.preventDefault();userSave(${id})"><div class="form-grid">
    <label>Логин<input name="login" value="${esc(u.login)}" autocomplete="off"></label>
    <label>Имя<input name="name" value="${esc(u.name)}"></label>${roleSelect(u.role, self)}<label>Новый пароль (пусто — не менять)<input name="password" type="password" autocomplete="new-password"></label>
    ${u.role === 'director' ? '<div class="wide muted small">Руководитель: все права и все проекты.</div>' : accessFields(u)}</div>
    <div class="modal-actions">${self ? '' : `<button type="button" class="btn danger" onclick="userDel(${id})">Удалить</button>${u.role !== 'director' ? `<button type="button" class="btn" onclick="loginAs(${id})">Войти в аккаунт</button>` : ''}<span class="spacer"></span>`}<button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
}
function userNew() {
  openModal(`<h2>Новый менеджер</h2><form id="uN" onsubmit="event.preventDefault();userCreate()"><div class="form-grid">
    <label>Логин (латиницей)<input name="login" required autocomplete="off"></label><label>Имя<input name="name" required></label>${roleSelect('sales')}
    <label>Пароль (от 6 символов)<input name="password" type="password" required autocomplete="new-password"></label>
    ${accessFields({ perms: null, projects: null })}</div>
    <p class="muted small">Сообщите сотруднику ссылку на сайт, логин и пароль лично. Он сможет сменить пароль в «Настройках».</p>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Создать</button></div></form>`);
}
async function userCreate() { const f = $('#uN'); await run(() => POST('/api/users', accessBody(f, formData(f))), 'Пользователь создан'); closeModal(); router(); }
async function userDel(id) {
  const u = S.meta.users.find((x) => x.id === id);
  if (!confirm(`Удалить «${u.name}»? Вход в аккаунт сразу закроется. Его документы и записи в истории сохранятся с пометкой «удалён».`)) return;
  await run(() => DEL('/api/users/' + id), 'Удалено'); closeModal(); router();
}
async function userSave(id) { const f = $('#uF'); await run(() => PUT('/api/users/' + id, accessBody(f, formData(f))), 'Сохранено'); closeModal(); router(); }

/* ============ Инвентаризация: фактические остатки вручную ============ */
R('/inventory', async () => {
  const list = await GET('/api/inventories');
  mount(`<div class="row"><h1>Инвентаризация</h1><span class="spacer"></span>${can('inventory') ? '<a class="btn primary" href="#/inventory/new">+ Внести фактические остатки</a>' : ''}</div>
    <div class="card small">Фактическое наличие на складах (в том числе товар, ещё не оформленный на нас в 1С) вносится по итогам пересчёта склада. Внесённые количества становятся остатком склада на этот момент; отгрузки, приходы и перемещения, внесённые позже, учитываются сверху. Позиции, которые вы не пересчитывали, остаются как по учёту.
    ${can('inventory') ? '' : '<br><span class="muted">Вносить остатки может менеджер с правом «Инвентаризация» — его выдаёт руководитель.</span>'}</div>
    ${table('invs', [{ k: 'number', t: '№', f: (i) => `<a href="#/inventory/${i.id}">${esc(i.number)}</a>` }, { k: 'at', t: 'Когда', f: (i) => fmtD(i.at) },
    { k: 'warehouse', t: 'Склад' }, { k: 'user', t: 'Кто' }, { k: 'lines_count', t: 'Пересчитано позиций', num: true }, { k: 'changed', t: 'С расхождением', num: true },
    { k: 'comment', t: 'Комментарий' }], list, { href: (i) => `#/inventory/${i.id}`, file: 'inventarizacii' })}`);
});
let INV = null;
R('/inventory/new', async () => {
  if (!can('inventory')) { mount('<div class="warn">Нет права вносить остатки по инвентаризации. Обратитесь к руководителю.</div>'); return; }
  const whs = S.meta.warehouses;
  const wid = INV && INV.wid && whs.some((w) => w.id === INV.wid) ? INV.wid : (whs[0] || {}).id;
  if (!wid) { mount('<div class="warn">Сначала заведите склад в «Справочниках».</div>'); return; }
  const f = await GET('/api/inventory/' + wid);
  INV = { wid, lines: f.lines };
  mount(`<h1>Фактические остатки по инвентаризации</h1>
    <form id="invF" class="card editor" onsubmit="event.preventDefault();invSave()"><div class="form-grid">
      <label>Склад<select name="warehouse_id" onchange="INV.wid=+this.value;router()">${options(whs, wid)}</select></label>
      <label>Дата и время<input value="сейчас (${fmtD(today())})" disabled></label>
      <label class="wide">Комментарий<input name="comment" placeholder="Например: полный пересчёт, ответственный Иванов"></label>
      <label class="wide check"><input type="checkbox" name="zero_rest" onchange="invSum()"> Полный пересчёт: позиции без факта считать отсутствующими (остаток 0)</label></div>
      <div class="muted small" style="margin:8px 0">Последнее обновление остатков склада: ${f.snap_at ? fmtD(f.snap_at) : 'не было'}. Введите фактическое количество только по пересчитанным позициям; пустое поле — без изменений.</div>
      <div class="row"><input id="invQ" placeholder="Поиск по коду или наименованию" oninput="invFilter()" style="max-width:320px"><span class="spacer"></span><span id="invSum" class="muted"></span></div>
      <div class="tbl-wrap"><table class="inv-table"><thead><tr><th>Код</th><th>Наименование</th><th>Ед.</th><th class="num">По учёту</th><th class="num">Факт</th><th class="num">Разница</th></tr></thead><tbody>
      ${f.lines.map((l) => `<tr data-q="${esc((l.code + ' ' + l.name + ' ' + l.grp).toLowerCase())}"><td>${esc(l.code)}</td><td>${esc(l.name)}</td><td>${esc(l.unit)}</td>
        <td class="num">${qty(l.qty)}</td><td class="num"><input class="inv-in" data-pid="${l.product_id}" inputmode="decimal" placeholder="${esc(qty(l.qty))}" oninput="invSum()"></td><td class="num" id="invd-${l.product_id}"></td></tr>`).join('')}
      </tbody></table></div>
      <div class="row" style="margin-top:14px"><a class="btn" href="#/inventory">Отмена</a><span class="spacer"></span><button class="btn primary">Сохранить остатки</button></div></form>`);
  invSum();
});
function invFilter() {
  const q = $('#invQ').value.trim().toLowerCase();
  for (const tr of $$('.inv-table tbody tr')) tr.style.display = !q || tr.dataset.q.includes(q) ? '' : 'none';
}
function invLines() {
  const zero = $('#invF [name=zero_rest]').checked; const out = [];
  for (const l of INV.lines) {
    const el = $(`.inv-in[data-pid="${l.product_id}"]`); const v = el.value.trim();
    if (v !== '') out.push({ product_id: l.product_id, qty: num(v), before: l.qty });
    else if (zero && Math.abs(l.qty) > 0.0005) out.push({ product_id: l.product_id, qty: 0, before: l.qty });
  }
  return out;
}
function invSum() {
  const ls = invLines(); const byId = Object.fromEntries(ls.map((l) => [l.product_id, l]));
  for (const l of INV.lines) {
    const x = byId[l.product_id]; const el = $('#invd-' + l.product_id); if (!el) continue;
    const d = x ? x.qty - l.qty : null;
    el.innerHTML = d === null ? '' : Math.abs(d) < 0.0005 ? '<span class="muted">0</span>' : `<b class="${d < 0 ? 'neg' : 'pos'}">${d > 0 ? '+' : ''}${qty(d)}</b>`;
  }
  const ch = ls.filter((l) => Math.abs(l.qty - l.before) >= 0.0005).length;
  $('#invSum').textContent = `Внесено позиций: ${ls.length}, с расхождением: ${ch}`;
}
async function invSave() {
  const ls = invLines();
  if (!ls.length) { toast('Внесите фактическое количество хотя бы по одной позиции', true); return; }
  if ($('#invF [name=zero_rest]').checked && !confirm('Все позиции склада без факта будут обнулены. Продолжить?')) return;
  const b = { warehouse_id: INV.wid, comment: $('#invF [name=comment]').value, lines: ls.map((l) => ({ product_id: l.product_id, qty: l.qty })) };
  const r = await run(() => POST('/api/inventories', b), 'Остатки сохранены');
  S.dirty = false;
  if (r.auto_reserved) toast(`Остатки сохранены. Зарезервировано под заявки: ${r.auto_reserved} поз.`);
  location.hash = '#/inventory/' + r.id;
}
R('/inventory/(\\d+)', async (id) => {
  const i = await GET('/api/inventories/' + id);
  const diffCell = (l) => Math.abs(l.diff) < 0.0005 ? '<span class="muted">0</span>' : `<b class="${l.diff < 0 ? 'neg' : 'pos'}">${l.diff > 0 ? '+' : ''}${qty(l.diff)}</b>`;
  mount(`<div class="row"><h1>Инвентаризация ${esc(i.number)}</h1><span class="spacer"></span><a class="btn" href="#/inventory">← Все инвентаризации</a></div>
    <div class="card"><div class="form-grid"><div><span class="muted small">Склад</span><br>${esc(i.warehouse)}</div><div><span class="muted small">Когда</span><br>${fmtD(i.at)}</div>
      <div><span class="muted small">Кто</span><br>${esc(i.user || '—')}</div><div class="wide"><span class="muted small">Комментарий</span><br>${esc(i.comment || '—')}</div></div></div>
    ${table('invl', [{ k: 'code', t: 'Код' }, { k: 'name', t: 'Наименование' }, { k: 'unit', t: 'Ед.' }, { k: 'qty_before', t: 'Было по учёту', num: true },
    { k: 'qty', t: 'Факт', num: true }, { k: 'diff', t: 'Разница', num: true, f: diffCell }], i.lines, { file: 'inventarizaciya_' + i.number })}`);
});

/* ============ Выгрузка всех данных в Excel ============ */
async function exportAll() {
  try {
    toast('Готовим файл…');
    const r = await fetch('/api/export.xlsx', { credentials: 'same-origin' });
    if (!r.ok) { let m = `Ошибка ${r.status}`; try { m = (await r.json()).error || m; } catch (e) { /* пусто */ } throw new Error(m); }
    const blob = await r.blob();
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob);
    a.download = `dannye_${today()}.xlsx`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    toast('Файл скачан');
  } catch (e) { toast(e.message, true); }
}
$('#exportAll').onclick = exportAll;

const pairInputs = (k, label, v = {}, req = false) => `<label>${label} №${req ? ' *' : ''}<input name="${k}_no" value="${esc(v[k + '_no'] || '')}" ${req ? 'required' : ''}></label>
  <label>Дата ${label.toLowerCase()}${req ? ' *' : ''}<input type="date" name="${k}_date" value="${esc(v[k + '_date'] || '')}" ${req ? 'required' : ''}></label>`;
const warnList = (w) => (w || []).map((x) => `<div class="warn">⚠️ ${esc(x)}</div>`).join('');

/* ============ Отгрузка: ручной ввод ============ */
R('/shipments/(new|\\d+/edit)', async (id) => {
  const isNew = id === 'new';
  let sh = { doc_date: today(), lines: [] };
  if (!isNew) sh = await GET('/api/shipments/' + parseInt(id, 10));
  if (!isNew && sh.source !== 'manual') { location.hash = '#/shipments/' + sh.id; return; }
  const orders = (await GET('/api/orders')).filter((o) => o.active && (o.total_remaining > 0 || o.id === sh.order_id));
  let oid = sh.order_id || null;
  if (isNew && S.prefill && S.prefill.kind === 'ship') { oid = S.prefill.order_id; S.prefill = null; }
  ED = { kind: 'ship', id: isNew ? null : sh.id, order: null, lines: [], own: {} };
  for (const l of sh.lines) ED.own[l.product_id] = (ED.own[l.product_id] || 0) + l.qty;
  mount(`<div class="editor"><div class="row"><h1>${isNew ? 'Оформить отгрузку' : 'Отгрузка ' + esc(sh.doc_no)}</h1><span class="spacer"></span>
      <a class="btn" href="${isNew ? '#/shipments' : '#/shipments/' + sh.id}">← Назад</a></div>
    <form id="shF" class="card" onsubmit="event.preventDefault();shipSave()"><div class="form-grid">
      <label>Номер<input name="doc_no" value="${esc(sh.doc_no || '')}" placeholder="автоматически (${esc(S.meta.settings.shipment_prefix)}0001)"></label>
      <label>Дата отгрузки<input type="date" name="doc_date" value="${esc(sh.doc_date)}" required></label>
      <label class="wide">Заявка *<select name="order_id" id="shOrder" required onchange="shipOrder(this.value)">${options(orders, oid, { empty: '— выберите заявку —', label: (o) => `${o.number} · ${o.customer}${o.contractor_id !== o.customer_id ? ' / ' + o.contractor : ''} · осталось ${qty(o.total_remaining)}` })}</select></label>
      <label>Склад отгрузки<select name="warehouse_id" id="shWh">${options(S.meta.warehouses, sh.warehouse_id)}</select></label>
      <div id="shParties" class="wide muted small"></div>
      ${pairInputs('proxy', 'Доверенность', sh, true)}${pairInputs('ttn', 'ТТН', sh, true)}
      ${pairInputs('invoice', 'Накладная', sh)}${pairInputs('esf', 'ЭСФ', sh)}
      <label class="wide">Комментарий<input name="comment" value="${esc(sh.comment || '')}"></label></div>
      <h3>Позиции</h3><div class="tbl-wrap"><table><thead><tr><th>Позиция</th><th class="num">Осталось по заявке</th><th>Отгрузить</th><th></th><th>Цена</th><th class="num">Сумма</th></tr></thead><tbody id="shLines"><tr><td colspan="6" class="empty">Выберите заявку</td></tr></tbody></table></div>
      <div class="row" style="margin-top:10px"><span class="muted small">Обязательны доверенность и ТТН. Накладную и ЭСФ можно внести позже в карточке отгрузки. Отгружать можно частями — каждая часть отдельной отгрузкой со своей ТТН.</span><span class="spacer"></span><span id="shTotal"></span></div>
      <div class="row" style="margin-top:14px"><button class="btn primary">${isNew ? 'Оформить отгрузку' : 'Сохранить'}</button></div></form></div>`,
  () => { if (oid) shipOrder(oid, isNew ? null : sh); });
});
async function shipOrder(oid, sh) {
  if (!oid) { ED.order = null; ED.lines = []; $('#shLines').innerHTML = '<tr><td colspan="6" class="empty">Выберите заявку</td></tr>'; return; }
  const o = await GET('/api/orders/' + oid); ED.order = o;
  if (!sh) $('#shWh').value = o.warehouse_id;
  $('#shParties').innerHTML = `Заказчик (долг): <b>${esc(o.customer)}</b> · подрядчик (доверенность): <b>${esc(o.contractor)}</b> · куратор: <b>${esc(o.curator || '—')}</b>`;
  const byProd = {};
  for (const l of o.lines) {
    const b = byProd[l.product_id] = byProd[l.product_id] || { product_id: l.product_id, product: l.product, unit: l.unit, remaining: 0, price: l.sale_price };
    b.remaining += l.remaining;
  }
  ED.lines = Object.values(byProd).map((b) => {
    const own = ED.own[b.product_id] || 0; const mine = sh ? sh.lines.find((x) => x.product_id === b.product_id) : null;
    return { ...b, remaining: b.remaining + own, qty: mine ? mine.qty : (sh ? '' : b.remaining + own), price: mine ? mine.price : b.price };
  }).filter((l) => l.remaining > 0);
  shipRender();
}
function shipRender() {
  $('#shLines').innerHTML = ED.lines.map((l, i) => `<tr><td>${esc(l.product)}</td><td class="num">${qty(l.remaining)}</td>
    <td><input value="${esc(l.qty)}" inputmode="decimal" oninput="ED.lines[${i}].qty=this.value;shipTotal()"></td><td>${esc(l.unit || '')}</td>
    <td><input value="${esc(l.price)}" inputmode="decimal" oninput="ED.lines[${i}].price=this.value;shipTotal()"></td><td class="num" id="shs-${i}"></td></tr>`).join('') || '<tr><td colspan="6" class="empty">По заявке всё отгружено</td></tr>';
  shipTotal();
}
function shipTotal() {
  let t = 0; ED.lines.forEach((l, i) => { const s = num(l.qty) * num(l.price); t += s; const el = $(`#shs-${i}`); if (el) el.textContent = money(s); });
  $('#shTotal').innerHTML = `Сумма отгрузки: <b>${money(t)}</b>`;
}
async function shipSave() {
  const b = formData($('#shF'));
  b.lines = ED.lines.filter((l) => num(l.qty) > 0).map((l) => ({ product_id: l.product_id, qty: num(l.qty), price: num(l.price) }));
  const r = await run(() => ED.id ? PUT('/api/shipments/' + ED.id, b) : POST('/api/shipments', b), ED.id ? 'Отгрузка сохранена' : 'Отгрузка оформлена');
  S.dirty = false; const sid = ED.id || r.id;
  location.hash = '#/shipments/' + sid;
  if (r.warnings && r.warnings.length) setTimeout(() => toast(r.warnings.join(' · '), true), 400);
}

/* ============ Приход: ручной ввод ============ */
R('/receipts/(new|\\d+/edit)', async (id) => {
  const isNew = id === 'new';
  let rc = { doc_date: today(), lines: [] };
  if (!isNew) rc = await GET('/api/receipts/' + parseInt(id, 10));
  if (!isNew && rc.source !== 'manual') { location.hash = '#/receipts/' + rc.id; return; }
  const pos = (await GET('/api/pos')).filter((p) => (p.active && p.status !== 'draft') || p.id === rc.po_id);
  let poId = rc.po_id || null;
  if (isNew && S.prefill && S.prefill.kind === 'rc') { poId = S.prefill.po_id; S.prefill = null; }
  ED = { kind: 'rc', id: isNew ? null : rc.id, lines: rc.lines.map((l) => ({ product_id: l.product_id, qty: l.qty, price: l.price })) };
  mount(`<div class="editor"><div class="row"><h1>${isNew ? 'Принять приход' : 'Приход ' + esc(rc.doc_no)}</h1><span class="spacer"></span>
      <a class="btn" href="${isNew ? '#/receipts' : '#/receipts/' + rc.id}">← Назад</a></div>
    <form id="rcF" class="card" onsubmit="event.preventDefault();rcSave()"><div class="form-grid">
      <label>Номер<input name="doc_no" value="${esc(rc.doc_no || '')}" placeholder="автоматически (${esc(S.meta.settings.receipt_prefix)}0001)"></label>
      <label>Дата прихода<input type="date" name="doc_date" value="${esc(rc.doc_date)}" required></label>
      <label class="wide">Заказ поставщику (необязательно)<select name="po_id" id="rcPo" onchange="rcPo(this.value, true)">${options(pos, poId, { empty: '— без заказа —', label: (p) => `${p.number} · ${p.supplier} · ${p.warehouse} · ожидается ${qty(p.total_remaining)}` })}</select></label>
      <label>Поставщик *<select name="counterparty_id" id="rcSup" required>${options(S.meta.counterparties.filter(isSupplier), rc.counterparty_id, { empty: '— выберите —' })}</select></label>
      <label title="Фактический склад, куда пришёл товар">Склад прихода *<select name="warehouse_id" id="rcWh" required>${options(S.meta.warehouses, rc.warehouse_id || S.meta.warehouses[0]?.id)}</select></label>
      <label class="wide">Комментарий<input name="comment" value="${esc(rc.comment || '')}"></label></div>
      <h3>Позиции</h3><div class="tbl-wrap"><table><thead><tr><th>Позиция</th><th class="num">Ожидается по заказу</th><th>Принято</th><th></th><th>Цена</th><th class="num">Сумма</th><th></th></tr></thead><tbody id="rcLines"></tbody></table></div>
      <div class="row" style="margin-top:10px"><button type="button" class="btn" onclick="ED.lines.push({product_id:'',qty:'',price:''});rcRender()">+ Строка</button>
        <span class="muted small">Можно принять часть — остаток останется ожидаемым. Приход закрывает дефицит только на складе прихода.</span><span class="spacer"></span><span id="rcTotal"></span></div>
      <div class="row" style="margin-top:14px"><button class="btn primary">${isNew ? 'Принять приход' : 'Сохранить'}</button></div></form></div>`,
  () => { if (poId && isNew) rcPo(poId, true); else { if (poId) rcPo(poId, false); else rcRender(); if (!ED.lines.length) { ED.lines.push({ product_id: '', qty: '', price: '' }); rcRender(); } } });
});
async function rcPo(pid, fill) {
  ED.po = null;
  if (pid) {
    const p = await GET('/api/pos/' + pid); ED.po = p;
    if (fill) {
      $('#rcSup').value = p.supplier_id; $('#rcWh').value = p.warehouse_id;
      ED.lines = p.lines.filter((l) => l.remaining > 0).map((l) => ({ product_id: l.product_id, qty: l.remaining, price: l.price }));
    }
  }
  rcRender();
}
function rcRender() {
  const prods = S.meta.products;
  $('#rcLines').innerHTML = ED.lines.map((l, i) => {
    const p = prods.find((x) => x.id === +l.product_id);
    const pl = ED.po ? ED.po.lines.find((x) => x.product_id === +l.product_id) : null;
    return `<tr><td style="min-width:200px"><select onchange="rcLine(${i},this.value)">${options(prods, l.product_id, { empty: '— выберите —', label: (x) => `${x.name} (${x.code})` })}</select></td>
      <td class="num">${pl ? qty(pl.remaining) : '—'}</td>
      <td><input value="${esc(l.qty)}" inputmode="decimal" oninput="ED.lines[${i}].qty=this.value;rcTotal()"></td><td>${p ? esc(p.unit) : ''}</td>
      <td><input value="${esc(l.price)}" inputmode="decimal" oninput="ED.lines[${i}].price=this.value;rcTotal()">${p && num(l.price) && Math.abs(num(l.price) - p.purchase_price) > 0.001 ? `<div class="small muted">закуп ${money(p.purchase_price)}</div>` : ''}</td>
      <td class="num" id="rcs-${i}"></td><td><button type="button" class="btn small danger" onclick="ED.lines.splice(${i},1);rcRender()">✕</button></td></tr>`;
  }).join('') || '<tr><td colspan="7" class="empty">Добавьте позиции</td></tr>';
  rcTotal();
}
function rcLine(i, pid) {
  const l = ED.lines[i]; l.product_id = +pid || '';
  const pl = ED.po ? ED.po.lines.find((x) => x.product_id === +pid) : null; const p = S.meta.products.find((x) => x.id === +pid);
  l.price = pl ? pl.price : (p ? p.purchase_price : ''); rcRender();
}
function rcTotal() {
  let t = 0; ED.lines.forEach((l, i) => { const s = num(l.qty) * num(l.price); t += s; const el = $(`#rcs-${i}`); if (el) el.textContent = money(s); });
  $('#rcTotal').innerHTML = `Сумма прихода: <b>${money(t)}</b>`;
}
async function rcSave() {
  const b = formData($('#rcF'));
  b.lines = ED.lines.filter((l) => l.product_id && num(l.qty) > 0).map((l) => ({ product_id: l.product_id, qty: num(l.qty), price: l.price === '' ? null : num(l.price) }));
  const r = await run(() => ED.id ? PUT('/api/receipts/' + ED.id, b) : POST('/api/receipts', b), ED.id ? 'Приход сохранён' : 'Приход принят');
  S.dirty = false; const rid = ED.id || r.id;
  const auto = (r.auto_reserved || []).length;
  if (auto) toast(`Приход автоматически зарезервирован под заявки: ${[...new Set(r.auto_reserved.map((x) => x.number))].join(', ')}`);
  if (r.price_diffs && r.price_diffs.length && canPrice() && confirm(`Цена прихода отличается от закупа в номенклатуре:\n${r.price_diffs.map((d) => `${d.product}: ${money(d.purchase_price)} → ${money(d.price)}`).join('\n')}\n\nОбновить цену закупа в номенклатуре?`)) {
    const u = await run(() => POST(`/api/receipts/${rid}/update-prices`, {})); toast(`Обновлено цен: ${u.updated}`);
  }
  location.hash = '#/receipts/' + rid;
}

/* ============ Карточка товара ============ */
const STOCK_METRICS = [
  ['on_hand', 'В наличии', 'Остаток 1С + движения после загрузки остатков'], ['reserved', 'В резерве', 'Резервы по активным заявкам'],
  ['shipped', 'Отгружено', 'За период, по складу отгрузки'], ['received', 'Пришло', 'За период, по фактическому складу прихода'],
  ['moved_in', 'Перемещено (приход)', 'Принятые перемещения за период'], ['moved_out', 'Перемещено (расход)', 'Отправленные перемещения за период'],
  ['expected_ok', 'Ожидается', 'Заказано − получено, срок не прошёл'], ['delayed', 'Задерживается', 'Заказано − получено, ожидаемая дата прошла'],
  ['in_transit', 'В пути между складами', 'Перемещения «В пути» на этот склад'], ['available', 'Свободно', 'В наличии − В резерве'],
  ['demand', 'Потребность без резерва', 'Неотгруженное в заявках без резерва'],
  ['shortage', 'Не хватает', 'max(0, В резерве + Потребность − В наличии)'], ['shortage_after', 'Не хватает с учётом приходов', 'max(0, −(Свободно − Потребность + Ожидается + Задерживается + В пути))'],
];
R('/stock/(\\d+)', async (pid) => {
  const [f, t] = periodRange(DASH_PERIOD, S.pf, S.pt);
  const c = await GET(`/api/stock/${pid}?from=${f}&to=${t}`);
  const cols = [...c.warehouses, { ...c.total, warehouse: 'Итого', warehouse_id: 0 }];
  const bad = (k, v) => (['shortage', 'shortage_after'].includes(k) && v > 0.0001) || v < -0.0001;
  const KIND = { shipment: 'Отгрузка', receipt: 'Приход', transfer_in: 'Перемещение (приход)', transfer_out: 'Перемещение (расход)' };
  mount(`<div class="row"><h1>${esc(c.product.name)} <span class="muted small">${esc(c.product.code)}</span></h1><span class="spacer"></span><a class="btn" href="#/stock">← Остатки</a></div>
    ${periodPicker()}
    <div class="card tbl-wrap"><table><thead><tr><th>Показатель</th>${cols.map((w) => `<th class="num">${esc(w.warehouse)}</th>`).join('')}</tr></thead><tbody>
      ${STOCK_METRICS.map(([k, l, hint]) => `<tr><td title="${esc(hint)}">${l}</td>${cols.map((w) => `<td class="num ${bad(k, w[k]) ? 'neg' : ''} ${w.warehouse_id === 0 ? 'b' : ''}">${qty(w[k])}</td>`).join('')}</tr>`).join('')}
    </tbody></table>
    <div class="muted small" style="margin-top:8px">Единица: ${esc(c.product.unit)} · мин. остаток ${qty(c.product.min_stock)} · к дозаказу ${qty(c.total.reorder)}.
      Последняя загрузка остатков 1С: ${Object.entries(c.snap_at).map(([w, a]) => `${esc(w)} — ${fmtD(a)}`).join(', ') || 'не выполнялась'}. Документы позже загрузки учитываются в «В наличии».</div></div>
    <h2>Резервы и потребность по заявкам</h2>${table('pres', [
      { k: 'warehouse', t: 'Склад' }, { k: 'number', t: 'Заявка', f: (r) => `<a href="#/orders/${r.order_id}">${esc(r.number)}</a>` },
      { k: 'customer', t: 'Заказчик' }, { k: 'contractor', t: 'Подрядчик' }, { k: 'curator', t: 'Куратор' },
      { k: 'desired_date', t: 'Дата отгрузки', f: (r) => fmtD(r.desired_date) },
      { k: 'reserved', t: 'Резерв', num: true, sum: true }, { k: 'unreserved', t: 'Без резерва', num: true, sum: true, f: (r) => r.unreserved > 0 ? `<b class="neg">${qty(r.unreserved)}</b>` : '—' }],
      c.reserves, { noSearch: true, empty: 'Нет активных заявок по позиции', file: 'rezervy_' + c.product.code })}
    <h2>Движения за период</h2>${table('pmov', [
      { k: 'date', t: 'Дата', f: (m) => fmtD(m.date) }, { k: 'kind', t: 'Операция', f: (m) => KIND[m.kind] },
      { k: 'doc', t: 'Документ', f: (m) => `<a href="${m.link}">${esc(m.doc)}</a>` }, { k: 'warehouse', t: 'Склад' },
      { k: 'qty', t: 'Количество', num: true, f: (m) => `<span class="${m.qty < 0 ? 'neg' : ''}">${m.qty > 0 ? '+' : ''}${qty(m.qty)}</span>` },
      { k: 'counted', t: 'В остатке', f: (m) => m.counted ? 'учтено приложением' : '<span class="muted">в остатке 1С</span>' }],
      c.moves, { noSearch: true, empty: 'Движений за период нет', file: 'dvizheniya_' + c.product.code })}`);
});

/* ============ Перемещения ============ */
const TR_PILL = { transit: 'orange', received: 'green', cancelled: '' };
let TR_FILTER = 'transit';
R('/transfers', async () => {
  const all = await GET('/api/transfers');
  const f = { transit: (t) => t.status === 'transit', nottn: (t) => t.ttn_missing && t.status !== 'cancelled', all: () => true };
  mount(`<div class="row"><h1>Перемещения между складами</h1><span class="spacer"></span><a class="btn primary" href="#/transfers/new">+ Новое перемещение</a></div>
    <div class="tabs">${[['transit', 'В пути'], ['nottn', 'Без ТТН'], ['all', 'Все']].map(([k, t]) => `<button class="btn ${TR_FILTER === k ? 'on' : ''}" onclick="TR_FILTER='${k}';router()">${t}</button>`).join('')}</div>
    ${table('trs', [
      { k: 'number', t: '№', f: (t) => `<a href="#/transfers/${t.id}">${esc(t.number)}</a>` }, { k: 'date', t: 'Отправлено', f: (t) => fmtD(t.date) },
      { k: 'from_name', t: 'Откуда' }, { k: 'to_name', t: 'Куда' },
      { k: 'status', t: 'Статус', v: (t) => t.status_label, f: (t) => pill(t.status_label, TR_PILL[t.status]) + (t.status === 'transit' && t.days_in_transit > 7 ? ` <span class="neg small">${t.days_in_transit} дн.</span>` : '') },
      { k: 'received_date', t: 'Принято', f: (t) => fmtD(t.received_date) }, { k: 'total_qty', t: 'Кол-во', num: true },
      { k: 'delivery_cost', t: 'Доставка', num: true, sum: true, money: true, f: (t) => t.delivery_cost ? money(t.delivery_cost) : '—' },
      { k: 'ttn_no', t: 'ТТН', f: (t) => t.ttn_missing ? '<span class="neg small">нет</span>' : `${esc(t.ttn_no)} от ${fmtD(t.ttn_date)}` },
      { k: 'order_number', t: 'Заявка', f: (t) => t.order_id ? `<a href="#/orders/${t.order_id}">${esc(t.order_number)}</a>` : '—' }, { k: 'comment', t: 'Комментарий' }],
      all.filter(f[TR_FILTER]), { href: (t) => `#/transfers/${t.id}`, file: 'peremescheniya', rowCls: (t) => t.status === 'transit' && t.days_in_transit > 7 ? 'orange' : '', empty: 'Перемещений нет' })}
    <div class="card small muted">При создании товар списывается со склада-отправителя и виден на складе-получателе как «В пути» (входит в прогноз). После приёмки товар в наличии на складе-получателе и автоматически резервируется под заявки этого склада. Стоимость доставки попадает в «Расходы».</div>`);
});
R('/transfers/(new|\\d+)', async (id) => {
  const isNew = id === 'new';
  const t = isNew ? { date: today(), status: 'transit', lines: [], from_wh: S.meta.warehouses[0]?.id, to_wh: S.meta.warehouses[1]?.id, history: [] } : await GET('/api/transfers/' + id);
  const orders = await GET('/api/orders');
  ED = { kind: 'tr', id: isNew ? null : t.id, status: t.status, lines: t.lines.map((l) => ({ ...l })) };
  const lock = t.status !== 'transit' ? 'disabled' : '';
  mount(`<div class="editor"><div class="row"><h1>${isNew ? 'Новое перемещение' : 'Перемещение ' + esc(t.number)}</h1>${isNew ? '' : pill(t.status_label, TR_PILL[t.status])}
      <span class="spacer"></span><a class="btn" href="#/transfers">← К списку</a></div>
    <form id="trF" class="card" onsubmit="event.preventDefault();trSave()"><div class="form-grid">
      <label>Номер<input name="number" value="${esc(t.number || '')}" placeholder="автоматически (${esc(S.meta.settings.transfer_prefix)}0001)" ${isNew ? '' : 'disabled'}></label>
      <label>Дата отправки<input type="date" name="date" value="${esc(t.date)}" required ${lock}></label>
      <label>Склад-отправитель<select name="from_wh" ${lock} onchange="ED.from=this.value">${options(S.meta.warehouses, t.from_wh)}</select></label>
      <label>Склад-получатель<select name="to_wh" ${lock}>${options(S.meta.warehouses, t.to_wh)}</select></label>
      <label>Стоимость доставки, ₸<input name="delivery_cost" inputmode="decimal" value="${esc(t.delivery_cost || '')}"></label>
      ${pairInputs('ttn', 'ТТН', t)}
      <label class="wide">Заявка (к ней отнесётся стоимость доставки)<select name="order_id">${options(orders.filter((o) => o.active || o.id === t.order_id), t.order_id, { empty: '— общие расходы —', label: (o) => `${o.number} · ${o.customer}` })}</select></label>
      <label class="wide">Комментарий<input name="comment" value="${esc(t.comment || '')}"></label></div>
      <h3>Позиции</h3><div class="tbl-wrap"><table><thead><tr><th>Позиция</th><th>Отправлено</th><th></th>${t.status === 'received' ? '<th class="num">Принято</th>' : ''}${t.status === 'transit' && !isNew ? '<th class="num">В наличии у отправителя</th>' : ''}<th></th></tr></thead><tbody id="trLines"></tbody></table></div>
      ${t.status === 'transit' ? '<div class="row" style="margin-top:10px"><button type="button" class="btn" onclick="ED.lines.push({product_id:\'\',qty:\'\'});trRender()">+ Строка</button></div>' : ''}
      <div class="row" style="margin-top:14px">${t.status !== 'cancelled' ? `<button class="btn primary">${isNew ? 'Отправить' : 'Сохранить'}</button>` : ''}
        ${t.status === 'transit' && !isNew ? `<button type="button" class="btn primary" onclick="trReceive()">Принять</button><button type="button" class="btn danger" onclick="trCancel()">Отменить</button>` : ''}
        <span class="muted small">${t.status === 'received' ? `Принято ${fmtD(t.received_date)}. После приёмки можно менять только стоимость доставки, ТТН, заявку и комментарий.` : 'Номер и дата ТТН заполняются вместе.'}</span></div></form>
    ${historyBlock(t.history)}</div>`, () => { trRender(); if (isNew) { ED.lines.push({ product_id: '', qty: '' }); trRender(); } });
});
function trRender() {
  const prods = S.meta.products; const ro = ED.status !== 'transit';
  $('#trLines').innerHTML = ED.lines.map((l, i) => {
    const p = prods.find((x) => x.id === +l.product_id);
    return `<tr><td style="min-width:200px">${ro ? esc(p?.name || '') : `<select onchange="ED.lines[${i}].product_id=+this.value;trRender()">${options(prods, l.product_id, { empty: '— выберите —', label: (x) => `${x.name} (${x.code})` })}</select>`}</td>
      <td>${ro ? qty(l.qty) : `<input value="${esc(l.qty)}" inputmode="decimal" oninput="ED.lines[${i}].qty=this.value">`}</td><td>${p ? esc(p.unit) : ''}</td>
      ${ED.status === 'received' ? `<td class="num">${qty(l.qty_received)}</td>` : ''}
      ${ED.status === 'transit' && ED.id && l.available !== undefined ? `<td class="num">${qty(l.available)}</td>` : ''}
      <td>${ro ? '' : `<button type="button" class="btn small danger" onclick="ED.lines.splice(${i},1);trRender()">✕</button>`}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="empty">Добавьте позиции</td></tr>';
}
async function trSave() {
  const b = formData($('#trF'));
  if (ED.status === 'transit') b.lines = ED.lines.filter((l) => l.product_id && num(l.qty) > 0).map((l) => ({ product_id: l.product_id, qty: num(l.qty) }));
  const r = await run(() => ED.id ? PUT('/api/transfers/' + ED.id, b) : POST('/api/transfers', b), ED.id ? 'Перемещение сохранено' : 'Перемещение создано — товар в пути');
  S.dirty = false;
  if (r.warnings && r.warnings.length) setTimeout(() => toast(r.warnings.join(' · '), true), 400);
  if (!ED.id) location.hash = '#/transfers/' + r.id; else router();
}
function trReceive() {
  openModal(`<h2>Принять перемещение</h2><form id="trR" onsubmit="event.preventDefault();trReceiveSave()">
    <label>Дата приёмки<input type="date" name="date" value="${today()}" required></label>
    <table style="margin-top:10px"><thead><tr><th>Позиция</th><th class="num">Отправлено</th><th>Принято</th></tr></thead><tbody>
    ${ED.lines.map((l) => `<tr><td>${esc(S.meta.products.find((x) => x.id === +l.product_id)?.name || '')}</td><td class="num">${qty(l.qty)}</td><td><input name="l${l.id}" value="${esc(l.qty)}" inputmode="decimal"></td></tr>`).join('')}</tbody></table>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Принять</button></div></form>`);
}
async function trReceiveSave() {
  const f = formData($('#trR')); const lines = {};
  for (const l of ED.lines) lines[l.id] = num(f['l' + l.id]);
  const r = await run(() => POST(`/api/transfers/${ED.id}/receive`, { date: f.date, lines }), 'Перемещение принято');
  if ((r.auto_reserved || []).length) setTimeout(() => toast(`Автоматически зарезервировано под заявки: ${[...new Set(r.auto_reserved.map((x) => x.number))].join(', ')}`), 400);
  router();
}
async function trCancel() { if (!confirm('Отменить перемещение? Товар вернётся на склад-отправитель.')) return; await run(() => POST(`/api/transfers/${ED.id}/cancel`, {}), 'Перемещение отменено'); router(); }

/* ============ Дополнительные расходы ============ */
function expCols(withActions = true) {
  return [
    { k: 'date', t: 'Дата', f: (e) => fmtD(e.date) }, { k: 'type_label', t: 'Тип' },
    { k: 'amount', t: 'Сумма', num: true, sum: true, money: true, f: (e) => money(e.amount) },
    { k: 'warehouse', t: 'Склад', f: (e) => esc(e.warehouse || '—') },
    { k: 'order_number', t: 'Заявка', f: (e) => e.order_id ? `<a href="#/orders/${e.order_id}">${esc(e.order_number)}</a>` : '<span class="muted">общие</span>' },
    { k: 'doc_no', t: 'Документ', f: (e) => e.doc_no ? `${esc(e.doc_no)}${e.doc_date ? ' от ' + fmtD(e.doc_date) : ''}` : '—' },
    { k: 'comment', t: 'Комментарий' },
    { k: 'source', t: '', f: (e) => e.source === 'transfer' ? `<a class="small" href="#/transfers/${e.transfer_id}">из перемещения</a>`
      : (withActions ? `<button class="btn small" onclick="expEdit(${e.id})">Изменить</button> <button class="btn small danger" onclick="expDel(${e.id})">✕</button>` : '') },
  ];
}
R('/expenses', async () => {
  const [f, t] = periodRange(DASH_PERIOD, S.pf, S.pt);
  const d = await GET(`/api/expenses?from=${f}&to=${t}`);
  S.expenses = d.items;
  mount(`<div class="row"><h1>Дополнительные расходы</h1><span class="spacer"></span><button class="btn primary" onclick="expForm()">+ Расход</button></div>${periodPicker()}
    <div class="kpis">
      <div class="kpi"><div class="t">Расходы за период</div><div class="v">${money0(d.summary.total)}</div>
        <div class="s">по заявкам ${money0(d.summary.linked)} · общие ${money0(d.summary.general)}</div></div>
      <div class="kpi"><div class="t">По типам</div>${d.summary.by_type.map((x) => `<div class="s">${esc(x.label)}: <b>${money0(x.amount)}</b></div>`).join('') || '<div class="s muted">нет</div>'}</div>
      <div class="kpi"><div class="t">Прибыль</div><div class="s">до расходов (по закупу): <b>${money0(d.profit_calc)}</b></div>
        <div class="v ${d.profit_after < 0 ? 'neg' : ''}">${money0(d.profit_after)}</div><div class="s">после расходов</div></div></div>
    ${table('exps', expCols(), d.items, { file: 'raskhody', empty: 'Расходов за период нет' })}
    <div class="card small muted">Расходы сверх закупочной цены. «Доставка при перемещении» попадает сюда автоматически из перемещений; остальные типы вносятся вручную. Расход, привязанный к заявке, уменьшает её плановую прибыль.</div>`);
});
async function expForm(id, pre) {
  const e = id ? S.expenses.find((x) => x.id === id) : { date: today(), type: 'delivery_contractor', ...(pre || {}) };
  const orders = await GET('/api/orders');
  openModal(`<h2>${id ? 'Расход' : 'Новый расход'}</h2><form id="expF" onsubmit="event.preventDefault();expSave(${id || 'null'})"><div class="form-grid">
    <label>Дата<input type="date" name="date" value="${esc(e.date)}" required></label>
    <label>Тип<select name="type">${S.meta.expense_manual.map((k) => `<option value="${k}" ${e.type === k ? 'selected' : ''}>${esc(S.meta.expense_types[k])}</option>`).join('')}</select></label>
    <label>Сумма, ₸<input name="amount" inputmode="decimal" value="${esc(e.amount || '')}" required></label>
    <label>Склад<select name="warehouse_id">${options(S.meta.warehouses, e.warehouse_id, { empty: '—' })}</select></label>
    <label class="wide">Заявка<select name="order_id">${options(orders, e.order_id, { empty: '— общие расходы периода —', label: (o) => `${o.number} · ${o.customer}` })}</select></label>
    <label>Документ-основание №<input name="doc_no" value="${esc(e.doc_no || '')}"></label><label>Дата документа<input type="date" name="doc_date" value="${esc(e.doc_date || '')}"></label>
    <label class="wide">Комментарий (для «Прочих» обязателен)<input name="comment" value="${esc(e.comment || '')}"></label></div>
    <div class="modal-actions"><button type="button" class="btn" onclick="closeModal()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`);
}
function expEdit(id) { if (!S.expenses) return; expForm(id); }
async function expSave(id) { const b = formData($('#expF')); b.amount = num(b.amount); await run(() => id ? PUT('/api/expenses/' + id, b) : POST('/api/expenses', b), 'Расход сохранён'); closeModal(); router(); }
async function expDel(id) { if (!confirm('Удалить расход?')) return; await run(() => DEL('/api/expenses/' + id), 'Удалено'); router(); }

start();
