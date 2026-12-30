// app-sync.js - 网盘同步弹窗（百度网盘，复用 BLBLD 同步 UI，适配 DYD 的 api()/showToast()/askConfirm()）

var syncInfo = null;
var syncLogLastId = 0;
var syncLogSession = '';
var syncLogTimer = null;
var syncLogGeneration = 0;
var syncRunning = false;
var syncBusy = false;
var syncLastStatusAt = 0;
var SYNC_FAST_MS = 2000;
var SYNC_STATUS_EVERY_MS = 5000;

function isSyncModalOpen() {
  var m = document.getElementById('syncModal');
  return !!m && m.classList.contains('show');
}

async function openSyncModal() {
  var el = document.getElementById('syncModal');
  // 先取回服务端配置再打开弹窗：加载失败时不让用户面对空表单误保存覆盖
  var ok = await loadSyncStatus(true);
  if (!ok) { showToast('读取网盘同步设置失败，请稍后重试', 'err'); return; }
  if (typeof clearSettingsDirty === 'function') clearSettingsDirty('syncModal');
  if (el) el.classList.add('show');
  syncLogLastId = 0;
  syncLogSession = '';
  var box = document.getElementById('syncLog');
  if (box) box.innerHTML = '';
  syncLastStatusAt = Date.now();
  kickSyncLogPoll();
}

function closeSyncModal() {
  var el = document.getElementById('syncModal');
  if (el) el.classList.remove('show');
  stopSyncLogPolling();
  if (typeof clearSettingsDirty === 'function') clearSettingsDirty('syncModal');
}

// ---- 网盘同步实时日志轮询（弹窗打开时启动，关闭时停止）----
function scheduleSyncLog(gen) {
  if (gen === undefined) gen = ++syncLogGeneration;
  else if (gen !== syncLogGeneration) return;
  if (_dydAuthLost || !isSyncModalOpen()) return;
  syncPollOnce().finally(function () {
    if (_dydAuthLost || gen !== syncLogGeneration) return;
    if (!isSyncModalOpen()) return;
    syncLogTimer = setTimeout(function () { scheduleSyncLog(gen); }, SYNC_FAST_MS);
  });
}

async function syncPollOnce() {
  if (_dydAuthLost || document.hidden) return;
  try {
    await pollSyncLog();
    if (Date.now() - syncLastStatusAt >= SYNC_STATUS_EVERY_MS) {
      syncLastStatusAt = Date.now();
      await loadSyncStatus(false);
    }
  } catch (e) { /* 轮询失败忽略 */ }
}

function kickSyncLogPoll() {
  syncLogGeneration++;
  if (syncLogTimer) { clearTimeout(syncLogTimer); syncLogTimer = null; }
  scheduleSyncLog();
}

function stopSyncLogPolling() {
  syncLogGeneration++;
  if (syncLogTimer) { clearTimeout(syncLogTimer); syncLogTimer = null; }
}

async function pollSyncLog() {
  if (document.hidden) return;
  try {
    var d = await api('/api/sync/log?after=' + syncLogLastId);
    if (!d || d.ok === false) return;
    if (d.session_id) {
      if (syncLogSession && d.session_id !== syncLogSession) {
        syncLogLastId = 0;
        var box = document.getElementById('syncLog');
        if (box) box.innerHTML = '';
      }
      syncLogSession = d.session_id;
    }
    if (typeof d.last_id === 'number') syncLogLastId = d.last_id;
    syncRunning = !!d.running;
    syncBusy = !!d.busy;
    if (syncInfo) {
      if (d.progress) syncInfo.progress = d.progress;
      syncInfo.last_error = d.last_error || '';
      syncInfo.busy = syncBusy;
      syncInfo.running = syncRunning;
    }
    updateSyncRunIndicator();
    if (d.logs && d.logs.length) appendSyncLogs(d.logs);
  } catch (e) { /* 轮询失败忽略 */ }
}

function appendSyncLogs(logs) {
  var el = document.getElementById('syncLog');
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
  while (el.childNodes.length > 300) el.removeChild(el.firstChild);
  if (stickBottom) el.scrollTop = el.scrollHeight;
}

function updateSyncRunIndicator() {
  var pill = document.getElementById('syncRunPill');
  var txt = document.getElementById('syncRunText');
  if (!pill || !txt) return;
  // 四态：已关闭(off 灰) / 空闲(idle 蓝) / 同步中(running 绿) / 出错(err 红)
  var enabled = syncInfo
    ? (syncInfo.enabled !== undefined ? !!syncInfo.enabled : !!((syncInfo.config || {}).enabled))
    : true;
  var alive = syncInfo ? !!syncInfo.running : syncRunning;
  var hasErr = !!(syncInfo && syncInfo.last_error);
  var prog = (syncInfo && syncInfo.progress) || null;
  pill.classList.remove('running', 'idle', 'err', 'off');
  if (!syncInfo) {
    pill.classList.add('off');
    txt.textContent = '读取中…';
    pill.title = '正在读取网盘同步状态';
    return;
  }
  if (hasErr) {
    pill.classList.add('err');
    var e = String(syncInfo.last_error || '');
    txt.textContent = /授权|凭据|auth/i.test(e) ? '需要授权' : '同步出错';
    pill.title = e;
    return;
  }
  if (!enabled || !alive) {
    pill.classList.add('off');
    txt.textContent = !enabled ? '已关闭' : '未运行';
    pill.title = !enabled ? '自动同步未开启' : '同步线程未启动';
    return;
  }
  if (syncBusy) {
    pill.classList.add('running');
    var done = prog ? Number(prog.done || 0) : 0;
    var total = prog ? Number(prog.total || 0) : 0;
    if (total > 0) {
      txt.innerHTML = '同步中 <span class="run-count">' + done + '/' + total + '</span>';
      pill.title = prog.name ? ('正在上传：' + prog.name) : '正在同步';
    } else {
      txt.textContent = '同步中';
      pill.title = '正在扫描';
    }
    return;
  }
  pill.classList.add('idle');
  txt.textContent = '空闲';
  var last = syncInfo && syncInfo.last_scan;
  pill.title = last && last.ts
    ? ('上次同步：成功 ' + (last.uploaded || 0) + ' · 失败 ' + (last.failed || 0) + ' · 跳过 ' + (last.skipped || 0))
    : '已启用，等待下一轮扫描';
}

function clearSyncLog() {
  var el = document.getElementById('syncLog');
  if (el) el.innerHTML = '';
}

async function exportSyncLog() {
  var text = '';
  try {
    var d = await api('/api/sync/log/export');
    if (d && d.ok && typeof d.text === 'string') text = d.text;
  } catch (e) { /* 接口不可用时回退到当前可见 DOM */ }
  if (!text) {
    var el0 = document.getElementById('syncLog');
    text = el0 ? (el0.innerText || el0.textContent || '') : '';
  }
  var blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
  var url = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = url;
  a.download = 'sync-log-' + new Date().toISOString().replace(/[:.]/g, '-') + '.txt';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(function () { try { URL.revokeObjectURL(url); } catch (e) {} }, 1000);
}

function _fmtSize(n) {
  n = Number(n) || 0;
  if (n >= 1024 * 1024 * 1024) return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  if (n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
  if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
  return n + ' B';
}

// 同步记录行：状态用 SVG 图标 + 颜色表达
var _SYNC_MARKS = {
  done: { icon: 'check-circle', cls: 'sync-ok' },
  failed: { icon: 'x-circle', cls: 'sync-bad' },
  running: { icon: 'refresh', cls: 'sync-run' }
};

function _syncLine(text, cls, state) {
  var div = document.createElement('div');
  div.className = 'sync-line' + (cls ? ' ' + cls : '');
  var mark = _SYNC_MARKS[state];
  if (mark) {
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'i ' + mark.cls);
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#ic-' + mark.icon);
    svg.appendChild(use);
    div.appendChild(svg);
  }
  div.appendChild(document.createTextNode(text));
  return div;
}

async function loadSyncStatus(fillForm) {
  var box = document.getElementById('syncStatusBox');
  var recent = document.getElementById('syncRecent');
  var g = function (id) { return document.getElementById(id); };
  try {
    var s = await api('/api/sync/status');
    if (!s || s.ok === false) {
      if (box) box.textContent = (s && s.error) || '读取失败';
      return false;
    }
    syncInfo = s;
    syncBusy = !!s.busy;
    updateSyncRunIndicator();
    var cfg = s.config || {};
    // 只在首次打开时回填表单；轮询刷新状态时绝不能覆盖用户正在编辑、尚未保存的值。
    if (fillForm) {
      if (g('syncEnabled')) g('syncEnabled').checked = !!cfg.enabled;
      if (g('syncRemoteDir')) g('syncRemoteDir').value = cfg.remote_dir || 'douyin';
      if (g('syncSettle')) g('syncSettle').value = (cfg.settle_seconds === undefined || cfg.settle_seconds === null) ? 300 : cfg.settle_seconds;
      if (g('syncInterval')) g('syncInterval').value = cfg.interval_seconds || 60;
      if (g('syncSpeedLimit')) g('syncSpeedLimit').value = (cfg.upload_speed_limit === undefined || cfg.upload_speed_limit === null) ? 0 : cfg.upload_speed_limit;
      {
        var win = String(cfg.upload_window || '');
        var parts = win.split('-');
        if (g('syncWindowStart')) g('syncWindowStart').value = (parts[0] || '').trim();
        if (g('syncWindowEnd')) g('syncWindowEnd').value = (parts[1] || '').trim();
      }
      if (g('syncDeleteLocal')) g('syncDeleteLocal').checked = !!cfg.delete_local;
      // 旧接口兼容：优先 hours；若拿到旧版 days 则换算成小时
      var localHours = (cfg.local_retention_hours !== undefined && cfg.local_retention_hours !== null)
        ? cfg.local_retention_hours
        : ((cfg.local_retention_days === undefined || cfg.local_retention_days === null) ? 168 : Number(cfg.local_retention_days) * 24);
      var recHours = (cfg.record_retention_hours !== undefined && cfg.record_retention_hours !== null)
        ? cfg.record_retention_hours
        : ((cfg.record_retention_days === undefined || cfg.record_retention_days === null) ? 168 : Number(cfg.record_retention_days) * 24);
      if (g('syncRetention')) g('syncRetention').value = localHours;
      if (g('syncRecordRetention')) g('syncRecordRetention').value = recHours;
      if (typeof syncRetentionToggle === 'function') syncRetentionToggle();
      if (g('syncOnDup')) g('syncOnDup').value = cfg.on_dup || 'overwrite';
      if (g('syncRemoteHint')) {
        var rd = cfg.remote_display || ('/apps/blblbdy/' + (cfg.remote_dir || 'douyin'));
        g('syncRemoteHint').textContent = String(rd).replace(/^\/apps\/blblbdy\//, '');
      }
      if (g('syncMetaEnabled')) g('syncMetaEnabled').checked = cfg.meta_backup_enabled !== false;
      if (g('syncMetaInterval')) g('syncMetaInterval').value = cfg.meta_backup_interval_hours || 24;
      if (g('syncMetaHistory')) g('syncMetaHistory').checked = cfg.meta_backup_include_history !== false;
    }
    {
      var mb = s.meta_backup || {};
      var ms = document.getElementById('syncMetaStatus');
      if (ms) {
        if (!mb.enabled) ms.textContent = '自动备份已关闭';
        else if (mb.last_error) ms.textContent = '上次备份失败：' + mb.last_error;
        else if (mb.last_ts) {
          var dt0 = new Date(mb.last_ts * 1000);
          var mm0 = String(dt0.getMonth() + 1).padStart(2, '0');
          var dd0 = String(dt0.getDate()).padStart(2, '0');
          var hh0 = String(dt0.getHours()).padStart(2, '0');
          var mi0 = String(dt0.getMinutes()).padStart(2, '0');
          ms.textContent = '上次备份 ' + mm0 + '-' + dd0 + ' ' + hh0 + ':' + mi0
            + ' · ' + _fmtSize(mb.last_size || 0)
            + (mb.include_history ? ' · 含下载记录' : ' · 不含下载记录');
          ms.title = mb.last_file || '';
        } else {
          ms.textContent = '尚未备份（保存设置后按间隔自动备份，或点右侧立即备份）';
        }
      }
    }

    if (box) {
      box.textContent = '';
      var pill = function (text, cls) {
        var sp = document.createElement('span');
        sp.className = 'status-pill' + (cls ? ' ' + cls : '');
        var dot = document.createElement('i');
        dot.className = 'dot';
        sp.appendChild(dot);
        sp.appendChild(document.createTextNode(text));
        return sp;
      };
      var engine = s.engine || 'blblbdy';
      box.appendChild(pill(s.engine_ready ? (engine + ' 已就绪') : (engine + ' 未就绪'),
        s.engine_ready ? 'ok' : 'err'));
      box.appendChild(pill(s.authorized ? '网盘已连接' : '网盘未连接', s.authorized ? 'ok' : 'err'));
      box.appendChild(pill(cfg.enabled ? '自动同步已开启' : '自动同步已关闭', cfg.enabled ? 'ok' : 'off'));
      var c = s.counts || {};
      {
        var parts2 = ['已同步 ' + (c.done || 0)];
        var failed = Number(c.failed || 0);
        var pending = Number(c.pending || 0);
        var skippedN = Number(c.skipped || 0);
        if (failed > 0) parts2.push('失败 ' + failed);
        if (pending > 0) parts2.push('待传 ' + pending);
        if (skippedN > 0) parts2.push('跳过 ' + skippedN);
        box.appendChild(pill(parts2.join(' · '), failed > 0 ? 'err' : ''));
      }
      var last = s.last_scan || {};
      if (last.ts) {
        var dt = new Date(last.ts * 1000);
        var mm = String(dt.getMonth() + 1).padStart(2, '0');
        var dd = String(dt.getDate()).padStart(2, '0');
        var hh = String(dt.getHours()).padStart(2, '0');
        var mi = String(dt.getMinutes()).padStart(2, '0');
        var timeTxt = mm + '-' + dd + ' ' + hh + ':' + mi;
        var up = Number(last.uploaded || 0);
        var lastFailed = Number(last.failed || 0);
        var lastSkipped = Number(last.skipped || 0);
        var statTxt = up > 0 ? ('+' + up + ' 个') : '无新文件';
        if (lastFailed > 0) statTxt += ' · 失败 ' + lastFailed;
        if (lastSkipped > 0) statTxt += ' · 跳过 ' + lastSkipped;
        box.appendChild(pill('上次扫描 ' + timeTxt + '：' + statTxt,
          (last.error || lastFailed > 0) ? 'err' : ''));
      }
    }
    var authSec = document.getElementById('syncAuthSection');
    if (authSec) authSec.classList.toggle('done', !!s.authorized);
    if (recent) {
      recent.textContent = '';
      var list = s.recent || [];
      if (!list.length) recent.appendChild(_syncLine('暂无同步记录'));
      list.slice(0, 5).forEach(function (it) {
        var err = it.error ? (' · ' + it.error) : '';
        var st = (it.status === 'done' || it.status === 'skipped') ? 'done' : (it.status === 'failed' ? 'failed' : 'running');
        recent.appendChild(_syncLine(it.name + ' · ' + _fmtSize(it.size) + err,
          it.status === 'failed' ? 'sync-bad' : '', st));
      });
    }
    return true;
  } catch (e) {
    if (box) box.textContent = '读取失败: ' + (e.message || '网络异常');
    return false;
  }
}

async function syncResetFailed() {
  var okReset = await askConfirm({
    title: '重置失败记录',
    message: '重置所有失败的同步记录？',
    foot: '它们会在下一轮扫描时立即重新尝试上传。',
    okText: '重置'
  });
  if (!okReset) return;
  try {
    var d = await api('/api/sync/reset_failed', { method: 'POST', body: '{}' });
    if (!d || d.ok === false) { showToast((d && d.error) || '重置失败', 'err'); return; }
    showToast('已重置 ' + (d.reset || 0) + ' 条失败记录');
    loadSyncStatus(false);
  } catch (e) { showToast('重置失败: ' + (e.message || '网络异常'), 'err'); }
}

/* 「上传后删本地」勾选时才显示保留小时数，未勾选时整行禁用并置灰 */
function syncRetentionToggle() {
  var cb = document.getElementById('syncDeleteLocal');
  var rows = [
    document.getElementById('syncRetentionRow'),
    document.getElementById('syncRecordRetentionRow')
  ];
  var inps = [
    document.getElementById('syncRetention'),
    document.getElementById('syncRecordRetention')
  ];
  var on = !!(cb && cb.checked);
  rows.forEach(function (row) { if (row) row.style.opacity = on ? '1' : '0.45'; });
  inps.forEach(function (inp) { if (inp) inp.disabled = !on; });
}

// 汇总「上传时段」两个 time 选择框 → "HH:MM-HH:MM"（空 = 全天）
function _readSyncWindow() {
  var g = function (id) { return document.getElementById(id); };
  var a = g('syncWindowStart') ? (g('syncWindowStart').value || '').trim() : '';
  var b = g('syncWindowEnd') ? (g('syncWindowEnd').value || '').trim() : '';
  if (!a && !b) return '';
  if (!a || !b) return '';
  return a + '-' + b;
}

function clearSyncWindow() {
  var a = document.getElementById('syncWindowStart');
  var b = document.getElementById('syncWindowEnd');
  if (a) a.value = '';
  if (b) b.value = '';
}

async function saveSyncConfig() {
  var g = function (id) { return document.getElementById(id); };
  var wStart = g('syncWindowStart') ? (g('syncWindowStart').value || '').trim() : '';
  var wEnd = g('syncWindowEnd') ? (g('syncWindowEnd').value || '').trim() : '';
  if ((wStart && !wEnd) || (!wStart && wEnd)) {
    showToast('上传时段的开始和结束时间需同时填写，或都留空', 'warn');
    return;
  }
  var hoursValue = function (id, dflt) {
    var el = g(id);
    var n = el ? parseInt(el.value, 10) : NaN;
    return Number.isFinite(n) ? Math.max(0, Math.min(8760, n)) : dflt;
  };
  var payload = {
    enabled: !!(g('syncEnabled') && g('syncEnabled').checked),
    remote_dir: g('syncRemoteDir') ? g('syncRemoteDir').value.trim() : '',
    settle_seconds: g('syncSettle') ? (function () {
      var n = parseInt(g('syncSettle').value, 10);
      return Number.isFinite(n) ? Math.max(0, Math.min(3600, n)) : 300;
    })() : 300,
    interval_seconds: g('syncInterval') ? (parseInt(g('syncInterval').value, 10) || 60) : 60,
    upload_speed_limit: g('syncSpeedLimit') ? Math.max(0, Math.min(102400, parseInt(g('syncSpeedLimit').value, 10) || 0)) : 0,
    upload_window: _readSyncWindow(),
    delete_local: !!(g('syncDeleteLocal') && g('syncDeleteLocal').checked),
    local_retention_hours: hoursValue('syncRetention', 168),
    record_retention_hours: hoursValue('syncRecordRetention', 168),
    on_dup: g('syncOnDup') ? g('syncOnDup').value : 'overwrite',
    meta_backup_enabled: !!(g('syncMetaEnabled') && g('syncMetaEnabled').checked),
    meta_backup_interval_hours: g('syncMetaInterval') ? Math.max(1, Math.min(168, parseInt(g('syncMetaInterval').value, 10) || 24)) : 24,
    meta_backup_include_history: !!(g('syncMetaHistory') && g('syncMetaHistory').checked)
  };
  try {
    var d = await api('/api/sync/config', { method: 'POST', body: JSON.stringify(payload) });
    if (!d || d.ok === false) { showToast((d && d.error) || '保存失败', 'err'); return; }
    if (typeof clearSettingsDirty === 'function') clearSettingsDirty('syncModal');
    showToast(d.config && d.config.enabled ? '已保存，自动同步已开启' : '已保存');
    closeSyncModal();
  } catch (e) {
    showToast('保存失败: ' + (e.message || '网络异常'), 'err');
  }
}

async function syncScanNow() {
  try {
    var d = await api('/api/sync/scan', { method: 'POST', body: '{}' });
    var ok = !!(d && d.ok);
    showToast(ok ? '已触发一次性扫描（不受自动同步开关限制），稍后刷新查看结果'
      : ((d && d.error) || '扫描失败'), ok ? 'ok' : 'err');
    if (ok) setTimeout(function () { loadSyncStatus(false); }, 4000);
  } catch (e) {
    showToast('扫描失败: ' + (e.message || '网络异常'), 'err');
  }
}

async function syncBackupNow(btn) {
  if (btn) { btn.disabled = true; btn.textContent = '备份中…'; }
  try {
    var d = await api('/api/sync/backup_now', { method: 'POST', body: '{}' });
    if (!d || d.ok === false) {
      showToast('备份失败: ' + ((d && d.error) || '未知错误'), 'err');
    } else if (d.skipped) {
      showToast('备份内容未变化，已跳过上传');
    } else {
      showToast('设置与下载记录已备份（' + _fmtSize(d.size || 0)
        + (d.history_count ? '，' + d.history_count + ' 条记录' : '') + '）');
    }
    loadSyncStatus(false);
  } catch (e) {
    showToast('备份失败: ' + (e.message || '网络异常'), 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '立即备份到网盘'; }
  }
}

async function syncRestoreBackup(btn) {
  var ok = await askConfirm({
    title: '从百度网盘恢复最新备份',
    message: '将从百度网盘下载最新的设置与下载记录备份并应用，恢复前会自动保存当前数据库快照。',
    lines: [
      '会恢复：下载设置、自动监控、网盘同步配置、作者目录映射、下载记录（按现有记录去重追加）',
      '不会恢复：百度网盘应用/授权凭据',
      '当前设置会被备份中的值覆盖'
    ],
    foot: '恢复完成后建议刷新页面；如登录凭据变化会下发新令牌。',
    okText: '恢复',
    danger: true
  });
  if (!ok) return;
  if (btn) { btn.disabled = true; btn.textContent = '恢复中…'; }
  try {
    var d = await api('/api/sync/restore_backup', { method: 'POST', body: '{}' });
    if (!d || d.ok === false) {
      showToast('恢复失败: ' + ((d && d.error) || '未知错误'), 'err');
      return;
    }
    var parts = [];
    if (d.config_imported) parts.push('设置 ' + d.config_imported + ' 项');
    if (d.auto_users_imported) parts.push('监控作者 ' + d.auto_users_imported + ' 个');
    if (d.authors_imported || d.authors_updated) parts.push('作者目录 ' + ((d.authors_imported || 0) + (d.authors_updated || 0)) + ' 条');
    if (d.history_imported || d.history_updated) parts.push('历史新增 ' + (d.history_imported || 0) + ' / 更新 ' + (d.history_updated || 0));
    if (d.token && typeof setToken === 'function') setToken(d.token);
    if (d.user) window.__loginUser = d.user;
    showToast('恢复完成' + (parts.length ? '：' + parts.join('；') : ''), 'ok');
    await loadSyncStatus(false);
    if (typeof loadAutoStatusForUi === 'function') loadAutoStatusForUi(true);
    if (typeof refreshDownloadedIndex === 'function') {
      try { await refreshDownloadedIndex(); } catch (e) {}
    }
    if (typeof renderCurrentItems === 'function') renderCurrentItems();
    if (typeof loadSelfProfile === 'function') {
      try { loadSelfProfile(false); } catch (e) {}
    }
  } catch (e) {
    showToast('恢复失败: ' + (e.message || '网络异常'), 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '从网盘恢复最新备份'; }
  }
}

async function syncAuthStart() {
  try {
    var d = await api('/api/sync/auth_url');
    if (!d || !d.ok) { showToast((d && d.error) || '获取授权链接失败', 'err'); return; }
    if (d.url) window.open(d.url, '_blank', 'noopener');
    var codeEl = document.getElementById('syncAuthCode');
    if (codeEl) codeEl.focus();
    showToast('已打开授权页：登录后复制授权码，粘贴到输入框再提交');
  } catch (e) {
    showToast('获取授权链接失败: ' + (e.message || '网络异常'), 'err');
  }
}

async function syncAuthSubmit() {
  var el = document.getElementById('syncAuthCode');
  var code = el ? el.value.trim() : '';
  if (!code) { showToast('请先粘贴授权码', 'warn'); return; }
  try {
    var d = await api('/api/sync/auth_code', { method: 'POST', body: JSON.stringify({ code: code }) });
    if (!d || d.ok === false) { showToast((d && d.error) || '授权失败', 'err'); return; }
    showToast(d.message || '授权成功');
    if (el) el.value = '';
    loadSyncStatus(false);
  } catch (e) {
    showToast('授权失败: ' + (e.message || '网络异常'), 'err');
  }
}

async function syncAuthChange() {
  var okChange = await askConfirm({
    title: '更换网盘账号',
    message: '更换账号会清除当前的百度网盘授权凭据。',
    lines: ['需要重新走一遍授权流程（打开授权页 / 粘贴授权码）'],
    okText: '更换',
    danger: true
  });
  if (!okChange) return;
  try {
    var d = await api('/api/sync/reset_auth', { method: 'POST', body: '{}' });
    if (!d || d.ok === false) { showToast((d && d.error) || '清除授权失败', 'err'); return; }
    showToast(d.removed ? '已清除旧的授权凭据，请重新授权' : '当前没有已保存的授权凭据，请直接授权');
    var sec = document.getElementById('syncAuthSection');
    if (sec) sec.classList.remove('done');
    var code = document.getElementById('syncAuthCode');
    if (code) { code.value = ''; code.focus(); }
    loadSyncStatus(false);
  } catch (e) {
    showToast('清除授权失败: ' + (e.message || '网络异常'), 'err');
  }
}
