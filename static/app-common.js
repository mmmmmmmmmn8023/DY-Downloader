// app-common.js - 通用工具：转义、格式化、token、fetch 包装、toast、确认弹窗

// ==================== 基础工具 ====================
function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function escapeAttr(s) { return escapeHtml(s); }
// 外部链接 URL 白名单：只允许 http(s)，拦截 javascript: / data: 等危险协议进入 href 属性
function safeHttpUrl(u) {
  var s = String(u == null ? '' : u).trim();
  return /^https?:\/\//i.test(s) ? s : '';
}

// ==================== 分页（与 BLBLD 一致的翻页控件） ====================
function renderPagination(current, total, loadFunc) {
  if (total <= 1) return "";
  let html = `<div class="pagination">`;
  html += `<button class="page-btn" onclick="${loadFunc}(${current - 1})" ${current <= 1 ? "disabled" : ""}>‹ 上一页</button>`;
  const pages = getPageNumbers(current, total);
  for (const p of pages) {
    if (p === "...") {
      html += `<span class="page-ellipsis">···</span>`;
    } else if (p === current) {
      html += `<button class="page-btn active">${p}</button>`;
    } else {
      html += `<button class="page-btn" onclick="${loadFunc}(${p})">${p}</button>`;
    }
  }
  html += `<button class="page-btn" onclick="${loadFunc}(${current + 1})" ${current >= total ? "disabled" : ""}>下一页 ›</button>`;
  html += `<span class="page-info">共 ${total} 页</span>`;
  html += `</div>`;
  return html;
}

function getPageNumbers(current, total) {
  if (total <= 7) {
    return Array.from({length: total}, (_, i) => i + 1);
  }
  if (current <= 4) {
    return [1, 2, 3, 4, 5, "...", total];
  }
  if (current >= total - 3) {
    return [1, "...", total - 4, total - 3, total - 2, total - 1, total];
  }
  return [1, "...", current - 1, current, current + 1, "...", total];
}
// 内联 onclick 里的字符串参数：用 JSON 字符串再转义 HTML 属性引号
function fmtDuration(sec) {
  sec = Math.round(Number(sec) || 0);
  if (sec <= 0) return '';
  var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h > 0) return h + ':' + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
  return m + ':' + String(s).padStart(2, '0');
}
function fmtDate(ts) {
  ts = Number(ts) || 0;
  if (!ts) return '';
  var d = new Date(ts * 1000);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}
function fmtDateTime(ts) {
  ts = Number(ts) || 0;
  if (!ts) return '';
  var d = new Date(ts * 1000);
  return fmtDate(ts) + ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
}
function _normalizeThumbUrl(url) {
  var raw = String(url == null ? '' : url).trim();
  if (!raw) return '';
  if (/^\/\//.test(raw)) return 'https:' + raw;
  if (/^http:\/\//i.test(raw)) return raw.replace(/^http:\/\//i, 'https://');
  if (/^https:\/\//i.test(raw)) return raw;
  return '';
}

function thumbProxyUrl(url) {
  return '/api/thumbnail?url=' + encodeURIComponent(url || '');
}

function _isSignedDouyinUrl(u) {
  return /[?&](?:x-signature|x-expires)=/i.test(String(u.search || ''));
}

// 图片/缩略图：抖音 CDN 常规图优先直连（签名缩略图/裁切图已是小图）；
// 头像路径按需改成 100x100 缩略；其他域名或失败时回退 /api/thumbnail。
function thumbUrl(url) {
  var raw = _normalizeThumbUrl(url);
  if (!raw) return '';
  try {
    var u = new URL(raw);
    var host = String(u.hostname || '').toLowerCase();
    if (host === 'douyinpic.com' || host.endsWith('.douyinpic.com')) {
      if (u.pathname.indexOf('/aweme-avatar/') >= 0 && !_isSignedDouyinUrl(u)) {
        u.pathname = u.pathname.replace(/^\/aweme\/\d+x\d+\/aweme-avatar\//,
                                         '/aweme/100x100/aweme-avatar/');
      }
      return u.toString();
    }
    return thumbProxyUrl(raw);
  } catch (e) {
    return thumbProxyUrl(raw);
  }
}

// 头像专用：走本地 /api/thumbnail 的 avatar 小缓存（30MB/7天 WebP）；
// 仅头像类使用；搜索候选/封面/多图/预览不走这里。
function avatarImageUrl(url, width) {
  var raw = _normalizeThumbUrl(url);
  if (!raw) return '';
  try {
    var u = new URL(raw);
    var host = String(u.hostname || '').toLowerCase();
    if (host === 'douyinpic.com' || host.endsWith('.douyinpic.com')) {
      if (u.pathname.indexOf('/aweme-avatar/') >= 0 && !_isSignedDouyinUrl(u)) {
        u.pathname = u.pathname.replace(/^\/aweme\/\d+x\d+\/aweme-avatar\//,
                                         '/aweme/100x100/aweme-avatar/');
      }
      raw = u.toString();
      var w = Number(width) || 160;
      if ([64, 100, 160, 320].indexOf(w) < 0) w = 160;
      return '/api/thumbnail?url=' + encodeURIComponent(raw) +
             '&w=' + w + '&avatar=1&v=2';
    }
    return thumbUrl(raw);
  } catch (e) {
    return '/api/thumbnail?url=' + encodeURIComponent(raw) + '&avatar=1&v=2';
  }
}

// 直连 CDN 的图片加载失败后先回退一次代理；代理也失败再按原视觉兜底。
function thumbError(img, mode) {
  if (!img) return;
  if (img.getAttribute('data-thumb-proxy-tried') !== '1') {
    var src = img.currentSrc || img.getAttribute('src') || '';
    if (/[.-]douyinpic\.com\//i.test(src) && src.indexOf('/api/thumbnail') < 0) {
      img.setAttribute('data-thumb-proxy-tried', '1');
      img.src = thumbProxyUrl(src);
      return;
    }
  }
  if (mode === 'avatar') {
    var p = img.nextElementSibling;
    if (p) { img.style.display = 'none'; p.style.display = 'flex'; }
    else { img.style.visibility = 'hidden'; }
  } else if (mode === 'hide') {
    img.style.display = 'none';
  } else if (mode === 'fade30') {
    img.style.opacity = '0.3';
  } else if (mode === 'fade25') {
    img.style.opacity = '0.25';
  }
}

// ==================== 登录 token（localStorage + cookie 供 <img> 代理使用）====================
var TOKEN_KEY = 'dydl_token';
function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
}
function setToken(t) {
  var tok = String(t || '');
  try { localStorage.setItem(TOKEN_KEY, tok); } catch (e) {}
  try {
    if (tok) document.cookie = TOKEN_KEY + '=' + encodeURIComponent(tok) + '; path=/; SameSite=Strict';
    else document.cookie = TOKEN_KEY + '=; path=/; max-age=0; SameSite=Strict';
  } catch (e) {}
}
function clearToken() {
  try { localStorage.removeItem(TOKEN_KEY); } catch (e) {}
  try { document.cookie = TOKEN_KEY + '=; path=/; max-age=0; SameSite=Strict'; } catch (e) {}
}

// 401 后停止所有后台轮询，避免登录门还开着时每几秒继续撞未授权接口。
// 登录成功后由 startAfterLogin 重置为 false 并重新启动。
var _dydAuthLost = false;
function stopBackgroundPolls() {
  try { if (typeof stopPolling === 'function') stopPolling(); } catch (e) {}
  try { if (typeof stopAutoPoll === 'function') stopAutoPoll(); } catch (e) {}
  try { if (typeof stopAutoStatusPolling === 'function') stopAutoStatusPolling(); } catch (e) {}
  try { if (typeof stopLivePoll === 'function') stopLivePoll(); } catch (e) {}
  try { if (typeof stopSyncLogPolling === 'function') stopSyncLogPolling(); } catch (e) {}
  try { if (typeof stopCookieWatch === 'function') stopCookieWatch(); } catch (e) {}
}

// ==================== fetch 包装：自动带 token、401 弹登录门 ====================
var _nativeFetch = window.fetch.bind(window);
window.fetch = async function (url, options) {
  var path = '';
  try { path = new URL(String(url), location.href).pathname; } catch (e) {}
  var opts = options;
  if (path.indexOf('/api/') === 0) {
    var tok = getToken();
    if (tok) {
      opts = opts || {};
      var h = new Headers(opts.headers || {});
      if (!h.has('X-Access-Token')) h.set('X-Access-Token', tok);
      opts = Object.assign({}, opts, { headers: h });
    }
  }
  var resp = await _nativeFetch(url, opts);
  // 登录态失效：清 token 并弹登录门（/api/login 自身的 401 是账号密码错误，由登录处理）
  if (resp.status === 401 && path.indexOf('/api/login') === -1 && path.indexOf('/api/me') === -1) {
    if (path.indexOf('/api/change_password') === -1) {
      clearToken();
      _dydAuthLost = true;
      try { stopBackgroundPolls(); } catch (e) {}
      try { showLogin(); } catch (e) {}
      return new Response(JSON.stringify({ error: '登录已失效，请重新登录' }), {
        status: 401, headers: { 'Content-Type': 'application/json' }
      });
    }
  }
  return resp;
};

// 统一 JSON API 调用：失败抛 Error(服务端错误文案)
async function api(path, options) {
  var opts = Object.assign({}, options || {});
  var headers = new Headers(opts.headers || {});
  if (opts.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  opts.headers = headers;
  var resp;
  try {
    resp = await window.fetch(path, opts);
  } catch (e) {
    throw new Error('网络请求失败：' + (e && e.message ? e.message : '连接异常'));
  }
  var data = {};
  var ct = (resp.headers.get('content-type') || '').toLowerCase();
  if (ct.indexOf('json') !== -1) {
    try { data = await resp.json(); } catch (e) { data = {}; }
  }
  if (!resp.ok) {
    var err = new Error(data.error || ('HTTP ' + resp.status));
    if (resp.status === 403 && data.need_cookie && typeof showCookieGate === 'function') {
      showCookieGate(data.error || '请先设置抖音 Cookie');
    }
    throw err;
  }
  return data;
}

// ==================== toast ====================
// type: ok（默认，绿）/ info（蓝）/ warn（橙）/ err（红）
function showToast(msg, type) {
  var el = document.getElementById('dlToast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'dlToast';
    el.className = 'dl-toast';
    document.body.appendChild(el);
  }
  var t = (type === 'ok' || !type) ? '' : type;
  var text = String(msg == null ? '' : msg);
  el.className = 'dl-toast' + (t ? ' ' + t : '');
  el.setAttribute('role', t === 'err' ? 'alert' : 'status');
  el.setAttribute('aria-live', t === 'err' ? 'assertive' : 'polite');
  el.setAttribute('aria-atomic', 'true');
  el.setAttribute('aria-hidden', 'false');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(el._timer);
  var dur = Math.min(9000, Math.max(4000, text.length * 90));
  el._timer = setTimeout(function () {
    el.classList.remove('show');
    el.setAttribute('aria-hidden', 'true');
  }, dur);
}

// ==================== 通用确认/提示弹窗 ====================
var _confirmResolver = null;
var _confirmReturnFocus = null;

function askConfirm(opts) {
  var o = opts || {};
  var modal = document.getElementById('confirmModal');
  if (!modal) return Promise.resolve(window.confirm(o.message || '确认操作？'));
  if (_confirmResolver) {
    var r0 = _confirmResolver;
    _confirmResolver = null;
    try { r0(false); } catch (e) {}
  }
  if (!modal.classList.contains('show')) _confirmReturnFocus = document.activeElement;
  var setText = function (id, txt) {
    var el = document.getElementById(id);
    if (el) el.textContent = txt || '';
  };
  setText('confirmTitle', o.title || '确认');
  setText('confirmMessage', o.message || '');
  var linesEl = document.getElementById('confirmLines');
  if (linesEl) {
    linesEl.innerHTML = (o.lines || []).filter(Boolean)
      .map(function (t) { return '<li>' + escapeHtml(t) + '</li>'; }).join('');
  }
  setText('confirmFoot', o.foot || '');
  var okBtn = document.getElementById('confirmOkBtn');
  if (okBtn) {
    okBtn.textContent = o.okText || '确定';
    okBtn.classList.toggle('danger', !!o.danger);
  }
  var cancelBtn = document.getElementById('confirmCancelBtn');
  if (cancelBtn) {
    cancelBtn.style.display = o.hideCancel ? 'none' : '';
  }
  modal.classList.add('show');
  // 必须在弹窗显示后再聚焦；隐藏元素无法获得焦点
  if (o.hideCancel) {
    if (okBtn) { try { okBtn.focus(); } catch (e) {} }
  } else if (cancelBtn) {
    try { cancelBtn.focus(); } catch (e) {}
  }
  return new Promise(function (resolve) { _confirmResolver = resolve; });
}

function resolveConfirm(ok) {
  var modal = document.getElementById('confirmModal');
  if (modal) modal.classList.remove('show');
  var cancelBtn = document.getElementById('confirmCancelBtn');
  if (cancelBtn) cancelBtn.style.display = '';
  var back = _confirmReturnFocus;
  _confirmReturnFocus = null;
  var r = _confirmResolver;
  _confirmResolver = null;
  if (back && back.isConnected && typeof back.focus === 'function') {
    try { back.focus(); } catch (e) {}
  }
  if (r) { try { r(!!ok); } catch (e) {} }
}

// 单按钮提示弹窗（隐藏取消按钮）；用法与 askConfirm 相同，可传字符串或选项对象
function askNotice(opts) {
  var o = (opts && typeof opts === 'object')
    ? Object.assign({}, opts)
    : { message: String(opts == null ? '' : opts) };
  o.hideCancel = true;
  o.okText = o.okText || '知道了';
  return askConfirm(o);
}

// ==================== 设置弹窗未保存状态标记 ====================
// 未保存状态仅作内部标记（供「立即检查」等逻辑判断），不弹窗拦截关闭，按钮文字固定为「保存设置」。
var _settingsDirtyState = {};
function _saveBtnOfModal(modalId) {
  var m = document.getElementById(modalId);
  return m ? m.querySelector('.modal-actions .btn-primary') : null;
}
function markSettingsDirty(modalId) {
  _settingsDirtyState[modalId] = true;
}
function clearSettingsDirty(modalId) {
  delete _settingsDirtyState[modalId];
  var btn = _saveBtnOfModal(modalId);
  if (btn) {
    if (btn.textContent !== '保存中…' && btn.textContent !== '保存中...') btn.textContent = '保存设置';
    btn.title = '';
  }
}
function isSettingsDirty(modalId) { return !!_settingsDirtyState[modalId]; }
(function bindSettingsDirtyTrackers() {
  ['dlModal', 'autoModal', 'syncModal', 'liveModal'].forEach(function (id) {
    var m = document.getElementById(id);
    if (!m) return;
    m.addEventListener('input', function (e) {
      if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA')) markSettingsDirty(id);
    });
    m.addEventListener('change', function (e) {
      if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA')) markSettingsDirty(id);
    });
  });
})();
