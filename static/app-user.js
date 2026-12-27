// app-user.js - 抖音 Cookie 设置、常用作者收藏、用户主页模式

// ==================== 全局状态（用户主页模式）====================
var currentUser = null;       // 用户主页模式下的作者对象
var userMode = false;         // 当前是否为用户主页模式
var userCursor = 0;           // 下一页 cursor
var userHasMore = false;      // 是否还有更多作品
var userLoading = false;      // 是否正在加载作品
var userLoadSeq = 0;          // 作品加载请求序号（防过期响应）
var userPage = 1;             // 当前作者页码（B站式翻页）
var userTotal = 0;            // 作者作品总数（用于计算总页数）
var userTotalPages = 1;       // 作者作品总页数
var userPerPage = 12;         // 每页 12 条（与 BLBLD 的 videoPerPage 一致）
var userPageCache = {};       // 页码 -> 已加载的规范化作品数组
var currentAuthor = null;     // 普通解析模式下记录作者信息（用于收藏/监控）
var favUps = [];
var FAV_UPS_KEY = 'dydl_fav_ups';
var FAV_UPS_LIMIT = 100;
var FAV_SEED_KEY = 'dydl_fav_seed_v1';
var FAV_SEED_URL = '/static/fav-seed.json?v=1';
var _favSeedBusy = false;

// ==================== 工具 ====================
function _numOrNull(v) {
  if (v === undefined || v === null || v === '') return null;
  var n = Number(v);
  return isFinite(n) ? n : null;
}

function fmtCount(n) {
  n = Number(n);
  if (!isFinite(n)) return '-';
  if (n >= 100000000) return (n / 100000000).toFixed(2).replace(/\.?0+$/, '') + '亿';
  if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, '') + '万';
  return String(Math.round(n));
}

function isUserInput(text) {
  var t = String(text || '').trim();
  if (!t) return false;
  if (/douyin\.com\/user\//i.test(t) || /iesdouyin\.com\/share\/user\//i.test(t) || /\/share\/user\//i.test(t)) return true;
  if (t.indexOf('MS4wLjAB') === 0 && !/\s/.test(t) && t.indexOf('http') !== 0) return true;
  return false;
}

function normalizeUser(u) {
  u = u || {};
  return {
    sec_uid: String(u.sec_uid || ''),
    uid: String(u.uid || ''),
    unique_id: String(u.unique_id || ''),
    nickname: String(u.nickname || ''),
    avatar: String(u.avatar || ''),
    signature: String(u.signature || ''),
    aweme_count: _numOrNull(u.aweme_count),
    following_count: _numOrNull(u.following_count),
    follower_count: _numOrNull(u.follower_count),
    total_favorited: _numOrNull(u.total_favorited),
    live_status: u.live_status || 0,
    room_id: String(u.room_id || '')
  };
}

// ==================== 当前作者信息（收藏 / 监控共用）====================
function getCurrentAuthorInfo() {
  if (userMode && currentUser && currentUser.sec_uid) {
    return {
      sec_uid: String(currentUser.sec_uid),
      uid: currentUser.uid || '',
      nickname: currentUser.nickname || '',
      avatar: currentUser.avatar || ''
    };
  }
  if (currentAuthor && currentAuthor.sec_uid) {
    return {
      sec_uid: String(currentAuthor.sec_uid),
      uid: currentAuthor.author_uid || '',
      nickname: currentAuthor.author || '',
      avatar: currentAuthor.avatar || ''
    };
  }
  return null;
}

function resetUserPageState() {
  userPage = 1;
  userTotal = 0;
  userTotalPages = 1;
  userPageCache = {};
  userCursor = 0;
  userHasMore = false;
  userLoading = false;
}

function updateUserActionButtons() {
  var info = getCurrentAuthorInfo();
  var favBtn = document.getElementById('favUpBtn');
  if (favBtn) {
    var has = !!(info && info.sec_uid);
    favBtn.disabled = !has;
    var isFav = has && favUps.some(function (u) { return String(u.sec_uid) === String(info.sec_uid); });
    favBtn.classList.toggle('added', isFav);
    favBtn.innerHTML = '<svg class="i"><use href="#ic-star"/></svg>' + (isFav ? '已收藏' : '收藏当前');
  }
  if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
}

// ==================== 抖音 Cookie ====================
var _cookieVerifyBusy = false;
var _cookieGateBusy = false;

function showCookieGate(msg) {
  var gate = document.getElementById('cookieGate');
  if (!gate) return;
  var desc = document.getElementById('cookieGateDesc');
  if (desc) {
    desc.textContent = msg || 'DYD 所有功能都需要抖音 Cookie。请复制浏览器中的完整 Cookie 粘贴到下方，保存并验证后即可使用。';
  }
  gate.classList.remove('hidden');
  document.body.classList.add('cookie-gated');
  var chip = document.getElementById('selfChip');
  if (chip) chip.classList.add('hidden');
  var st = document.getElementById('cookieGateStatus');
  if (st && !_cookieGateBusy && (!st.textContent || st.textContent.indexOf('正在读取') === 0)) {
    st.textContent = '请粘贴抖音 Cookie 后点击「保存并验证」';
  }
  setTimeout(function () {
    var inp = document.getElementById('gateCookieInput');
    if (inp && !inp.value) {
      try { inp.focus(); } catch (e) {}
    }
  }, 60);
}

function hideCookieGate() {
  var gate = document.getElementById('cookieGate');
  if (gate) gate.classList.add('hidden');
  document.body.classList.remove('cookie-gated');
  var inp = document.getElementById('gateCookieInput');
  if (inp) inp.value = '';
  if (typeof renderSelfChip === 'function') renderSelfChip();
}

async function ensureCookieGate() {
  try {
    var info = await api('/api/cookie');
    var has = !!(info && info.has_cookie);
    if (!has) {
      showCookieGate('DYD 所有功能都需要抖音 Cookie，当前未设置 Cookie。请粘贴浏览器中的完整 Cookie 并保存验证。');
      var st0 = document.getElementById('cookieGateStatus');
      if (st0) st0.textContent = '请粘贴抖音 Cookie 后点击「保存并验证」';
      return false;
    }
    var st = document.getElementById('cookieGateStatus');
    if (st) st.textContent = '正在验证 Cookie…';
    var res = await api('/api/cookie/check', { method: 'POST', body: JSON.stringify({}) });
    if (res && res.valid) {
      hideCookieGate();
      setCookieNavState(true, 'Cookie 有效');
      if (typeof loadSelfProfile === 'function') {
        try { loadSelfProfile(false); } catch (e) {}
      }
      return true;
    }
    var msg = (res && res.message) ? String(res.message) : 'Cookie 无效或已过期';
    showCookieGate('已保存的 Cookie 不可用：' + msg + '。请重新粘贴有效的抖音 Cookie。');
    if (st) st.textContent = 'Cookie 不可用：' + msg;
    return false;
  } catch (e) {
    var msg2 = (e && e.message) || 'Cookie 校验失败';
    showCookieGate('Cookie 校验失败：' + msg2 + '。请检查网络后重试或重新粘贴 Cookie。');
    var st2 = document.getElementById('cookieGateStatus');
    if (st2) st2.textContent = '校验失败：' + msg2;
    return false;
  }
}

async function gateSaveAndVerify() {
  if (_cookieGateBusy) return;
  var input = document.getElementById('gateCookieInput');
  var val = input ? input.value.trim() : '';
  var st = document.getElementById('cookieGateStatus');
  if (!val) {
    if (st) st.textContent = '请先粘贴抖音 Cookie';
    return;
  }
  var btn = document.getElementById('cookieGateSaveBtn');
  var retryBtn = document.getElementById('cookieGateRetryBtn');
  _cookieGateBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = '保存并验证中…'; }
  if (retryBtn) retryBtn.disabled = true;
  try {
    if (st) st.textContent = '正在保存 Cookie…';
    var d = await api('/api/cookie', { method: 'POST', body: JSON.stringify({ cookie: val }) });
    if (d && d.ok === false) throw new Error(d.error || '保存失败');
    if (input) input.value = '';
    if (st) st.textContent = 'Cookie 已保存，正在验证登录状态…';
    var r = await api('/api/cookie/check', { method: 'POST', body: JSON.stringify({}) });
    if (!r || !r.valid) throw new Error((r && r.message) || 'Cookie 无效或已过期');
    if (st) st.textContent = (r.message || 'Cookie 有效') + '，正在进入…';
    showToast('Cookie 有效，正在进入…');
    setTimeout(function () { try { location.reload(); } catch (e) {} }, 250);
  } catch (e) {
    if (st) st.textContent = '验证失败：' + ((e && e.message) || 'Cookie 无效');
    showToast((e && e.message) || 'Cookie 无效', 'err');
  } finally {
    _cookieGateBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = '保存并验证'; }
    if (retryBtn) retryBtn.disabled = false;
  }
}

async function retryCookieGateVerify() {
  if (_cookieGateBusy) return;
  var st = document.getElementById('cookieGateStatus');
  var retryBtn = document.getElementById('cookieGateRetryBtn');
  var saveBtn = document.getElementById('cookieGateSaveBtn');
  _cookieGateBusy = true;
  if (retryBtn) retryBtn.disabled = true;
  if (saveBtn) saveBtn.disabled = true;
  try {
    if (st) st.textContent = '正在重新验证 Cookie…';
    var r = await api('/api/cookie/check', { method: 'POST', body: JSON.stringify({}) });
    if (r && r.valid) {
      if (st) st.textContent = (r.message || 'Cookie 有效') + '，正在进入…';
      showToast('Cookie 有效，正在进入…');
      setTimeout(function () { try { location.reload(); } catch (e) {} }, 250);
    } else {
      var msg = (r && r.message) || 'Cookie 无效或已过期';
      if (st) st.textContent = 'Cookie 不可用：' + msg;
    }
  } catch (e) {
    if (st) st.textContent = '验证失败：' + ((e && e.message) || '未知错误');
  } finally {
    _cookieGateBusy = false;
    if (retryBtn) retryBtn.disabled = false;
    if (saveBtn) saveBtn.disabled = false;
  }
}

function setCookieNavState(has, text) {
  var statusEl = document.getElementById('cookieStatus');
  var txt = document.getElementById('cookieStatusText');
  if (statusEl) statusEl.setAttribute('data-state', has ? 'ok' : 'empty');
  if (txt) txt.textContent = text || (has ? '已设置 Cookie' : '未设置 Cookie');
}

async function refreshCookieStatus() {
  try {
    var d = await api('/api/cookie');
    if (d && d.ok !== false) {
      var has = !!d.has_cookie;
      setCookieNavState(has, has ? '已设置 Cookie' : '未设置 Cookie');
      var st = document.getElementById('cookieVerifyStatus');
      if (st && !_cookieVerifyBusy) st.textContent = has ? '已保存 Cookie（不回显）' : '未设置 Cookie';
      if (typeof onCookieStatusRefreshed === 'function') onCookieStatusRefreshed(has);
    }
  } catch (e) {
    // 接口未就绪或网络异常时不打断页面
  }
}

async function saveCookie() {
  var input = document.getElementById('cookieInput');
  var val = input ? input.value.trim() : '';
  if (!val) { showToast('请先粘贴抖音 Cookie（或用「清除」按钮移除）', 'warn'); return; }
  var st = document.getElementById('cookieVerifyStatus');
  var btn = document.querySelector('#cookieBlock .btn-primary');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  try {
    if (st) st.textContent = '保存中…';
    var d = await api('/api/cookie', { method: 'POST', body: JSON.stringify({ cookie: val }) });
    if (d && d.ok === false) throw new Error(d.error || '保存失败');
    if (input) input.value = '';
    if (st) st.textContent = '已保存 Cookie（不回显）';
    if (typeof resetSelfData === 'function') resetSelfData();
    await refreshCookieStatus();
    showToast('Cookie 已保存');
  } catch (e) {
    if (st) st.textContent = '保存失败：' + (e.message || '未知错误');
    showToast(e.message || '保存 Cookie 失败', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '保存 Cookie'; }
  }
}

async function clearCookie() {
  var ok = await askConfirm({
    title: '清除 Cookie',
    message: '确定清除已保存的抖音 Cookie 吗？',
    foot: '清除后需要登录态的功能（如自动下载）可能无法使用。',
    okText: '清除',
    danger: true
  });
  if (!ok) return;
  var st = document.getElementById('cookieVerifyStatus');
  try {
    if (st) st.textContent = '清除中…';
    var d = await api('/api/cookie', { method: 'POST', body: JSON.stringify({ cookie: '' }) });
    if (d && d.ok === false) throw new Error(d.error || '清除失败');
    var input = document.getElementById('cookieInput');
    if (input) input.value = '';
    if (st) st.textContent = '未设置 Cookie';
    if (typeof resetSelfData === 'function') resetSelfData();
    await refreshCookieStatus();
    showToast('Cookie 已清除');
    if (typeof showCookieGate === 'function') {
      showCookieGate('Cookie 已清除，请重新设置后才能继续使用。');
      var gst = document.getElementById('cookieGateStatus');
      if (gst) gst.textContent = '请粘贴抖音 Cookie 后点击「保存并验证」';
    }
  } catch (e) {
    if (st) st.textContent = '清除失败：' + (e.message || '未知错误');
    showToast(e.message || '清除 Cookie 失败', 'err');
  }
}

async function verifyCookie() {
  if (_cookieVerifyBusy) return;
  _cookieVerifyBusy = true;
  var btn = document.getElementById('cookieVerifyBtn');
  var st = document.getElementById('cookieVerifyStatus');
  var oldTxt = btn ? btn.textContent : '检测有效性';
  if (btn) { btn.disabled = true; btn.textContent = '检测中…'; }
  if (st) st.textContent = '检测中…（纯 HTTP 校验，通常 1 秒内）';
  var _verifyStart = Date.now();
  var _verifyTimer = setInterval(function () {
    if (!st) return;
    var sec = Math.max(1, Math.round((Date.now() - _verifyStart) / 1000));
    st.textContent = '检测中… 已等待 ' + sec + ' 秒（正在验证 Cookie）';
  }, 1000);
  try {
    var d = await api('/api/cookie/check', { method: 'POST', body: JSON.stringify({}) });
    if (d && d.ok === false) throw new Error(d.error || '检测失败');
    var valid = !!(d && d.valid);
    var msg = (d && d.message) ? String(d.message) : (valid ? 'Cookie 有效' : 'Cookie 无效');
    if (st) st.textContent = msg;
    showToast(msg, valid ? 'ok' : 'warn');
    if (valid && typeof loadSelfProfile === 'function') {
      try { loadSelfProfile(false); } catch (e) {}
    }
  } catch (e) {
    if (st) st.textContent = '检测失败：' + (e.message || '未知错误');
    showToast(e.message || '检测失败', 'err');
  } finally {
    clearInterval(_verifyTimer);
    _cookieVerifyBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = oldTxt || '检测有效性'; }
  }
}

// ==================== 常用作者（localStorage）====================
function readLocalFavUps() {
  try {
    var arr = JSON.parse(localStorage.getItem(FAV_UPS_KEY) || '[]');
    return Array.isArray(arr) ? arr : [];
  } catch (e) { return []; }
}

function normalizeFavUps(arr) {
  var seen = {};
  var out = [];
  (Array.isArray(arr) ? arr : []).forEach(function (u) {
    if (!u || !u.sec_uid) return;
    var sec = String(u.sec_uid).trim();
    if (!sec || seen[sec]) return;
    seen[sec] = true;
    var avatar = String(u.avatar || u.face || '');
    if (!/^https?:\/\//i.test(avatar)) avatar = '';
    out.push({
      sec_uid: sec,
      nickname: String(u.nickname || u.name || '抖音作者'),
      avatar: avatar
    });
  });
  if (out.length > FAV_UPS_LIMIT) out = out.slice(out.length - FAV_UPS_LIMIT);
  return out;
}

function persistFavUps() {
  favUps = normalizeFavUps(favUps);
  try { localStorage.setItem(FAV_UPS_KEY, JSON.stringify(favUps)); } catch (e) {}
}

function loadFavUps() {
  favUps = normalizeFavUps(readLocalFavUps());
  renderFavUps();
  updateUserActionButtons();
  seedFavUps();
}

async function seedFavUps() {
  if (_favSeedBusy) return;
  try {
    if (localStorage.getItem(FAV_SEED_KEY)) return;
  } catch (e) {
    return;
  }
  _favSeedBusy = true;
  try {
    var resp = await fetch(FAV_SEED_URL, { cache: 'no-store' });
    if (!resp.ok) return;
    var seed = await resp.json();
    if (!Array.isArray(seed) || !seed.length) return;
    // 保留用户已有收藏，把种子列表去重合并进来（已有项优先，不覆盖）
    var existing = readLocalFavUps();
    favUps = normalizeFavUps(existing.concat(seed));
    persistFavUps();
    renderFavUps();
    try { localStorage.setItem(FAV_SEED_KEY, String(Date.now())); } catch (e) {}
  } catch (e) {
    // 种子文件获取失败不标记，下次打开页面重试
  } finally {
    _favSeedBusy = false;
  }
}

function renderFavUps() {
  var box = document.getElementById('favUpList');
  if (!box) return;
  if (!favUps.length) {
    box.innerHTML = '<span class="fav-up-empty">还没有收藏的作者，搜索后点「收藏当前」即可加入</span>';
    _updateFavUpMore();
    updateUserActionButtons();
    if (typeof refreshSelfFavButtons === 'function') refreshSelfFavButtons();
    return;
  }
  box.innerHTML = favUps.map(function (u) {
    var sec = String(u.sec_uid);
    var name = u.nickname || '抖音作者';
    var init = escapeHtml(name.slice(0, 1) || '抖');
    var ph = '<span class="fav-up-avatar" style="display:' + (u.avatar ? 'none' : 'flex') +
      ';align-items:center;justify-content:center;background:#fe2c55;color:#fff;font-size:12px;">' + init + '</span>';
    var face = u.avatar
      ? '<img class="fav-up-avatar" src="' + escapeAttr(avatarImageUrl(u.avatar, 160)) + '" alt="" onerror="thumbError(this,\'avatar\')">' + ph
      : ph;
    return '<div class="fav-up-item" data-sec="' + escapeAttr(sec) + '" onclick="openUserBySecUid(this.dataset.sec)" title="' + escapeAttr(name) + '">' +
      face +
      '<span class="fav-up-name">' + escapeHtml(name) + '</span>' +
      '<span class="fav-up-del" data-sec="' + escapeAttr(sec) + '" onclick="event.stopPropagation();removeFavUp(this.dataset.sec)" title="移除">' +
        '<svg class="i"><use href="#ic-x"/></svg></span>' +
    '</div>';
  }).join('');
  _updateFavUpMore();
  updateUserActionButtons();
  if (typeof refreshSelfFavButtons === 'function') refreshSelfFavButtons();
}

function _updateFavUpMore() {
  var box = document.getElementById('favUpList');
  var moreBtn = document.getElementById('favUpMore');
  if (!box || !moreBtn) return;
  if (!favUps.length) {
    moreBtn.classList.remove('visible');
    moreBtn.textContent = '更多';
    return;
  }
  if (box.classList.contains('expanded')) {
    moreBtn.classList.add('visible');
    moreBtn.textContent = '收起';
  } else {
    var overflow = box.scrollHeight > box.clientHeight + 1;
    moreBtn.classList.toggle('visible', overflow);
    moreBtn.textContent = '更多';
  }
}

function toggleFavUpExpand() {
  var box = document.getElementById('favUpList');
  if (!box) return;
  box.classList.toggle('expanded');
  _updateFavUpMore();
}

function addFavCurrent() {
  var info = getCurrentAuthorInfo();
  if (!info || !info.sec_uid) { showToast('当前没有可收藏的作者', 'warn'); return false; }
  var sec = String(info.sec_uid);
  var existed = favUps.some(function (u) { return String(u.sec_uid) === sec; });
  var entry = addFavUpEntry(sec, info.nickname, info.avatar, existed);
  showToast(existed ? ('已置顶 · ' + entry.nickname) : ('已收藏 · ' + entry.nickname));
  return true;
}

function isFavUp(sec_uid) {
  var sec = String(sec_uid || '').trim();
  if (!sec) return false;
  return favUps.some(function (u) { return String(u.sec_uid) === sec; });
}

function addFavUpEntry(sec, nickname, avatar, existed) {
  favUps = favUps.filter(function (u) { return String(u.sec_uid) !== sec; });
  var entry = { sec_uid: sec, nickname: nickname || '抖音作者', avatar: avatar || '' };
  if (existed) favUps.unshift(entry); else favUps.push(entry);
  if (favUps.length > FAV_UPS_LIMIT) favUps = favUps.slice(favUps.length - FAV_UPS_LIMIT);
  persistFavUps();
  renderFavUps();
  return entry;
}

// 点赞/收藏列表卡片上的「收藏作者」按钮：加入常用作者，已收藏时走移除确认
function toggleFavUpAuthor(sec_uid, nickname, avatar) {
  var sec = String(sec_uid || '').trim();
  if (!sec) { showToast('当前没有可收藏的作者', 'warn'); return; }
  if (isFavUp(sec)) { removeFavUp(sec); return; }
  var entry = addFavUpEntry(sec, nickname, avatar, false);
  showToast('已收藏 · ' + entry.nickname);
}

function removeFavUp(sec_uid) {
  sec_uid = String(sec_uid || '');
  if (!sec_uid) return;
  var found = favUps.find(function (u) { return String(u.sec_uid) === sec_uid; });
  var label = found ? (found.nickname || '该作者') : '该作者';
  askConfirm({
    title: '移除常用作者',
    message: '确定从「常用作者」移除 ' + label + ' 吗？',
    foot: '不会取消自动监控，只是移出这个快捷列表。',
    okText: '移除',
    danger: true
  }).then(function (ok) {
    if (!ok) return;
    favUps = favUps.filter(function (u) { return String(u.sec_uid) !== sec_uid; });
    persistFavUps();
    renderFavUps();
    showToast('已移除');
  });
}

function toggleFavCurrent() {
  var info = getCurrentAuthorInfo();
  if (!info || !info.sec_uid) { showToast('当前没有可收藏的作者', 'warn'); return; }
  var exists = favUps.some(function (u) { return String(u.sec_uid) === String(info.sec_uid); });
  if (exists) { removeFavUp(info.sec_uid); return; }
  addFavCurrent();
}

// ==================== 作者卡片渲染 ====================
function setUserAvatar(avatar, name) {
  var img = document.getElementById('userAvatar');
  if (!img) return;
  if (avatar) {
    img.src = avatarImageUrl(avatar, 160);
    img.style.display = '';
    img.onerror = function () { thumbError(this, 'hide'); };
  } else {
    img.removeAttribute('src');
    img.style.display = 'none';
  }
}

function renderUserCard(user) {
  var card = document.getElementById('userCard');
  if (!card) return;
  if (!user) { card.classList.add('hidden'); updateUserActionButtons(); return; }
  var name = user.nickname || '未知作者';
  var nameEl = document.getElementById('userName');
  if (nameEl) nameEl.textContent = name;
  var uidEl = document.getElementById('userUid');
  if (uidEl) {
    uidEl.textContent = user.unique_id ? ('抖音号：' + user.unique_id) : '';
  }
  var signEl = document.getElementById('userSign');
  if (signEl) signEl.textContent = user.signature || '';

  var label = document.getElementById('userItemCountLabel');
  if (label) label.textContent = '作品数';
  var countEl = document.getElementById('userItemCount');
  if (countEl) {
    var ac = _numOrNull(user.aweme_count);
    if (ac != null && ac > 0) {
      countEl.textContent = fmtCount(ac);
    } else if (parsedItems.length) {
      countEl.textContent = String(parsedItems.length);
    } else {
      countEl.textContent = '0';
    }
  }

  setUserAvatar(user.avatar, name);
  card.classList.remove('hidden');
  updateUserActionButtons();
}

// ==================== 用户主页模式 ====================
// 与 BLBLD 的 loadVideoPage 一致的翻页加载：上一页/页码/下一页/共 N 页
async function loadUserPage(page) {
  if (!currentUser || !currentUser.sec_uid) return false;
  page = Math.max(1, parseInt(page, 10) || 1);
  if (userTotalPages && page > userTotalPages) return false;
  var secAtReq = String(currentUser.sec_uid);
  var reqId = ++userLoadSeq;
  var content = document.getElementById('content');

  // 命中前端页缓存：直接渲染，不重复请求
  if (userPageCache[page]) {
    // 作废仍在途的旧页请求，避免迟到响应把缓存页覆盖回旧页
    userLoadSeq++;
    userPage = page;
    parsedItems = (userPageCache[page] || []).slice();
    selectedIds = new Set();
    userLoading = false;
    setActiveTabUI();
    updateTabCounts();
    renderUserCard(currentUser);
    renderCurrentItems();
    return true;
  }

  userLoading = true;
  if (content) {
    content.innerHTML = '<div class="loading"><div class="spinner"></div>正在加载第 ' + page + ' 页...</div>';
  }
  try {
    var url = '/api/user/posts?sec_uid=' + encodeURIComponent(secAtReq) +
      '&page=' + encodeURIComponent(page) + '&count=' + encodeURIComponent(userPerPage);
    var d = await api(url);
    if (reqId !== userLoadSeq) return false;
    if (!currentUser || String(currentUser.sec_uid) !== secAtReq) return false;
    var items = ((d && Array.isArray(d.items)) ? d.items : []).map(normalizeItem);
    if (d && d.page != null && Number(d.page) >= 1) page = Number(d.page);
    userPageCache[page] = items;
    userPage = page;
    parsedItems = items.slice();
    selectedIds = new Set();
    userHasMore = !!(d && d.has_more);
    userCursor = (d && d.cursor !== undefined && d.cursor !== null) ? d.cursor : '';
    if (d && d.total != null && isFinite(Number(d.total)) && Number(d.total) > 0) {
      userTotal = Number(d.total);
    }
    if (d && d.total_pages != null && isFinite(Number(d.total_pages)) && Number(d.total_pages) > 0) {
      userTotalPages = Number(d.total_pages);
    } else if (userTotal > 0) {
      userTotalPages = Math.max(1, Math.ceil(userTotal / userPerPage));
    } else {
      userTotalPages = Math.max(1, userHasMore ? page + 1 : page);
    }
    userLoading = false;
    setActiveTabUI();
    updateTabCounts();
    renderUserCard(currentUser);
    renderCurrentItems();
    if (page === 1 && !parsedItems.length) showToast('该作者暂无作品', 'warn');
    return true;
  } catch (e) {
    if (reqId !== userLoadSeq) return false;
    userLoading = false;
    if (content) {
      content.innerHTML = '<div class="empty"><div class="icon"><svg class="i i-warn"><use href="#ic-error"/></svg></div>' +
        '<div>' + escapeHtml(e.message || '加载作品失败') + '</div>' +
        '<button class="btn-pages" style="margin-top:12px" onclick="loadUserPage(' + page + ')">重试第 ' + page + ' 页</button></div>';
    }
    showToast(e.message || '加载作品失败', 'err');
    return false;
  }
}

async function doUserSearch(text) {
  var btn = document.getElementById('searchBtn');
  var seq = ++searchSeq;
  var content = document.getElementById('content');
  if (btn) { btn.disabled = true; btn.textContent = '搜索中...'; }
  var tabsEl = document.getElementById('tabs');
  if (tabsEl) tabsEl.classList.add('hidden');
  var card = document.getElementById('userCard');
  if (card) card.classList.add('hidden');
  if (content) content.innerHTML = '<div class="loading"><div class="spinner"></div>正在加载作者主页…</div>';
  userMode = true;
  currentUser = null;
  currentAuthor = null;
  parsedItems = [];
  lastResolveErrors = [];
  selectedIds = new Set();
  currentTab = 'all';
  resetUserPageState();
  userLoadSeq++;
  try {
    var d = await api('/api/user/resolve', { method: 'POST', body: JSON.stringify({ text: text }) });
    if (seq !== searchSeq) return;
    if (!d || !d.user || !d.user.sec_uid) throw new Error('未解析到作者信息');
    currentUser = normalizeUser(d.user);
    if (!currentUser.nickname) currentUser.nickname = '抖音作者';
    setActiveTabUI();
    updateTabCounts();
    renderUserCard(currentUser);
    await loadUserPage(1);
  } catch (e) {
    if (seq !== searchSeq) return;
    currentUser = null;
    userMode = false;
    parsedItems = [];
    lastResolveErrors = [];
    selectedIds = new Set();
    updateTabCounts();
    var card2 = document.getElementById('userCard');
    if (card2) card2.classList.add('hidden');
    if (content) {
      content.innerHTML = '<div class="empty"><div class="icon"><svg class="i i-warn"><use href="#ic-error"/></svg></div>' +
        '<div>' + escapeHtml(e.message || '加载作者主页失败') + '</div>' +
        '<div class="empty-hint">请检查链接是否有效、作者是否公开</div></div>';
    }
    showToast(e.message || '加载作者主页失败', 'err');
  } finally {
    if (seq === searchSeq && btn) { btn.disabled = false; btn.textContent = '搜索'; }
  }
}

// 原 /api/resolve 失败时的兜底：尝试按作者主页解析
async function tryUserFallback(text, seq) {
  try {
    var d = await api('/api/user/resolve', { method: 'POST', body: JSON.stringify({ text: text }) });
    if (seq !== undefined && seq !== searchSeq) return null;
    if (d && d.user && d.user.sec_uid) return normalizeUser(d.user);
  } catch (e) { /* 兜底失败忽略 */ }
  return null;
}

function applyUserHome(user, seq) {
  if (seq !== undefined && seq !== searchSeq) return Promise.resolve(false);
  userMode = true;
  currentUser = normalizeUser(user);
  if (!currentUser.nickname) currentUser.nickname = '抖音作者';
  currentAuthor = null;
  parsedItems = [];
  lastResolveErrors = [];
  selectedIds = new Set();
  currentTab = 'all';
  resetUserPageState();
  userLoadSeq++;
  setActiveTabUI();
  updateTabCounts();
  renderUserCard(currentUser);
  return loadUserPage(1);
}

async function openUserBySecUid(sec_uid) {
  sec_uid = String(sec_uid || '').trim();
  if (!sec_uid) return;
  var btn = document.getElementById('searchBtn');
  if (btn) { btn.disabled = true; btn.textContent = '搜索中...'; }
  var seq = ++searchSeq;
  var content = document.getElementById('content');
  if (content) content.innerHTML = '<div class="loading"><div class="spinner"></div>正在加载作者主页…</div>';
  var tabsEl = document.getElementById('tabs');
  if (tabsEl) tabsEl.classList.add('hidden');
  var fav = favUps.find(function (u) { return String(u.sec_uid) === sec_uid; });
  currentAuthor = null;
  userMode = true;
  currentUser = normalizeUser({
    sec_uid: sec_uid,
    nickname: (fav && fav.nickname) || '作者主页',
    avatar: (fav && fav.avatar) || ''
  });
  parsedItems = [];
  lastResolveErrors = [];
  selectedIds = new Set();
  currentTab = 'all';
  resetUserPageState();
  userLoadSeq++;
  setActiveTabUI();
  updateTabCounts();
  renderUserCard(currentUser);
  // 补全作者信息（昵称/头像/统计）；失败时仍尝试加载作品
  try {
    var d = await api('/api/user/resolve', { method: 'POST', body: JSON.stringify({ text: 'https://www.douyin.com/user/' + sec_uid }) });
    if (seq !== searchSeq) return;
    if (d && d.user) {
      var nu = normalizeUser(d.user);
      if (!nu.sec_uid) nu.sec_uid = sec_uid;
      if (String(nu.sec_uid) === sec_uid) {
        if (!nu.nickname && fav) nu.nickname = fav.nickname;
        if (!nu.avatar && fav) nu.avatar = fav.avatar;
        currentUser = nu;
        renderUserCard(currentUser);
      }
    }
  } catch (e) {
    if (seq !== searchSeq) return;
    // 资料接口失败不阻断主页作品加载；仍使用胶囊里已有的昵称/头像。
    // 如果作品列表也失败，loadUserPage 会给出明确错误提示。
  }
  if (seq !== searchSeq) return;
  await loadUserPage(1);
  if (seq === searchSeq && btn) { btn.disabled = false; btn.textContent = '搜索'; }
}

// ==================== 抖音扫码登录 ====================
var _qrSession = null;
var _qrTimer = null;
var _qrPolling = false;
var _qrBusy = false;
var _qrExpireAt = 0;
var _qrImage = '';

function _qrSetStatus(text) {
  var el = document.getElementById('qrStatus');
  if (el) el.textContent = text || '';
}

function _qrSetImage(b64) {
  b64 = String(b64 || '').trim();
  if (!b64) return;
  _qrImage = b64;
  var img = document.getElementById('qrImage');
  if (img) {
    img.src = 'data:image/png;base64,' + b64;
    img.style.display = 'block';
  }
  var ph = document.getElementById('qrPlaceholder');
  if (ph) ph.style.display = 'none';
}

function stopQrPolling() {
  _qrPolling = false;
  if (_qrTimer) { clearTimeout(_qrTimer); _qrTimer = null; }
}

function openQrLogin() {
  var pwdModal = document.getElementById('pwdLoginModal');
  if (pwdModal && pwdModal.classList.contains('show') && typeof closePwdLogin === 'function') closePwdLogin();
  var modal = document.getElementById('qrLoginModal');
  if (!modal) return;
  modal.classList.add('show');
  startQrLogin();
}

async function startQrLogin() {
  if (_qrBusy) return;
  var modal = document.getElementById('qrLoginModal');
  if (!modal || !modal.classList.contains('show')) return;
  stopQrPolling();
  _qrBusy = true;
  var oldSid = _qrSession;
  _qrSession = null;
  _qrImage = '';
  if (oldSid) {
    try {
      api('/api/qr/cancel', { method: 'POST', body: JSON.stringify({ session_id: oldSid }) }).catch(function () {});
    } catch (e) {}
  }
  var img = document.getElementById('qrImage');
  if (img) { img.removeAttribute('src'); img.style.display = 'none'; }
  var ph = document.getElementById('qrPlaceholder');
  if (ph) ph.style.display = 'flex';
  var phText = document.getElementById('qrPlaceholderText');
  if (phText) phText.textContent = '正在生成二维码…';
  var expEl = document.getElementById('qrExpire');
  if (expEl) expEl.textContent = '';
  _qrSetStatus('正在生成二维码，请稍候…');
  var refreshBtn = document.getElementById('qrRefreshBtn');
  if (refreshBtn) refreshBtn.disabled = true;
  try {
    var d = await api('/api/qr/generate', { method: 'POST', body: JSON.stringify({}) });
    if (!d || !d.ok || !d.image) throw new Error((d && d.error) || '生成二维码失败');
    if (!modal.classList.contains('show')) {
      try { api('/api/qr/cancel', { method: 'POST', body: JSON.stringify({ session_id: d.session_id || '' }) }).catch(function () {}); } catch (e) {}
      return;
    }
    _qrSession = d.session_id || '';
    _qrSetImage(d.image);
    _qrExpireAt = Date.now() + (Number(d.expires_in) || 60) * 1000;
    _qrSetStatus('请用抖音 App 扫码，并在手机上确认登录');
    var left = Math.max(0, Math.round((_qrExpireAt - Date.now()) / 1000));
    if (expEl) expEl.textContent = '二维码有效期约 ' + left + ' 秒';
    scheduleQrPoll();
  } catch (e) {
    var msg = (e && e.message) || '生成二维码失败';
    if (ph) ph.style.display = 'flex';
    if (phText) phText.textContent = msg;
    _qrSetStatus(msg);
  } finally {
    _qrBusy = false;
    if (refreshBtn) refreshBtn.disabled = false;
  }
}

function scheduleQrPoll() {
  stopQrPolling();
  _qrPolling = true;
  var run = async function () {
    if (!_qrPolling || !_qrSession) return;
    var sid = _qrSession;
    try {
      var d = await api('/api/qr/poll', { method: 'POST', body: JSON.stringify({ session_id: sid }) });
      if (!_qrPolling || _qrSession !== sid) return;
      var expEl = document.getElementById('qrExpire');
      if (!d || d.ok === false) {
        _qrSetStatus((d && (d.message || d.error)) || '二维码已失效，请点击刷新');
        stopQrPolling();
        return;
      }
      var st = d.status || '';
      if (d.image && d.image !== _qrImage) _qrSetImage(d.image);
      if (typeof d.expires_in === 'number' && d.expires_in > 0) {
        _qrExpireAt = Date.now() + d.expires_in * 1000;
        if (expEl) expEl.textContent = '二维码有效期约 ' + d.expires_in + ' 秒';
      }
      if (st === 'success') {
        stopQrPolling();
        _qrSession = null;
        _qrSetStatus('登录成功，正在进入…');
        var modal = document.getElementById('qrLoginModal');
        if (modal) modal.classList.remove('show');
        showToast('扫码登录成功');
        if (typeof hideCookieGate === 'function') hideCookieGate();
        setTimeout(function () { try { location.reload(); } catch (e) {} }, 400);
        return;
      }
      if (st === 'waiting') _qrSetStatus(d.message || '请使用抖音 App 扫描二维码');
      else if (st === 'scanned') _qrSetStatus('已扫码，请在手机上确认登录');
      else if (st === 'confirmed') _qrSetStatus('已确认，正在保存登录状态…');
      else if (st === 'expired') {
        _qrSetStatus(d.message || '二维码已过期，请点击刷新');
        if (expEl) expEl.textContent = '';
        stopQrPolling();
        return;
      } else if (st === 'error') {
        _qrSetStatus(d.message || d.error || '扫码登录失败');
        stopQrPolling();
        return;
      } else {
        _qrSetStatus(d.message || '等待扫码…');
      }
      var left = Math.max(0, Math.round((_qrExpireAt - Date.now()) / 1000));
      if (expEl && st === 'waiting') expEl.textContent = '二维码有效期约 ' + left + ' 秒';
      _qrTimer = setTimeout(run, 1500);
    } catch (e) {
      if (!_qrPolling || _qrSession !== sid) return;
      _qrTimer = setTimeout(run, 2500);
    }
  };
  _qrTimer = setTimeout(run, 1200);
}

function closeQrLogin() {
  stopQrPolling();
  var sid = _qrSession;
  _qrSession = null;
  _qrImage = '';
  var modal = document.getElementById('qrLoginModal');
  if (modal) modal.classList.remove('show');
  try {
    api('/api/qr/cancel', { method: 'POST', body: JSON.stringify(sid ? { session_id: sid } : {}) }).catch(function () {});
  } catch (e) {}
  var img = document.getElementById('qrImage');
  if (img) { img.removeAttribute('src'); img.style.display = 'none'; }
  var ph = document.getElementById('qrPlaceholder');
  if (ph) ph.style.display = 'flex';
  _qrSetStatus('');
  var expEl = document.getElementById('qrExpire');
  if (expEl) expEl.textContent = '';
}

// ==================== 抖音账号密码登录 ====================
var _pwdSession = null;
var _pwdTimer = null;
var _pwdPolling = false;
var _pwdBusy = false;

function _pwdSetStatus(text) {
  var el = document.getElementById('pwdLoginStatus');
  if (el) el.textContent = text || '';
}

function _pwdStopPolling() {
  _pwdPolling = false;
  if (_pwdTimer) { clearTimeout(_pwdTimer); _pwdTimer = null; }
}

function _pwdResetSubmit() {
  _pwdBusy = false;
  var btn = document.getElementById('pwdLoginSubmitBtn');
  if (btn) { btn.disabled = false; btn.textContent = '登录'; }
}

function openPwdLogin() {
  var qrModal = document.getElementById('qrLoginModal');
  if (qrModal && qrModal.classList.contains('show') && typeof closeQrLogin === 'function') closeQrLogin();
  var modal = document.getElementById('pwdLoginModal');
  if (!modal) return;
  modal.classList.add('show');
  var pwdEl = document.getElementById('pwdLoginPassword');
  if (pwdEl) pwdEl.value = '';
  _pwdSetStatus('密码仅用于本次登录，不会保存。');
  _pwdResetSubmit();
  try {
    var phoneEl = document.getElementById('pwdLoginPhone');
    if (phoneEl) phoneEl.focus();
  } catch (e) {}
}

function closePwdLogin() {
  _pwdStopPolling();
  var sid = _pwdSession;
  _pwdSession = null;
  var modal = document.getElementById('pwdLoginModal');
  if (modal) modal.classList.remove('show');
  var pwdEl = document.getElementById('pwdLoginPassword');
  if (pwdEl) pwdEl.value = '';
  _pwdResetSubmit();
  if (sid) {
    try {
      api('/api/login/douyin/cancel', { method: 'POST', body: JSON.stringify({ session_id: sid }) }).catch(function () {});
    } catch (e) {}
  }
  _pwdSetStatus('');
}

async function startPwdLogin() {
  if (_pwdBusy || _pwdPolling) return;
  var modal = document.getElementById('pwdLoginModal');
  if (!modal || !modal.classList.contains('show')) return;
  var phoneEl = document.getElementById('pwdLoginPhone');
  var pwdEl = document.getElementById('pwdLoginPassword');
  var phone = String((phoneEl && phoneEl.value) || '').replace(/[\s-]/g, '');
  var password = String((pwdEl && pwdEl.value) || '');
  if (!/^\d{6,15}$/.test(phone)) { _pwdSetStatus('请输入正确的抖音手机号'); return; }
  if (!password) { _pwdSetStatus('请输入抖音登录密码'); return; }
  _pwdBusy = true;
  var btn = document.getElementById('pwdLoginSubmitBtn');
  if (btn) { btn.disabled = true; btn.textContent = '登录中…'; }
  _pwdSetStatus('正在发起登录…');
  var payload = { mode: 'password', phone: phone, password: password };
  if (pwdEl) pwdEl.value = '';
  try {
    var d = await api('/api/login/douyin/start', { method: 'POST', body: JSON.stringify(payload) });
    if (!d || !d.ok || !d.session_id) throw new Error((d && d.error) || '发起登录失败');
    if (!modal.classList.contains('show')) {
      try {
        api('/api/login/douyin/cancel', { method: 'POST', body: JSON.stringify({ session_id: d.session_id }) }).catch(function () {});
      } catch (e) {}
      _pwdResetSubmit();
      return;
    }
    _pwdSession = d.session_id;
    _pwdBusy = false;
    _pwdSetStatus('正在打开抖音登录页面…');
    schedulePwdPoll();
  } catch (e) {
    _pwdResetSubmit();
    _pwdSetStatus((e && e.message) || '发起登录失败');
  }
}

function schedulePwdPoll() {
  _pwdStopPolling();
  _pwdPolling = true;
  var run = async function () {
    if (!_pwdPolling || !_pwdSession) return;
    var sid = _pwdSession;
    try {
      var d = await api('/api/login/douyin/poll', { method: 'POST', body: JSON.stringify({ session_id: sid }) });
      if (!_pwdPolling || _pwdSession !== sid) return;
      var modal = document.getElementById('pwdLoginModal');
      if (!modal || !modal.classList.contains('show')) return;
      if (!d || d.ok === false) {
        _pwdSetStatus((d && (d.message || d.error)) || '登录失败，请稍后重试');
        _pwdStopPolling();
        _pwdResetSubmit();
        return;
      }
      var st = d.status || '';
      if (st === 'success') {
        _pwdStopPolling();
        _pwdSession = null;
        modal.classList.remove('show');
        var pwdEl = document.getElementById('pwdLoginPassword');
        if (pwdEl) pwdEl.value = '';
        _pwdResetSubmit();
        _pwdSetStatus('');
        showToast('账号密码登录成功');
        if (typeof hideCookieGate === 'function') hideCookieGate();
        setTimeout(function () { try { location.reload(); } catch (e) {} }, 400);
        return;
      }
      if (st === 'error' || st === 'expired') {
        _pwdSetStatus(d.message || d.error || (st === 'expired' ? '登录会话已失效，请重试' : '登录失败，请稍后重试'));
        _pwdStopPolling();
        _pwdResetSubmit();
        return;
      }
      if (st === 'opening' || st === 'starting') _pwdSetStatus(d.message || '正在打开抖音登录页面…');
      else if (st === 'submitting') _pwdSetStatus(d.message || '正在提交账号密码…');
      else _pwdSetStatus(d.message || '正在登录…');
      _pwdTimer = setTimeout(run, 1500);
    } catch (e) {
      if (!_pwdPolling || _pwdSession !== sid) return;
      _pwdTimer = setTimeout(run, 2500);
    }
  };
  _pwdTimer = setTimeout(run, 800);
}
