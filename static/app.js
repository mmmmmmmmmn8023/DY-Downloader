// app.js - 全局状态、导航、登录门、账号/密码/备份/日志

var authUser = '';

function updateSelfChip() {
  if (typeof renderSelfChip === 'function') {
    renderSelfChip();
    return;
  }
  var chip = document.getElementById('selfChip');
  if (!chip) return;
  if (!authUser) { chip.classList.add('hidden'); return; }
  chip.classList.remove('hidden');
  var fb = document.getElementById('selfChipFallback');
  if (fb) fb.textContent = String(authUser).slice(0, 1).toUpperCase() || '抖';
  var nm = document.getElementById('selfChipName');
  if (nm) nm.textContent = authUser;
}

// ==================== 登录门 ====================
function showLogin() {
  if (typeof hideCookieGate === 'function') {
    try { hideCookieGate(); } catch (e) {}
  }
  var ov = document.getElementById('loginOverlay');
  if (ov) ov.classList.add('show');
  var chip = document.getElementById('selfChip');
  if (chip) chip.classList.add('hidden');
  document.body.classList.add('logged-out');
  var u = document.getElementById('authUser');
  if (u && !u.value && authUser) u.value = authUser;
  setTimeout(function () {
    var inp = document.getElementById('authUser');
    if (inp && !inp.value) { try { inp.focus(); } catch (e) {} }
  }, 50);
}
function hideLogin() {
  var ov = document.getElementById('loginOverlay');
  if (ov) ov.classList.remove('show');
  document.body.classList.remove('logged-out');
}

async function checkSession() {
  try {
    var d = await api('/api/me');
    if (d.needs_login) { showLogin(); return false; }
    authUser = d.user || authUser || '';
    hideLogin();
    return true;
  } catch (e) {
    showLogin();
    return false;
  }
}

async function submitLogin() {
  var uEl = document.getElementById('authUser');
  var pEl = document.getElementById('authPass');
  var errEl = document.getElementById('authErr');
  var btn = document.getElementById('loginBtn');
  var u = uEl ? uEl.value.trim() : '';
  var p = pEl ? pEl.value : '';
  if (errEl) errEl.textContent = '';
  if (!u || !p) { if (errEl) errEl.textContent = '请输入账号和密码'; return; }
  if (btn) { btn.disabled = true; btn.textContent = '登录中…'; }
  try {
    var resp = await window.fetch('/api/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: u, password: p })
    });
    var d = {};
    try { d = await resp.json(); } catch (e) {}
    if (!resp.ok || !d.ok) throw new Error(d.error || '账号或密码错误');
    setToken(d.token);
    authUser = d.user || u;
    if (pEl) pEl.value = '';
    hideLogin();
    showToast('登录成功');
    if (typeof startAfterLogin === 'function') startAfterLogin();
  } catch (e) {
    if (errEl) errEl.textContent = e.message || '登录失败';
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '登录'; }
  }
}

async function logout() {
  try { await api('/api/logout', { method: 'POST', body: '{}' }); } catch (e) {}
  _dydAuthLost = true;
  try { stopBackgroundPolls(); } catch (e) {}
  clearToken();
  authUser = '';
  showLogin();
}

// 登出前确认：点「取消」不退出；点「确认登出」才执行原 logout()
async function confirmLogout() {
  // 先收起设置下拉菜单，避免浮在确认弹窗后面
  if (typeof closeNavSettings === 'function') closeNavSettings();
  var ok = false;
  if (typeof askConfirm === 'function') {
    ok = await askConfirm({
      title: '确认登出',
      message: '确定要退出当前账号登录吗？',
      lines: ['退出后当前浏览器需重新登录才能继续使用。', '服务器上的下载与监控任务照常运行，不受退出影响。'],
      okText: '确认登出',
      danger: true,
    });
  } else {
    ok = window.confirm('确定要退出当前账号登录吗？');
  }
  if (ok) await logout();
}

// ==================== 设置下拉菜单 ====================
function toggleNavSettings(ev) {
  if (ev) ev.stopPropagation();
  var m = document.getElementById('navSettingsMenu');
  if (m) m.classList.toggle('hidden');
}
function closeNavSettings() {
  var m = document.getElementById('navSettingsMenu');
  if (m) m.classList.add('hidden');
}

// ==================== 账号设置弹窗 ====================
function openAccountModal() {
  var m = document.getElementById('accountModal');
  if (m) m.classList.add('show');
  // Cookie 区块：不回显已保存值，只显示状态；打开时刷新一次服务端状态
  var cInput = document.getElementById('cookieInput');
  if (cInput) cInput.value = '';
  var cStatus = document.getElementById('cookieVerifyStatus');
  if (cStatus) cStatus.textContent = '正在读取 Cookie 状态…';
  if (typeof refreshCookieStatus === 'function') refreshCookieStatus();
  var pwdErr = document.getElementById('pwdErr');
  if (pwdErr) pwdErr.textContent = '';
  ['pwdOld', 'pwdNew'].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.value = '';
  });
  var status = document.getElementById('backupStatus');
  if (status) status.textContent = '';
  var u = document.getElementById('pwdUser');
  if (u) u.value = authUser || '';
  // 后端 /api/me 已登录时会带 user；没有则补拉一次
  if (!authUser) {
    api('/api/me').then(function (d) {
      if (d && d.user) { authUser = d.user; if (u) u.value = authUser; }
    }).catch(function () {});
  }
}
function closeAccountModal() {
  var m = document.getElementById('accountModal');
  if (m) m.classList.remove('show');
}

async function submitPwd() {
  var uEl = document.getElementById('pwdUser');
  var oldEl = document.getElementById('pwdOld');
  var newEl = document.getElementById('pwdNew');
  var errEl = document.getElementById('pwdErr');
  var btn = document.getElementById('pwdSubmitBtn');
  var username = uEl ? uEl.value.trim() : '';
  var oldPwd = oldEl ? oldEl.value : '';
  var newPwd = newEl ? newEl.value : '';
  if (errEl) errEl.textContent = '';
  if (!username) { if (errEl) errEl.textContent = '请输入账号'; return; }
  if (!oldPwd) { if (errEl) errEl.textContent = '请输入原密码'; return; }
  if (newPwd && newPwd.length < 6) { if (errEl) errEl.textContent = '新密码至少 6 位'; return; }
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  try {
    var d = await api('/api/change_password', {
      method: 'POST',
      body: JSON.stringify({ username: username, old_password: oldPwd, new_password: newPwd })
    });
    if (d.token) setToken(d.token);
    authUser = d.user || username;
    if (oldEl) oldEl.value = '';
    if (newEl) newEl.value = '';
    if (errEl) errEl.textContent = '';
    showToast('账号密码已更新');
  } catch (e) {
    if (errEl) errEl.textContent = e.message || '保存失败';
    showToast(e.message || '保存失败', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '保存账号密码'; }
  }
}

// ==================== 备份导出/导入 ====================
function _downloadBlob(blob, filename) {
  var url = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  setTimeout(function () {
    try { document.body.removeChild(a); } catch (e) {}
    try { URL.revokeObjectURL(url); } catch (e) {}
  }, 300);
}
function _stamp() {
  var d = new Date();
  function p(n) { return String(n).padStart(2, '0'); }
  return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '-' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
}

async function exportBackup() {
  var cb = document.getElementById('backupIncludeHistory');
  var st = document.getElementById('backupStatus');
  try {
    if (st) st.textContent = '正在导出…';
    var d = await api('/api/backup/export', {
      method: 'POST', body: JSON.stringify({ include_history: !!(cb && cb.checked) })
    });
    if (!d || !d.backup) throw new Error('服务端未返回备份数据');
    var blob = new Blob([JSON.stringify(d.backup, null, 2)], { type: 'application/json' });
    _downloadBlob(blob, 'dydl-backup-' + _stamp() + '.json');
    var n = Array.isArray(d.backup.history) ? d.backup.history.length : 0;
    if (st) st.textContent = '已导出备份' + (n ? '（含 ' + n + ' 条下载记录）' : '（仅设置）');
    showToast('备份已导出');
  } catch (e) {
    if (st) st.textContent = '导出失败：' + (e.message || '未知错误');
    showToast(e.message || '导出失败', 'err');
  }
}

async function importBackup(input) {
  var st = document.getElementById('backupStatus');
  var file = input && input.files && input.files[0];
  if (!file) return;
  try {
    if (file.size > 4 * 1024 * 1024) throw new Error('备份文件过大（上限 4MB）');
    var text = await file.text();
    var obj = JSON.parse(text);
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error('备份文件格式不正确');
    var cfg = obj.config && typeof obj.config === 'object' ? obj.config : {};
    var hist = Array.isArray(obj.history) ? obj.history : [];
    var ok = await askConfirm({
      title: '导入备份',
      message: '将导入以下内容，确认继续？',
      lines: [
        '下载设置：' + Object.keys(cfg).length + ' 项（会覆盖当前值）',
        '登录凭据与抖音 Cookie：如备份中包含会覆盖当前值',
        '下载记录：' + hist.length + ' 条（按作品 ID 合并，不删除现有记录）'
      ],
      foot: '导入包含登录凭据/抖音 Cookie 的备份后，会自动更新当前登录状态并刷新页面。',
      okText: '导入'
    });
    if (!ok) return;
    if (st) st.textContent = '正在导入…';
    var d = await api('/api/backup/import', { method: 'POST', body: JSON.stringify(obj) });
    if (d && d.token && typeof setToken === 'function') setToken(d.token);
    if (st) {
      st.textContent = '导入完成：设置 ' + (d.config_imported || 0) + ' 项，记录新增 ' +
        (d.history_imported || 0) + ' 条/更新 ' + (d.history_updated || 0) + ' 条，跳过 ' + (d.skipped || 0) + ' 项';
    }
    showToast('备份已导入');
    if (d && d.credentials_changed) {
      setTimeout(function () { location.reload(); }, 800);
      return;
    }
    if (typeof refreshDownloadedIndex === 'function') {
      refreshDownloadedIndex().then(function () {
        if (parsedItems.length) renderCurrentItems();
      });
    }
  } catch (e) {
    if (st) st.textContent = '导入失败：' + (e.message || '未知错误');
    showToast(e.message || '导入失败', 'err');
  } finally {
    if (input) input.value = '';
  }
}
