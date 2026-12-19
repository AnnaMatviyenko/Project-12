'use strict';
/* Установка как приложения (Windows, macOS, Android, iPhone/iPad) и работа без интернета. */
(function () {
  const standalone = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const ua = navigator.userAgent;
  const isIOS = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const isAndroid = /Android/.test(ua);
  const isMac = /Macintosh/.test(ua) && !isIOS;
  const isSafari = /Safari/.test(ua) && !/Chrome|CriOS|Edg|FxiOS|Firefox|OPR/.test(ua);
  let deferred = null;

  if ('serviceWorker' in navigator && location.protocol !== 'file:') {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('sw.js').then(() => navigator.serviceWorker.ready).then((reg) => {
        const send = () => {
          const urls = performance.getEntriesByType('resource').map((e) => e.name).concat([location.href]);
          if (reg.active) reg.active.postMessage({ type: 'cache-urls', urls });
        };
        send(); setTimeout(send, 15000); setTimeout(send, 45000);
      }).catch(() => {});
    });
  }
  // просим браузер не удалять данные (важно для iPhone и версии с данными в браузере)
  if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});

  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); deferred = e; show(); });
  window.addEventListener('appinstalled', () => { deferred = null; hide(); });

  function steps() {
    if (isIOS) return ['Откройте этот сайт в <b>Safari</b>.',
      'Нажмите кнопку <b>«Поделиться»</b> <span style="font-size:18px">⎋</span> внизу (на iPad — вверху).',
      'Выберите <b>«На экран „Домой“»</b> и нажмите <b>«Добавить»</b>.',
      'Запускайте приложение значком «Продажи» на экране.'];
    if (isAndroid) return ['Откройте сайт в <b>Chrome</b>.', 'Меню <b>⋮</b> → <b>«Установить приложение»</b> (или «Добавить на главный экран»).', 'Значок «Продажи» появится среди приложений.'];
    if (isMac && isSafari) return ['В Safari: меню <b>«Файл» → «Добавить в Dock»</b> (macOS Sonoma и новее).', 'Или откройте сайт в Chrome / Edge и нажмите значок установки ⊕ справа в адресной строке.'];
    return ['Откройте сайт в <b>Chrome</b> или <b>Microsoft Edge</b>.', 'Нажмите значок установки <b>⊕</b> справа в адресной строке (или меню → «Установить приложение» / «Приложения → Установить этот сайт как приложение»).',
      'Приложение появится в меню «Пуск» (Windows) или в Launchpad / Dock (Mac) и откроется в отдельном окне.'];
  }
  function help() {
    const box = document.createElement('div');
    box.className = 'modal'; box.id = 'pwaHelp';
    box.innerHTML = `<div class="modal-box" style="max-width:460px"><h2 style="margin-top:0">Установить приложение</h2>
      <ol style="padding-left:20px;line-height:1.6">${steps().map((s) => `<li>${s}</li>`).join('')}</ol>
      <p class="muted small">Приложение работает и без интернета. Данные хранятся на этом устройстве — сделайте «Копию» перед сменой устройства.</p>
      <div class="modal-actions"><button class="btn primary" id="pwaHelpOk">Понятно</button></div></div>`;
    document.body.appendChild(box);
    const close = () => box.remove();
    box.addEventListener('mousedown', (e) => { if (e.target === box) close(); });
    box.querySelector('#pwaHelpOk').onclick = close;
  }
  async function install() {
    if (deferred) { deferred.prompt(); const r = await deferred.userChoice; deferred = null; if (r.outcome === 'accepted') hide(); return; }
    help();
  }
  function buttons() { return document.querySelectorAll('.pwa-install'); }
  function hide() { buttons().forEach((b) => b.classList.add('hidden')); }
  function show() { if (!standalone) buttons().forEach((b) => b.classList.remove('hidden')); }

  document.addEventListener('DOMContentLoaded', () => {
    const mk = (cls, text) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'btn pwa-install ' + cls; b.textContent = text; b.onclick = install; return b; };
    const login = document.querySelector('#loginForm');
    if (login) login.appendChild(mk('pwa-login', '📲 Установить как приложение'));
    const top = document.querySelector('#exportAll');
    if (top) top.insertAdjacentElement('afterend', mk('small pwa-top', '📲 Приложение'));
    if (standalone) hide(); else show();
  });
})();
