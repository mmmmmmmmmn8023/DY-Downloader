// app-auto.js - 自动下载/监控弹窗与监控作者状态

var autoStatusData = null;
var autoUiUsers = [];
var autoPollTimer = null;
var autoPollGen = 0;
var autoFormFilled = false;
var autoRefreshBusy = false;
var AUTO_POLL_MS = 3000;

function isAutoModalOpen() {
  var m = document.getElementById('autoModal');
  return !!m && m.classList.contains('show');
}

function openAutoModal() {
  var m = document.getElementById('autoModal');
  if (m) m.classList.add('show');
  autoFormFilled = false;
  var logBox = document.getElementById('autoLogBox');
  if (logBox) logBox.innerHTML = '';
  stopAutoPoll();
  if (!window._dydAutoVisBound) {
    window._dydAutoVisBound = true;
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && isAutoModalOpen() && !autoPollTimer) {
        autoPollGen++;
        var g = autoPollGen;
        refreshAutoStatus(false).finally(function () {
          if (g === autoPollGen && isAutoModalOpen() && !autoPollTimer) {
            autoPollTimer = setTimeout(function () { scheduleAutoPoll(g); }, AUTO_POLL_MS);
          }
        });
      }
    });
  }
  var gen = ++autoPollGen;
  refreshAutoStatus(true).finally(function () {
    if (gen !== autoPollGen || !isAutoModalOpen()) return;
    autoPollTimer = setTimeout(function () { scheduleAutoPoll(gen); }, AUTO_POLL_MS);
  });
}

function closeAutoModal() {
  var m = document.getElementById('autoModal');
  if (m) m.classList.remove('show');
  stopAutoPoll();
}

function stopAutoPoll() {
  autoPollGen++;
  if (autoPollTimer) { clearTimeout(autoPollTimer); autoPollTimer = null; }
}

function scheduleAutoPoll(gen) {
  if (_dydAuthLost || gen !== autoPollGen || !isAutoModalOpen()) return;
  if (document.hidden) { autoPollTimer = null; return; }
  refreshAutoStatus(!autoFormFilled).finally(function () {
    if (_dydAuthLost || gen !== autoPollGen || !isAutoModalOpen()) return;
    autoPollTimer = setTimeout(function () { scheduleAutoPoll(gen); }, AUTO_POLL_MS);
  });
}

// 轮询刷新：只在 autoFormFilled=false 时回填输入框，避免覆盖用户正在编辑的值
async function refreshAutoStatus(fillForm) {
  if (_dydAuthLost || autoRefreshBusy) return null;
  autoRefreshBusy = true;
  try {
    var d = await api('/api/auto/status');
    if (!d || d.ok === false) throw new Error((d && d.error) || '读取状态失败');
    autoStatusData = d;
    autoUiUsers = Array.isArray(d.users) ? d.users.slice() : [];
    var cfg = d.config || {};
    if (fillForm && !autoFormFilled) {
      fillAutoForm(cfg);
      autoFormFilled = true;
    }
    renderAutoStatusBox(d);
    renderAutoUsers();
    renderAutoLog(d.log || []);
    updateAutoFloat(d);
    if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
    return d;
  } catch (e) {
    if (isAutoModalOpen()) {
      var box = document.getElementById('autoStatusBox');
      if (box) box.innerHTML = '<span class="status-pill err"><i class="dot"></i>读取状态失败</span>';
      var rp = document.getElementById('autoRunPill');
      if (rp) { rp.classList.remove('running'); rp.classList.add('err'); }
      var rt = document.getElementById('autoRunText');
      if (rt) rt.textContent = '读取失败';
    }
    return null;
  } finally {
    autoRefreshBusy = false;
  }
}

function _ensureAutoIntervalOption(val) {
  var sel = document.getElementById('autoIntervalSel');
  if (!sel) return;
  var v = parseInt(val, 10);
  if (!(v >= 5 && v <= 1440)) v = 30;
  var found = false;
  for (var i = 0; i < sel.options.length; i++) {
    if (String(sel.options[i].value) === String(v)) { found = true; break; }
  }
  if (!found) {
    var opt = document.createElement('option');
    opt.value = String(v);
    opt.textContent = v + ' 分钟';
    sel.appendChild(opt);
  }
  sel.value = String(v);
}

function fillAutoForm(cfg) {
  cfg = cfg || {};
  var setChk = function (id, v) { var el = document.getElementById(id); if (el) el.checked = !!v; };
  var setVal = function (id, v) { var el = document.getElementById(id); if (el) el.value = (v == null ? '' : String(v)); };
  var enabled = !!cfg.auto_enabled;
  setChk('autoScheduleToggle', enabled);
  _ensureAutoIntervalOption(cfg.auto_interval == null ? 30 : cfg.auto_interval);
  var sel = document.getElementById('autoIntervalSel');
  if (sel) sel.disabled = !enabled;
  setVal('autoCutoffDate', cfg.auto_cutoff_date || '');
  setVal('autoCooldown', cfg.auto_cooldown_minutes == null ? 30 : cfg.auto_cooldown_minutes);
  setVal('autoBatchLimit', cfg.auto_batch_limit == null ? 5 : cfg.auto_batch_limit);
  setVal('autoNotifyUrls', cfg.wecom_webhook || '');
}

async function _saveAutoPartial(patch, okMsg) {
  try {
    var d = await api('/api/auto/config', { method: 'POST', body: JSON.stringify(patch) });
    if (!d || d.ok === false) throw new Error((d && d.error) || '保存失败');
    if (d.config) {
      if (autoStatusData) autoStatusData.config = d.config;
      if (typeof renderAutoStatusBox === 'function') {
        renderAutoStatusBox(autoStatusData || { config: d.config, users: autoUiUsers });
      }
    }
    if (okMsg) showToast(okMsg);
    refreshAutoStatus(false);
    return true;
  } catch (e) {
    showToast(e.message || '保存失败', 'err');
    return false;
  }
}

async function saveAutoCutoffDate() {
  var el = document.getElementById('autoCutoffDate');
  await _saveAutoPartial({ auto_cutoff_date: el ? el.value.trim() : '' });
}

async function toggleAutoSchedule() {
  var toggle = document.getElementById('autoScheduleToggle');
  var sel = document.getElementById('autoIntervalSel');
  var enabled = !!(toggle && toggle.checked);
  if (sel) sel.disabled = !enabled;
  var ok = await _saveAutoPartial({ auto_enabled: enabled });
  if (!ok) {
    if (toggle) toggle.checked = !enabled;
    if (sel) sel.disabled = enabled;
  }
}

async function saveAutoInterval() {
  var sel = document.getElementById('autoIntervalSel');
  var v = parseInt(sel ? sel.value : '30', 10);
  if (!(v >= 5 && v <= 1440)) v = 30;
  await _saveAutoPartial({ auto_interval: v });
}

function renderAutoStatusBox(d) {
  var box = document.getElementById('autoStatusBox');
  if (!box) return;
  d = d || {};
  var cfg = d.config || {};
  var users = Array.isArray(d.users) ? d.users : autoUiUsers;
  var paused = !!d.paused;
  var enabledCount = users.filter(function (u) { return u && u.enabled !== false; }).length;
  var coolingCount = 0, blockedTotal = 0;
  users.forEach(function (u) {
    if (!u) return;
    if (Number(u.cooldown_remaining_minutes) > 0) coolingCount++;
    blockedTotal += Number(u.blocked_count) || 0;
  });
  var pill = function (text, cls) {
    return '<span class="status-pill' + (cls ? ' ' + cls : '') + '"><i class="dot"></i>' + escapeHtml(text) + '</span>';
  };
  var html = [];
  html.push(cfg.auto_enabled ? pill('已启用', 'ok') : pill('未启用', 'off'));
  if (paused) html.push(pill('已暂停 · Cookie 失效', 'err'));
  html.push(pill('监控 ' + users.length + ' 个作者' + (users.length ? '（启用 ' + enabledCount + '）' : ''), users.length ? 'idle' : 'off'));
  html.push(pill('上次检查：' + (d.last_check_at ? fmtDateTime(d.last_check_at) : '从未'), d.last_check_at ? '' : 'off'));
  if (cfg.auto_enabled && !paused) {
    html.push(pill('下次检查：' + (d.next_check_at ? fmtDateTime(d.next_check_at) : '待定'), 'idle'));
  }
  if (coolingCount) html.push(pill('冷却中 ' + coolingCount + ' 个作者', 'err'));
  if (blockedTotal) html.push(pill('永久失败 ' + blockedTotal + ' 个', 'err'));
  if (d.checking && !paused) html.push(pill('正在检查…', 'running'));
  box.innerHTML = html.join('');
  var rp = document.getElementById('autoRunPill');
  var rt = document.getElementById('autoRunText');
  if (rp) {
    rp.classList.toggle('running', !!d.checking && !paused);
    rp.classList.toggle('err', paused);
  }
  if (rt) rt.textContent = paused ? '已暂停' : (d.checking ? '检查中' : '空闲');
}

var autoUsersSig = '';

function renderAutoUsers() {
  var box = document.getElementById('autoUpList');
  if (!box) return;
  var users = Array.isArray(autoUiUsers) ? autoUiUsers : [];
  var liveSig = '';
  try {
    if (typeof liveSessionsBySec !== 'undefined' && liveSessionsBySec) {
      liveSig = Object.keys(liveSessionsBySec).map(function (k) {
        var s = liveSessionsBySec[k] || {};
        return k + ':' + String(s.status || '');
      }).sort().join('|');
    }
  } catch (e) { liveSig = ''; }
  var sig = JSON.stringify(users) + '|live:' + liveSig;
  if (sig === autoUsersSig && box.querySelector('.auto-up-item')) {
    _updateAutoUpMore();
    return;
  }
  autoUsersSig = sig;
  if (!users.length) {
    box.innerHTML = '<div class="live-empty">暂无监控作者。在上方输入 sec_uid 或主页链接添加。</div>';
    _updateAutoUpMore();
    return;
  }
  box.innerHTML = users.map(function (u) {
    var sec = String(u.sec_uid || '');
    var name = String(u.nickname || '抖音作者');
    var enabled = u.enabled !== false;
    var init = escapeHtml(name.slice(0, 1) || '抖');
    var blockedCount = Number(u.blocked_count) || 0;
    var failCount = Number(u.fail_count) || 0;
    var cooldownMin = Math.ceil(Number(u.cooldown_remaining_minutes) || 0);
    var lastErr = String(u.last_error || '');
    var health = [];
    if (blockedCount > 0) health.push('永久失败 ' + blockedCount + ' 个');
    if (cooldownMin > 0) health.push('冷却 ' + cooldownMin + ' 分钟');
    else if (failCount > 0) health.push('失败 ' + failCount + ' 次');
    if (lastErr) health.push(lastErr);
    var healthTitle = health.join('；');
    var avatarHtml = u.avatar
      ? '<img class="au-avatar" src="' + escapeAttr(avatarImageUrl(u.avatar, 160)) + '" alt="" onerror="thumbError(this,\'avatar\')"><span class="au-avatar" style="display:none;align-items:center;justify-content:center;background:#fe2c55;color:#fff;font-size:11px;">' + init + '</span>'
      : '<span class="au-avatar" style="display:flex;align-items:center;justify-content:center;background:#fe2c55;color:#fff;font-size:11px;">' + init + '</span>';
    var issue = '';
    if (blockedCount > 0) {
      issue = '<button type="button" class="au-issue-badge danger" data-sec="' + escapeAttr(sec) + '" onclick="event.stopPropagation(); unblockAutoUser(this.dataset.sec)" title="' + escapeAttr(healthTitle + '；点击清除永久失败记录') + '" aria-label="清除永久失败记录">' + (blockedCount > 9 ? '9+' : blockedCount) + '</button>';
    } else if (cooldownMin > 0 || failCount > 0 || lastErr) {
      issue = '<span class="au-issue-badge" title="' + escapeAttr(healthTitle) + '" aria-hidden="true"></span>';
    }
    var avatar = '<span class="au-avatar-wrap">' + avatarHtml + issue + '</span>';
    var liveOn = !!u.live_record;
    var liveSess = (typeof liveSessionsBySec !== 'undefined' && liveSessionsBySec)
      ? liveSessionsBySec[sec] : null;
    var liveRec = !!(liveSess && (liveSess.status === 'recording' || liveSess.status === 'stopping'));
    var liveLabel = '录播';
    var liveRecDot = !!(liveSess && liveSess.status === 'recording');
    var liveTip = liveRec
      ? (liveSess.status === 'stopping' ? '正在停止录制；点击关闭自动录播' : '正在录制，可在直播录制中停止；点击关闭自动录播')
      : (liveOn ? '已开启自动录播，点击关闭' : '开启后该作者开播会自动录制');
    var liveBtn = '<button class="au-live' + ((liveOn || liveRec) ? ' on' : '') + (liveRecDot ? ' rec' : '') + '" data-sec="' + escapeAttr(sec) + '" onclick="event.stopPropagation(); toggleLiveRecord(this.dataset.sec)" title="' +
      escapeAttr(liveTip) + '"><span class="au-live-dot" aria-hidden="true"></span>' + liveLabel + '</button>';
    var titleText = name + ' UID:' + sec + (healthTitle ? ' · ' + healthTitle : '');
    return '<div class="auto-up-item' + (enabled ? ' checked' : '') + '" data-sec="' + escapeAttr(sec) + '" onclick="toggleAutoUp(this.dataset.sec)" title="' + escapeAttr(titleText) + '">' +
      avatar + liveBtn +
      '<button type="button" class="au-remove" data-sec="' + escapeAttr(sec) + '" onclick="event.stopPropagation(); removeAutoUp(this.dataset.sec)" title="移出列表" aria-label="移除 ' + escapeAttr(name) + '"><svg class="i"><use href="#ic-x"/></svg></button>' +
    '</div>';
  }).join('');
  _updateAutoUpMore();
}

async function unblockAutoUser(secUid) {
  secUid = String(secUid || '');
  if (!secUid) return;
  try {
    var d = await api('/api/auto/users', {
      method: 'POST',
      body: JSON.stringify({ action: 'unblock', sec_uid: secUid })
    });
    if (d && d.ok === false) throw new Error(d.error || '操作失败');
    await refreshAutoStatus(false);
    showToast('已清除永久失败记录，后续检查会重新尝试');
  } catch (e) {
    showToast(e.message || '清除失败', 'err');
  }
}

async function toggleLiveRecord(secUid) {
  secUid = String(secUid || '');
  if (!secUid) return;
  var u = autoUiUsers.find(function (x) { return String(x.sec_uid) === secUid; });
  if (!u) return;
  var target = !u.live_record;
  try {
    var d = await api('/api/auto/users', {
      method: 'POST',
      body: JSON.stringify({ action: 'live_record', sec_uid: secUid, enabled: target })
    });
    if (d && d.ok === false) throw new Error(d.error || '操作失败');
    if (d && Array.isArray(d.users)) autoUiUsers = d.users;
    else {
      u.live_record = target;
      autoUiUsers = autoUiUsers.slice();
    }
    if (autoStatusData) autoStatusData.users = autoUiUsers;
    renderAutoUsers();
    showToast(target ? '已开启自动录播' : '已关闭自动录播');
  } catch (e) {
    showToast(e.message || '操作失败', 'err');
  }
}

function _updateAutoUpMore() {
  var el = document.getElementById('autoUpList');
  var moreBtn = document.getElementById('autoUpMore');
  if (!el || !moreBtn) return;
  if (!autoUiUsers.length) {
    moreBtn.classList.remove('visible');
    moreBtn.textContent = '更多';
    return;
  }
  if (el.classList.contains('expanded')) {
    moreBtn.classList.add('visible');
    moreBtn.textContent = '收起';
  } else {
    var overflow = el.scrollHeight > el.clientHeight + 1;
    moreBtn.classList.toggle('visible', overflow);
    moreBtn.textContent = '更多';
  }
}

function toggleAutoUpExpand() {
  var el = document.getElementById('autoUpList');
  if (!el) return;
  el.classList.toggle('expanded');
  _updateAutoUpMore();
}

async function toggleAutoUp(secUid) {
  var u = autoUiUsers.find(function (x) { return String(x.sec_uid) === String(secUid); });
  if (!u) return;
  await toggleAutoUser(secUid, !(u.enabled !== false));
}

async function removeAutoUp(secUid) {
  await removeAutoUser(secUid);
}

async function enableAllAutoUp() {
  if (!autoUiUsers.length) return;
  var allEnabled = autoUiUsers.every(function (u) { return u.enabled !== false; });
  var target = !allEnabled;
  try {
    for (var i = 0; i < autoUiUsers.length; i++) {
      await api('/api/auto/users', {
        method: 'POST',
        body: JSON.stringify({ action: 'toggle', sec_uid: autoUiUsers[i].sec_uid, enabled: target })
      });
    }
    await refreshAutoStatus(false);
    showToast(target ? '已启用全部监控作者' : '已暂停全部监控作者');
  } catch (e) {
    showToast(e.message || '操作失败', 'err');
  }
}

async function addAutoUpManually() {
  var input = document.getElementById('autoUidInput');
  var text = input ? input.value.trim() : '';
  if (!text) { showToast('请输入 sec_uid 或主页链接', 'warn'); return; }
  try {
    showToast('正在解析作者信息…', 'info');
    var d = await api('/api/user/resolve', { method: 'POST', body: JSON.stringify({ text: text }) });
    var u = (d && d.user) || {};
    if (!u.sec_uid) throw new Error('未解析到作者信息');
    var r = await api('/api/auto/users', {
      method: 'POST',
      body: JSON.stringify({ action: 'add', sec_uid: u.sec_uid, nickname: u.nickname || '', avatar: u.avatar || '' })
    });
    if (r && r.ok === false) throw new Error(r.error || '添加失败');
    if (r && Array.isArray(r.users)) autoUiUsers = r.users;
    if (autoStatusData) autoStatusData.users = autoUiUsers;
    if (input) input.value = '';
    renderAutoUsers();
    renderAutoStatusBox(autoStatusData || { config: {}, users: autoUiUsers });
    if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
    showToast('已添加监控作者：' + (u.nickname || u.sec_uid));
  } catch (e) {
    showToast(e.message || '添加失败', 'err');
  }
}

function renderAutoLog(logs) {
  var box = document.getElementById('autoLogBox');
  if (!box) return;
  logs = Array.isArray(logs) ? logs : [];
  if (!logs.length) {
    box.innerHTML = '<div style="color:#6e7681;">暂无日志</div>';
    return;
  }
  var stick = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  var shown = logs.slice(-200);
  box.innerHTML = shown.map(function (l) {
    var ts = l && l.ts ? fmtDateTime(l.ts) : '';
    var level = (l && l.level === 'error') ? '#ff7b72' : ((l && l.level === 'warn') ? '#d29922' : '#9da7b3');
    return '<div style="color:' + level + ';">' +
      (ts ? '[' + escapeHtml(ts) + '] ' : '') + escapeHtml((l && l.text) || '') +
    '</div>';
  }).join('');
  if (stick) box.scrollTop = box.scrollHeight;
}

function exportAutoLog() {
  var logs = (autoStatusData && autoStatusData.log) || [];
  var text = logs.length ? logs.map(function (l) {
    return '[' + (l && l.ts ? fmtDateTime(l.ts) : '') + '] ' + ((l && l.text) || '');
  }).join('\n') : '暂无日志';
  var blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
  var url = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = url;
  a.download = 'dydl-auto-log.txt';
  document.body.appendChild(a);
  a.click();
  setTimeout(function () {
    try { document.body.removeChild(a); } catch (e) {}
    try { URL.revokeObjectURL(url); } catch (e) {}
  }, 300);
}

async function clearAutoLog() {
  try {
    var d = await api('/api/auto/log/clear', { method: 'POST', body: '{}' });
    if (d && d.ok === false) throw new Error(d.error || '清空失败');
  } catch (e) {
    showToast((e && e.message) || '清空日志失败', 'err');
    return;
  }
  if (autoStatusData) autoStatusData.log = [];
  var box = document.getElementById('autoLogBox');
  if (box) box.innerHTML = '<div style="color:#6e7681;">暂无日志</div>';
}

async function toggleAutoUser(secUid, enabled) {
  secUid = String(secUid || '');
  if (!secUid) return;
  try {
    var d = await api('/api/auto/users', {
      method: 'POST',
      body: JSON.stringify({ action: 'toggle', sec_uid: secUid, enabled: !!enabled })
    });
    if (d && d.ok === false) throw new Error(d.error || '操作失败');
    if (d && Array.isArray(d.users)) {
      autoUiUsers = d.users;
    } else {
      autoUiUsers = autoUiUsers.map(function (u) {
        return String(u.sec_uid) === secUid ? Object.assign({}, u, { enabled: !!enabled }) : u;
      });
    }
    if (autoStatusData) autoStatusData.users = autoUiUsers;
    renderAutoUsers();
    renderAutoStatusBox(autoStatusData || { config: {}, users: autoUiUsers });
    if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
    showToast(enabled ? '已启用监控' : '已暂停监控');
  } catch (e) {
    renderAutoUsers();
    showToast(e.message || '操作失败', 'err');
  }
}

async function removeAutoUser(secUid) {
  secUid = String(secUid || '');
  if (!secUid) return;
  var found = autoUiUsers.find(function (u) { return String(u.sec_uid) === secUid; });
  var label = (found && found.nickname) ? found.nickname : '该作者';
  var ok = await askConfirm({
    title: '移出监控',
    message: '确定把 ' + label + ' 移出自动监控列表吗？',
    foot: '已下载的文件不受影响；可随时在作者主页重新点「+ 监控」。',
    okText: '移出',
    danger: true
  });
  if (!ok) return;
  try {
    var d = await api('/api/auto/users', {
      method: 'POST',
      body: JSON.stringify({ action: 'remove', sec_uid: secUid })
    });
    if (d && d.ok === false) throw new Error(d.error || '操作失败');
    if (d && Array.isArray(d.users)) {
      autoUiUsers = d.users;
    } else {
      autoUiUsers = autoUiUsers.filter(function (u) { return String(u.sec_uid) !== secUid; });
    }
    if (autoStatusData) autoStatusData.users = autoUiUsers;
    renderAutoUsers();
    renderAutoStatusBox(autoStatusData || { config: {}, users: autoUiUsers });
    if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
    showToast('已移出监控');
  } catch (e) {
    showToast(e.message || '移除失败', 'err');
  }
}

async function saveAutoConfig() {
  var g = function (id) { return document.getElementById(id); };
  var toggle = g('autoScheduleToggle');
  var intervalEl = g('autoIntervalSel');
  var interval = parseInt(intervalEl ? intervalEl.value : '30', 10);
  if (!(interval >= 5 && interval <= 1440)) {
    showToast('检查间隔需为 5~1440 分钟', 'err');
    if (intervalEl) { try { intervalEl.focus(); } catch (e) {} }
    return;
  }
  var cdEl = g('autoCutoffDate');
  var cdRaw = cdEl ? cdEl.value.trim() : '';
  if (cdRaw && !/^\d{4}-\d{2}-\d{2}$/.test(cdRaw)) {
    showToast('起始日期格式应为 YYYY-MM-DD', 'err');
    return;
  }
  var cooldownEl = g('autoCooldown');
  var cooldownRaw = cooldownEl && cooldownEl.value.trim() !== '' ? parseInt(cooldownEl.value, 10) : 30;
  if (!(cooldownRaw >= 0 && cooldownRaw <= 10080)) {
    showToast('风控冷却需为 0~10080 分钟', 'err');
    if (cooldownEl) { try { cooldownEl.focus(); } catch (e) {} }
    return;
  }
  var batchEl = g('autoBatchLimit');
  var batchRaw = batchEl && batchEl.value.trim() !== '' ? parseInt(batchEl.value, 10) : 5;
  if (!(batchRaw >= 1 && batchRaw <= 50)) {
    showToast('每轮提交上限需为 1~50 个', 'err');
    if (batchEl) { try { batchEl.focus(); } catch (e) {} }
    return;
  }
  var notify = ((g('autoNotifyUrls') || {}).value || '').trim();
  if (notify && !/^https?:\/\//i.test(notify)) {
    showToast('完成通知需以 http:// 或 https:// 开头', 'err');
    return;
  }
  var payload = {
    auto_enabled: !!(toggle && toggle.checked),
    auto_interval: interval,
    auto_cutoff_date: cdRaw,
    auto_cooldown_minutes: cooldownRaw,
    auto_batch_limit: batchRaw,
    wecom_webhook: notify
  };
  var btn = g('autoSaveBtn');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  try {
    var d = await api('/api/auto/config', { method: 'POST', body: JSON.stringify(payload) });
    if (d && d.ok === false) throw new Error(d.error || '保存失败');
    if (d && d.config) {
      if (autoStatusData) autoStatusData.config = d.config;
      fillAutoForm(d.config);
      autoFormFilled = true;
      if (typeof renderAutoStatusBox === 'function') renderAutoStatusBox(autoStatusData || { config: d.config, users: autoUiUsers });
    }
    showToast('自动监控设置已保存');
    refreshAutoStatus(false);
  } catch (e) {
    showToast(e.message || '保存失败', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '保存设置'; }
  }
}

async function autoCheckNow() {
  var btn = document.getElementById('autoCheckBtn');
  if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
  try {
    var d = await api('/api/auto/check', { method: 'POST', body: JSON.stringify({}) });
    if (d && d.ok === false) throw new Error(d.error || '检查失败');
    var started = !(d && d.started === false);
    showToast(started ? '已开始检查，稍后查看结果' : '监控任务正在运行中', started ? 'ok' : 'warn');
    refreshAutoStatus(false);
    setTimeout(function () { refreshAutoStatus(false); }, 1500);
  } catch (e) {
    showToast(e.message || '检查失败', 'err');
  } finally {
    setTimeout(function () {
      if (btn) { btn.disabled = false; btn.textContent = '立即检查'; }
    }, 1500);
  }
}

// 启动时静默拉取一次监控列表，用于作者卡片「+ 监控 / 已监控」按钮状态
async function loadAutoStatusForUi(silent) {
  try {
    var d = await api('/api/auto/status');
    if (!d || d.ok === false) throw new Error((d && d.error) || '读取失败');
    autoUiUsers = Array.isArray(d.users) ? d.users.slice() : [];
    updateAutoFloat(d);
    if (isAutoModalOpen()) {
      autoStatusData = d;
      renderAutoStatusBox(d);
      renderAutoUsers();
      renderAutoLog(d.log || []);
    }
    if (typeof syncMonitorBtn === 'function') syncMonitorBtn();
    return d;
  } catch (e) {
    if (!silent) showToast(e.message || '读取自动监控状态失败', 'err');
    return null;
  }
}

function updateAutoFloat(d) {
  var f = document.getElementById('autoFloat');
  if (!f) return;
  d = d || autoStatusData || {};
  var paused = !!d.paused;
  var checking = !!d.checking;
  f.style.display = (paused || checking) ? 'flex' : 'none';
  var dot = document.getElementById('autoFloatDot');
  if (dot) {
    dot.classList.toggle('running', checking && !paused);
    dot.classList.toggle('err', paused);
  }
  var txt = document.getElementById('autoFloatText');
  if (txt) txt.textContent = paused ? '自动监控已暂停' : '自动下载中';
  f.title = paused ? '抖音 Cookie 已失效，自动监控已暂停' : '自动监控正在检查';
}

var autoGlobalTimer = null;

function stopAutoStatusPolling() {
  if (autoGlobalTimer) { clearTimeout(autoGlobalTimer); autoGlobalTimer = null; }
}

function startAutoStatusPolling() {
  if (autoGlobalTimer || _dydAuthLost) return;
  var tick = function () {
    if (_dydAuthLost) return;
    var p;
    if (document.hidden || isAutoModalOpen()) {
      p = Promise.resolve();
    } else {
      p = loadAutoStatusForUi(true);
    }
    Promise.resolve(p).finally(function () {
      if (_dydAuthLost) return;
      autoGlobalTimer = setTimeout(tick, 30000);
    });
  };
  autoGlobalTimer = setTimeout(tick, 30000);
}

// 作者卡片「+ 监控 / 已监控」按钮
function syncMonitorBtn() {
  var btn = document.getElementById('userMonitorBtn');
  if (!btn) return;
  var info = (typeof getCurrentAuthorInfo === 'function') ? getCurrentAuthorInfo() : null;
  var sec = info && info.sec_uid ? String(info.sec_uid) : '';
  if (!sec) {
    btn.classList.add('hidden');
    btn.disabled = true;
    btn.textContent = '+ 监控';
    btn.classList.remove('added');
    return;
  }
  var inList = autoUiUsers.some(function (u) { return String(u.sec_uid) === sec; });
  btn.classList.remove('hidden');
  btn.disabled = false;
  btn.textContent = inList ? '已监控' : '+ 监控';
  btn.classList.toggle('added', inList);
  btn.title = inList ? '点击取消监控该作者' : '把当前作者加入自动监控列表';
}

async function toggleMonitorCurrent() {
  var info = (typeof getCurrentAuthorInfo === 'function') ? getCurrentAuthorInfo() : null;
  if (!info || !info.sec_uid) { showToast('当前没有可监控的作者', 'warn'); return; }
  var sec = String(info.sec_uid);
  var btn = document.getElementById('userMonitorBtn');
  if (btn) btn.disabled = true;
  var d = await loadAutoStatusForUi(true);
  if (!d) {
    showToast('读取监控列表失败，请稍后重试', 'err');
    syncMonitorBtn();
    return;
  }
  var users = Array.isArray(autoUiUsers) ? autoUiUsers.slice() : [];
  var found = users.find(function (u) { return String(u.sec_uid) === sec; });
  try {
    if (found) {
      var ok = await askConfirm({
        title: '取消监控',
        message: '确定取消监控 ' + (info.nickname || '该作者') + ' 吗？',
        foot: '已下载的文件不受影响；可随时在作者主页重新点「+ 监控」。',
        okText: '取消监控',
        danger: true
      });
      if (!ok) { syncMonitorBtn(); return; }
      var r = await api('/api/auto/users', {
        method: 'POST',
        body: JSON.stringify({ action: 'remove', sec_uid: sec })
      });
      if (r && r.ok === false) throw new Error(r.error || '操作失败');
      if (r && Array.isArray(r.users)) autoUiUsers = r.users;
      else autoUiUsers = users.filter(function (u) { return String(u.sec_uid) !== sec; });
      showToast('已取消监控');
    } else {
      var r2 = await api('/api/auto/users', {
        method: 'POST',
        body: JSON.stringify({ action: 'add', sec_uid: sec, nickname: info.nickname || '', avatar: info.avatar || '' })
      });
      if (r2 && r2.ok === false) throw new Error(r2.error || '操作失败');
      if (r2 && Array.isArray(r2.users)) autoUiUsers = r2.users;
      else autoUiUsers = users.concat([{ sec_uid: sec, nickname: info.nickname || '', avatar: info.avatar || '', enabled: true }]);
      showToast('已加入自动监控');
    }
    if (autoStatusData) autoStatusData.users = autoUiUsers;
    if (isAutoModalOpen() && autoStatusData) {
      renderAutoUsers();
      renderAutoStatusBox(autoStatusData);
      renderAutoLog(autoStatusData.log || []);
    }
  } catch (e) {
    showToast(e.message || '操作失败', 'err');
  } finally {
    syncMonitorBtn();
  }
}
