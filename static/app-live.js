// app-live.js - 直播录制弹窗（开始录制、会话列表、状态轮询）

var liveStatusData = null;
var livePollTimer = null;
var livePollGen = 0;
var liveStarting = false;
var LIVE_POLL_FAST_MS = 2500;
var LIVE_POLL_IDLE_MS = 30000;
var liveSessionsBySec = {};
var LIVE_STATUS_TEXT = { recording: '录制中', stopping: '停止中', done: '已结束', error: '失败' };
var liveLogLastId = 0;
var liveFormFilled = false;

function isLiveModalOpen() {
  var m = document.getElementById('liveModal');
  return !!m && m.classList.contains('show');
}

function openLiveModal() {
  var el = document.getElementById('liveModal');
  if (el) el.classList.add('show');
  var box = document.getElementById('liveSessionsBox');
  if (box && !liveStatusData) box.innerHTML = '<div class="live-empty">加载中…</div>';
  liveLogLastId = 0;
  liveFormFilled = false;
  var logEl = document.getElementById('liveLog');
  if (logEl) logEl.innerHTML = '';
  if (liveStatusData) {
    if (liveStatusData.config) fillLiveForm(liveStatusData.config);
    updateLiveCfgState(liveStatusData.config || {});
    renderLiveStatusBox(liveStatusData);
    renderLiveSessions(liveStatusData);
  }
  kickLivePoll();
}

function closeLiveModal() {
  var el = document.getElementById('liveModal');
  if (el) el.classList.remove('show');
  if (typeof clearSettingsDirty === 'function') clearSettingsDirty('liveModal');
}

function hasActiveLiveSessions() {
  try {
    var d = liveStatusData;
    if (d && Array.isArray(d.sessions) && d.sessions.length) {
      return d.sessions.some(function (s) {
        return s && (s.status === 'recording' || s.status === 'stopping');
      });
    }
    return Object.keys(liveSessionsBySec || {}).some(function (k) {
      var s = liveSessionsBySec[k] || {};
      return s.status === 'recording' || s.status === 'stopping';
    });
  } catch (e) { return false; }
}

function livePollTick(gen) {
  if (_dydAuthLost || gen !== livePollGen) return;
  var next = function () {
    if (_dydAuthLost || gen !== livePollGen) return;
    var active = hasActiveLiveSessions();
    var delay = document.hidden ? LIVE_POLL_IDLE_MS
      : ((isLiveModalOpen() || active) ? LIVE_POLL_FAST_MS : LIVE_POLL_IDLE_MS);
    livePollTimer = setTimeout(function () { livePollTick(gen); }, delay);
  };
  if (document.hidden) {
    next();
    return;
  }
  pollLiveStatus().then(function () {
    if (gen !== livePollGen) return;
    if (isLiveModalOpen()) return pollLiveLog();
  }).then(next, next);
}

function startLivePoll() {
  if (livePollTimer || _dydAuthLost) return;
  if (!window._dydLiveVisBound) {
    window._dydLiveVisBound = true;
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) kickLivePoll();
    });
  }
  var gen = ++livePollGen;
  livePollTick(gen);
}

function kickLivePoll() {
  if (_dydAuthLost) return;
  livePollGen++;
  if (livePollTimer) { clearTimeout(livePollTimer); livePollTimer = null; }
  livePollTick(livePollGen);
}

function stopLivePoll() {
  livePollGen++;
  if (livePollTimer) { clearTimeout(livePollTimer); livePollTimer = null; }
}

async function pollLiveLog() {
  try {
    var d = await api('/api/live/log?after=' + liveLogLastId);
    if (!d || d.ok === false) return;
    if (typeof d.last_id === 'number') liveLogLastId = d.last_id;
    if (d.logs && d.logs.length) appendLiveLogs(d.logs);
  } catch (e) { /* 轮询失败忽略 */ }
}

function appendLiveLogs(logs) {
  var el = document.getElementById('liveLog');
  if (!el) return;
  var stickBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  var frag = document.createDocumentFragment();
  for (var i = 0; i < logs.length; i++) {
    var l = logs[i] || {};
    var div = document.createElement('div');
    div.style.color = l.level === 'error' ? '#ff7b72' : (l.level === 'warn' ? '#d29922' : '#9da7b3');
    var ts = '';
    if (l.ts) { try { ts = new Date(l.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false }); } catch (e) {} }
    div.textContent = (ts ? '[' + ts + '] ' : '') + (l.text || '');
    frag.appendChild(div);
  }
  el.appendChild(frag);
  while (el.childNodes.length > 200) el.removeChild(el.firstChild);
  if (stickBottom) el.scrollTop = el.scrollHeight;
}

function clearLiveLogDisplay() {
  var el = document.getElementById('liveLog');
  if (el) el.innerHTML = '';
}

async function pollLiveStatus() {
  try {
    var d = await api('/api/live/status');
    if (!d || d.ok === false) throw new Error((d && d.error) || '读取直播状态失败');
    liveStatusData = d;
    var map = {};
    (d.sessions || []).forEach(function (s) {
      var sec = s && s.auto_uid ? String(s.auto_uid) : '';
      if (sec && (s.status === 'recording' || s.status === 'stopping')) map[sec] = s;
    });
    var old = liveSessionsBySec || {};
    var changed = Object.keys(old).length !== Object.keys(map).length
      || Object.keys(map).some(function (k) {
        var a = map[k], b = old[k];
        return !b || String(a.status || '') !== String(b.status || '');
      });
    liveSessionsBySec = map;
    updateLiveCfgState(d.config || {});
    renderLiveStatusBox(d);
    if (isLiveModalOpen()) {
      if (!liveFormFilled && d.config) fillLiveForm(d.config);
      renderLiveSessions(d);
    }
    if (changed && typeof isAutoModalOpen === 'function'
        && isAutoModalOpen() && typeof renderAutoUsers === 'function') {
      renderAutoUsers();
    }
  } catch (e) {
    var box = document.getElementById('liveStatusBox');
    if (box && !liveStatusData) {
      box.innerHTML = '<span class="status-pill err"><i class="dot"></i>读取状态失败</span>';
    }
  }
}

function fillLiveForm(c) {
  if (!c) return;
  var g = function (id) { return document.getElementById(id); };
  if (g('liveEnabled')) g('liveEnabled').checked = !!c.live_record_enabled;
  if (g('liveQn')) g('liveQn').value = String(c.live_qn || 10000);
  if (g('liveSegment')) g('liveSegment').value = String(c.live_segment_minutes == null ? 30 : c.live_segment_minutes);
  if (g('liveDelay')) g('liveDelay').value = String(c.live_reconnect_delay == null ? 30 : c.live_reconnect_delay);
  if (g('liveMaxRetry')) g('liveMaxRetry').value = String(c.live_max_retry == null ? 10 : c.live_max_retry);
  updateLiveCfgState(c);
  liveFormFilled = true;
}

function updateLiveCfgState(c) {
  var st = document.getElementById('liveCfgState');
  if (!st) return;
  var on = !!(c && c.live_record_enabled);
  st.textContent = on ? '已开启' : '已关闭';
  st.classList.toggle('ok', on);
  st.classList.toggle('off', !on);
}

async function saveLiveConfig() {
  var g = function (id) { return document.getElementById(id); };
  var intOr = function (v, d) {
    var n = parseInt(v, 10);
    return isNaN(n) ? d : n;
  };
  var payload = {
    live_record_enabled: !!(g('liveEnabled') && g('liveEnabled').checked),
    live_qn: intOr((g('liveQn') || {}).value, 10000),
    live_segment_minutes: Math.max(0, Math.min(360, intOr((g('liveSegment') || {}).value, 30))),
    live_reconnect_delay: Math.max(5, Math.min(600, intOr((g('liveDelay') || {}).value, 30))),
    live_max_retry: Math.max(0, Math.min(100, intOr((g('liveMaxRetry') || {}).value, 10)))
  };
  var btn = g('liveSaveBtn');
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  try {
    var d = await api('/api/live/config', { method: 'POST', body: JSON.stringify(payload) });
    if (!d || d.ok === false) throw new Error((d && d.error) || '保存失败');
    if (d.config) {
      liveStatusData = Object.assign({}, liveStatusData || {}, { config: d.config });
      fillLiveForm(d.config);
    }
    if (typeof clearSettingsDirty === 'function') clearSettingsDirty('liveModal');
    if (d.stopped) showToast('录播总开关已关闭，已停止 ' + d.stopped + ' 个录制会话', 'warn');
    else showToast('直播录制设置已保存');
    await pollLiveStatus();
  } catch (e) {
    showToast(e.message || '保存失败', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '保存设置'; }
  }
}

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n >= 1024 * 1024 * 1024) return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
  if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
  return n + ' B';
}

function renderLiveStatusBox(d) {
  var box = document.getElementById('liveStatusBox');
  if (!box) return;
  d = d || {};
  var cfg = d.config || {};
  var sessions = Array.isArray(d.sessions) ? d.sessions : [];
  var active = (typeof d.active === 'number') ? d.active : sessions.filter(function (s) {
    return s && (s.status === 'recording' || s.status === 'stopping');
  }).length;
  var recording = sessions.filter(function (s) { return s && s.status === 'recording'; }).length;
  var totalSize = sessions.reduce(function (a, s) { return a + (Number(s && s.size) || 0); }, 0);
  var pill = function (text, cls) {
    return '<span class="status-pill' + (cls ? ' ' + cls : '') + '"><i class="dot"></i>' + escapeHtml(text) + '</span>';
  };
  var html = [];
  html.push(cfg.live_record_enabled ? pill('录播总开关已开启', 'ok') : pill('录播总开关已关闭', 'off'));
  html.push(recording > 0 ? pill('录制中 ' + recording, 'running') : pill('空闲', 'idle'));
  html.push(pill('进行中会话 ' + active, active > 0 ? 'idle' : 'off'));
  if (sessions.length) html.push(pill('共 ' + sessions.length + ' 个会话 · ' + fmtBytes(totalSize)));
  box.innerHTML = html.join('');
}

function renderLiveSessions(d) {
  var box = document.getElementById('liveSessionsBox');
  if (!box) return;
  d = d || {};
  var sessions = Array.isArray(d.sessions) ? d.sessions.slice() : [];
  sessions.sort(function (a, b) { return (Number(b.started_at) || 0) - (Number(a.started_at) || 0); });
  if (!sessions.length) {
    box.innerHTML = '<div class="live-empty"><div class="live-empty-title">暂无录制任务</div>' +
      '<ol class="live-empty-steps">' +
        '<li>在浏览器打开主播直播间，复制地址栏链接</li>' +
        '<li>粘贴到上方输入框，点「开始录制」</li>' +
        '<li>仅主播正在开播时可录制</li>' +
      '</ol></div>';
    return;
  }
  box.innerHTML = sessions.map(function (s) {
    var st = s.status || 'done';
    var stText = LIVE_STATUS_TEXT[st] || st;
    var stCls = st === 'recording' ? 'running' : (st === 'stopping' ? 'idle' : (st === 'error' ? 'err' : 'off'));
    var sizeTxt = fmtBytes(s.size || 0);
    var started = s.started_at ? fmtDateTime(s.started_at) : '-';
    var stopped = s.stopped_at ? fmtDateTime(s.stopped_at) : '';
    var id = String(s.id || '');
    var stopBtn = st === 'recording'
      ? '<button class="btn-text" data-id="' + escapeAttr(id) + '" onclick="liveStop(this.dataset.id)">停止</button>'
      : (st === 'stopping' ? '<span class="date-hint">停止中…</span>' : '');
    var title = s.title || '（无标题直播）';
    var author = s.author || '';
    var room = s.room_id || '';
    var fileName = '';
    if (s.file) {
      var bits = String(s.file).split(/[\\/]/);
      fileName = bits[bits.length - 1] || String(s.file);
    }
    var fileTxt = fileName ? '<div class="live-sub" title="' + escapeAttr(String(s.file)) + '">文件：' + escapeHtml(fileName) + '</div>' : '';
    var errTxt = s.error ? '<div class="live-err">' + escapeHtml(String(s.error)) + '</div>' : '';
    return '<div class="live-session" data-live-id="' + escapeAttr(id) + '">' +
      '<div class="live-session-head">' +
        '<span class="status-pill ' + stCls + '"><i class="dot"></i>' + escapeHtml(stText) + '</span>' +
        '<span class="live-uname">' + escapeHtml(author || title) + '</span>' +
        (room ? '<span class="live-uid">房间 ' + escapeHtml(String(room)) + '</span>' : '') +
        '<span class="live-meta">' + escapeHtml(sizeTxt) + '</span>' +
        '<span class="live-actions">' + stopBtn + '</span>' +
      '</div>' +
      '<div class="live-title-line" title="' + escapeAttr(title) + '">' + escapeHtml(title) + '</div>' +
      '<div class="live-sub">开始：' + escapeHtml(started) + (stopped ? ' · 结束：' + escapeHtml(stopped) : '') + '</div>' +
      fileTxt +
      errTxt +
    '</div>';
  }).join('');
}

async function liveStart() {
  if (liveStarting) return;
  var input = document.getElementById('liveUrlInput');
  var url = input ? input.value.trim() : '';
  if (!url) {
    showToast('请输入直播间链接，如 https://live.douyin.com/房间号', 'warn');
    if (input) { try { input.focus(); } catch (e) {} }
    return;
  }
  if (!/^https?:\/\//i.test(url)) {
    showToast('直播间链接需以 http:// 或 https:// 开头', 'warn');
    return;
  }
  liveStarting = true;
  var btn = document.getElementById('liveStartBtn');
  if (btn) { btn.disabled = true; btn.textContent = '获取直播流…'; }
  try {
    var d = await api('/api/live/start', { method: 'POST', body: JSON.stringify({ url: url }) });
    if (d && d.ok === false) throw new Error(d.error || '开始录制失败');
    if (input) input.value = '';
    showToast('已开始录制');
    await pollLiveStatus();
  } catch (e) {
    showToast(e.message || '开始录制失败', 'err');
  } finally {
    liveStarting = false;
    if (btn) { btn.disabled = false; btn.textContent = '开始录制'; }
  }
}

async function liveStop(id) {
  id = String(id || '');
  if (!id) return;
  try {
    var d = await api('/api/live/stop', { method: 'POST', body: JSON.stringify({ id: id }) });
    if (d && d.ok === false) throw new Error(d.error || '停止失败');
    showToast('已发送停止请求');
    await pollLiveStatus();
  } catch (e) {
    showToast(e.message || '停止录制失败', 'err');
  }
}
