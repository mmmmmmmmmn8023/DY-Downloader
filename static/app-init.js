// app-init.js - 启动初始化、弹窗状态、Esc/返回键、登录后加载

// ==================== Esc 关闭弹窗 ====================
document.addEventListener('keydown', function (e) {
  if (e.key !== 'Escape' && e.key !== 'Esc') return;
  var ae = document.activeElement;
  if (ae && ae.id === 'historySearchInput' && ae.value) {
    e.preventDefault();
    clearHistorySearch();
    return;
  }
  var closers = [
    ['confirmModal', function () { resolveConfirm(false); }],
    ['accountModal', closeAccountModal],
    ['dlModal', closeDlModal],
    ['autoModal', closeAutoModal],
    ['syncModal', closeSyncModal],
    ['liveModal', closeLiveModal],
    ['dlAllScopeModal', closeDlAllScope],
    ['historyView', closeHistoryView]
  ];
  for (var i = 0; i < closers.length; i++) {
    var el = document.getElementById(closers[i][0]);
    if (!el) continue;
    var open = closers[i][0] === 'historyView'
      ? !el.classList.contains('hidden')
      : el.classList.contains('show');
    if (open) { closers[i][1](); break; }
  }
  closeNavSettings();
});

// 点击导航设置菜单外部时收起
document.addEventListener('click', function (e) {
  var ns = document.getElementById('navSettings');
  if (ns && !ns.contains(e.target)) closeNavSettings();
});

// ==================== 弹窗开合：锁背景滚动 / 登录态样式 ====================
(function watchModalState() {
  function sync() {
    var modalOpen = !!document.querySelector('.modal-overlay.show');
    var hv = document.getElementById('historyView');
    var historyOpen = !!hv && !hv.classList.contains('hidden');
    document.body.classList.toggle('modal-open', modalOpen || historyOpen);
    var login = document.getElementById('loginOverlay');
    document.body.classList.toggle('logged-out', !!(login && login.classList.contains('show')));
  }
  var obs = new MutationObserver(sync);
  document.querySelectorAll('.modal-overlay').forEach(function (el) {
    obs.observe(el, { attributes: true, attributeFilter: ['class'] });
  });
  var hv = document.getElementById('historyView');
  if (hv) obs.observe(hv, { attributes: true, attributeFilter: ['class', 'style'] });
  sync();
})();

// ==================== 手机系统返回键 / 浏览器后退：关弹窗而不是退出网页 ====================
(function handleBackButton() {
  function closers() {
    return [
      ['confirmModal', function () { resolveConfirm(false); }, 'modal'],
      ['accountModal', closeAccountModal, 'modal'],
      ['dlModal', closeDlModal, 'modal'],
      ['autoModal', closeAutoModal, 'modal'],
      ['syncModal', closeSyncModal, 'modal'],
      ['liveModal', closeLiveModal, 'modal'],
      ['dlAllScopeModal', closeDlAllScope, 'modal'],
      ['historyView', closeHistoryView, 'history'],
      ['imgPreview', closeImagePreview, 'modal'],
      ['videoPreview', closeVideoPreview, 'modal'],
      ['selfView', closeSelfView, 'history']
    ];
  }
  function isOpen(el, kind) {
    if (!el) return false;
    if (kind === 'history') return !el.classList.contains('hidden') && getComputedStyle(el).display !== 'none';
    return el.classList.contains('show');
  }
  var openedAt = new Map();
  function openList() {
    var now = Date.now();
    var opened = [];
    closers().forEach(function (c) {
      var el = document.getElementById(c[0]);
      var open = isOpen(el, c[2]);
      if (open) {
        if (!openedAt.has(c[0])) openedAt.set(c[0], now);
        opened.push([c[0], c[1], openedAt.get(c[0])]);
      } else if (openedAt.has(c[0])) {
        openedAt.delete(c[0]);
      }
    });
    opened.sort(function (a, b) { return a[2] - b[2]; });
    return opened;
  }
  var guardDepth = 0;
  var selfPopping = false;
  function syncGuard() {
    var want = openList().length;
    if (want > guardDepth) {
      for (var k = guardDepth; k < want; k++) {
        try { history.pushState({ __modalGuard: 1 }, ''); } catch (e) {}
        guardDepth++;
      }
    } else if (want < guardDepth) {
      var drop = guardDepth - want;
      guardDepth = want;
      selfPopping = true;
      try { history.go(-drop); } catch (e) { selfPopping = false; }
    }
  }
  window.addEventListener('popstate', function () {
    if (selfPopping) { selfPopping = false; return; }
    var opened = openList();
    if (!opened.length) return;
    var top = opened[opened.length - 1];
    guardDepth = Math.max(0, guardDepth - 1);
    try { top[1](); } catch (err) {}
    if (openList().length > guardDepth) {
      try { history.pushState({ __modalGuard: 1 }, ''); } catch (err) {}
      guardDepth++;
    }
  });
  var obs = new MutationObserver(syncGuard);
  document.querySelectorAll('.modal-overlay').forEach(function (el) {
    obs.observe(el, { attributes: true, attributeFilter: ['class'] });
  });
  var hv = document.getElementById('historyView');
  if (hv) obs.observe(hv, { attributes: true, attributeFilter: ['class', 'style'] });
  var ip = document.getElementById('imgPreview');
  if (ip) obs.observe(ip, { attributes: true, attributeFilter: ['class'] });
  var vp = document.getElementById('videoPreview');
  if (vp) obs.observe(vp, { attributes: true, attributeFilter: ['class'] });
  var sv = document.getElementById('selfView');
  if (sv) obs.observe(sv, { attributes: true, attributeFilter: ['class'] });
  syncGuard();
})();

// ==================== 登录后初始化 ====================
async function startAfterLogin() {
  _dydAuthLost = false;
  hideLogin();
  try {
    var me = await api('/api/me');
    if (me && me.user) authUser = me.user;
  } catch (e) {}
  if (typeof updateSelfChip === 'function') updateSelfChip();
  if (typeof ensureCookieGate === 'function') {
    var cookieOk = false;
    try { cookieOk = await ensureCookieGate(); } catch (e) { cookieOk = false; }
    if (!cookieOk) return;
  }
  if (typeof syncDownloadTarget === 'function') {
    try { await syncDownloadTarget(); } catch (e) {}
  }
  await refreshDownloadedIndex();
  try { await refreshCookieStatus(); } catch (e) {}
  if (typeof startCookieWatch === 'function') startCookieWatch();
  try { loadFavUps(); } catch (e) {}
  try { await loadAutoStatusForUi(true); } catch (e) {}
  if (typeof startAutoStatusPolling === 'function') startAutoStatusPolling();
  if (typeof startLivePoll === 'function') startLivePoll();
  initDownloadPanelPref();
  renderDownloadPanel();
  startPolling();
  if (parsedItems.length) renderCurrentItems();
}

// ==================== 启动 ====================
(function boot() {
  var bootTok = getToken();
  if (bootTok) setToken(bootTok);
  checkSession().then(function (ok) {
    if (ok) startAfterLogin();
  });
})();
