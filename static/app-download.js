// app-download.js - 提交下载、批量下载、底部任务面板与状态轮询

var downloadTasks = {};
var pollTimer = null;
var polling = false;
var prevActive = 0;
var prevStatuses = {};
var taskVersions = {};
var DL_PANEL_KEY = 'dydl_dl_panel_collapsed';
var DL_STATUS_TEXT = { queued: '排队中', downloading: '下载中', done: '已完成', error: '失败', cancelled: '已取消' };

// ==================== 下载面板 ====================
function initDownloadPanelPref() {
  var p = document.getElementById('downloadPanel');
  if (!p) return;
  var saved = '';
  try { saved = localStorage.getItem(DL_PANEL_KEY) || ''; } catch (e) {}
  if (saved === '0') p.classList.remove('collapsed');
  else p.classList.add('collapsed');
  var header = p.querySelector('.panel-header');
  if (header) header.setAttribute('aria-expanded', p.classList.contains('collapsed') ? 'false' : 'true');
}
function setDownloadPanelOpen(open) {
  var p = document.getElementById('downloadPanel');
  if (!p) return;
  p.classList.toggle('collapsed', !open);
  var header = p.querySelector('.panel-header');
  if (header) header.setAttribute('aria-expanded', open ? 'true' : 'false');
  try { localStorage.setItem(DL_PANEL_KEY, open ? '0' : '1'); } catch (e) {}
}
function toggleDownloadPanel() {
  var p = document.getElementById('downloadPanel');
  if (!p) return;
  setDownloadPanelOpen(p.classList.contains('collapsed'));
}

function _dlStatsHtml(tasks) {
  if (!tasks.length) return '<span class="idle">空闲</span>';
  var run = 0, queued = 0, ok = 0, err = 0, cancelled = 0;
  tasks.forEach(function (t) {
    if (t.status === 'queued') queued++;
    else if (t.status === 'done') ok++;
    else if (t.status === 'error') err++;
    else if (t.status === 'cancelled') cancelled++;
    else if (t.status === 'downloading') run++;
  });
  return '<span class="run">进行 ' + run + '</span>' +
    (queued ? '<span class="que">排队 ' + queued + '</span>' : '') +
    '<span class="ok">成功 ' + ok + '</span>' +
    '<span class="err">失败 ' + err + '</span>' +
    (cancelled ? '<span class="cancelled">取消 ' + cancelled + '</span>' : '');
}

function _dlItemHtml(t) {
  var st = t.status || 'queued';
  var pct = Math.max(0, Math.min(100, Number(t.progress) || 0));
  var title = t.title || t.message || '无标题';
  var author = t.author || '';
  var stText = DL_STATUS_TEXT[st] || st;
  if (st === 'downloading') stText += ' · ' + pct + '%';
  var action = '';
  if (st === 'queued' || st === 'downloading') {
    action = '<button class="dl-btn cancel" title="取消" data-id="' + escapeAttr(t.task_id) + '" onclick="cancelTask(this.dataset.id)"><svg class="i"><use href="#ic-x"/></svg></button>';
  } else if (st === 'error' || st === 'cancelled') {
    action = '<button class="dl-btn retry" title="重试" data-id="' + escapeAttr(t.task_id) + '" onclick="retryTask(this)"><svg class="i"><use href="#ic-refresh"/></svg></button>';
  }
  var errHtml = '';
  if (st === 'error') {
    errHtml = '<div class="dl-err-block"><div class="dl-err">' + escapeHtml(String(t.message || '下载失败').replace(/^下载失败[:：]\s*/, '')) + '</div></div>';
  } else if (st === 'cancelled') {
    errHtml = '<div class="dl-err-block"><div class="dl-err cancelled">已被用户取消</div></div>';
  }
  var bar = (st === 'downloading')
    ? '<div class="dl-bar"><div class="dl-bar-fill downloading" style="width:' + pct + '%"></div></div>'
    : '';
  return '<div class="dl-item ' + escapeAttr(st) + '" data-task-id="' + escapeAttr(t.task_id) + '">' +
    '<div class="dl-row"><span class="dl-msg" title="' + escapeAttr(title) + '">' + escapeHtml(title) + '</span>' +
      '<span class="dl-qn-slot"></span><span class="dl-action-slot">' + action + '</span></div>' +
    '<div class="dl-meta"><span class="dl-up">' + escapeHtml(author) + '</span>' +
      '<span class="dl-st">' + escapeHtml(stText) + '</span>' +
      '<span class="dl-time">' + escapeHtml(fmtDateTime(t.created_at || 0)) + '</span></div>' +
    '<div class="dl-err-slot">' + errHtml + '</div>' +
    '<div class="dl-bar-slot">' + bar + '</div>' +
  '</div>';
}

function renderDownloadPanel() {
  var list = document.getElementById('downloadList');
  var statsEl = document.getElementById('dlStats');
  var tasks = Object.keys(downloadTasks).map(function (k) { return downloadTasks[k]; });
  if (statsEl) statsEl.innerHTML = _dlStatsHtml(tasks);
  if (!list) return;
  if (!tasks.length) {
    list.innerHTML = '<div style="text-align:center;color:#7d8590;padding:20px;">暂无下载任务</div>';
    return;
  }
  var rank = { queued: 0, downloading: 1, done: 4, error: 5, cancelled: 6 };
  tasks.sort(function (a, b) {
    var ra = rank[a.status] == null ? 9 : rank[a.status];
    var rb = rank[b.status] == null ? 9 : rank[b.status];
    if (ra !== rb) return ra - rb;
    return (Number(b.created_at) || 0) - (Number(a.created_at) || 0);
  });
  list.innerHTML = tasks.map(_dlItemHtml).join('');
}

async function pollStatus() {
  if (polling) return;
  polling = true;
  try {
    var since = Object.keys(taskVersions).length ? encodeURIComponent(JSON.stringify(taskVersions)) : '';
    var d = await api('/api/status' + (since ? ('?since=' + since) : ''));
    if (d.changed && typeof d.changed === 'object') {
      var removedIds = Array.isArray(d.removed) ? d.removed : Object.keys(d.removed || {});
      removedIds.forEach(function (tid) { delete downloadTasks[tid]; });
      Object.keys(d.changed).forEach(function (tid) { downloadTasks[tid] = d.changed[tid]; });
      taskVersions = d.versions || {};
    } else {
      var list = d.tasks || [];
      var map = {};
      list.forEach(function (t) { map[t.task_id] = t; });
      downloadTasks = map;
      taskVersions = d.versions || {};
    }
    var list = Object.keys(downloadTasks).map(function (k) { return downloadTasks[k]; });
    var newDone = false;
    var changes = { ok: 0, err: 0, cancelled: 0 };
    list.forEach(function (t) {
      var old = prevStatuses[t.task_id];
      if (old && old !== t.status) {
        if (t.status === 'done') { changes.ok++; newDone = true; }
        else if (t.status === 'error') changes.err++;
        else if (t.status === 'cancelled') changes.cancelled++;
      }
      if (t.status === 'done') {
        var local = downloadTasks[t.task_id];
        if (local && local.status !== 'done') newDone = true;
      }
    });
    var active = list.filter(function (t) { return t.status === 'queued' || t.status === 'downloading'; }).length;
    if (prevActive > 0 && active === 0 && (changes.ok + changes.err + changes.cancelled) > 0) {
      showToast('下载完成 · 成功 ' + changes.ok + ' · 失败 ' + changes.err +
        (changes.cancelled ? ' · 取消 ' + changes.cancelled : ''), changes.err ? 'warn' : 'ok');
    }
    prevActive = active;
    var ps = {};
    list.forEach(function (t) { ps[t.task_id] = t.status; });
    prevStatuses = ps;
    renderDownloadPanel();
    if (newDone) {
      await refreshDownloadedIndex();
      if (parsedItems.length) renderCurrentItems();
      var hv = document.getElementById('historyView');
      if (hv && !hv.classList.contains('hidden') && typeof loadHistoryPage === 'function') {
        loadHistoryPage(historyPage);
      }
    }
  } catch (e) {
    // 轮询失败不打断页面（网络抖动/重启中）
  } finally {
    polling = false;
  }
}

function _hasActiveTasks() {
  return Object.keys(downloadTasks).some(function (k) {
    var st = downloadTasks[k].status;
    return st === 'queued' || st === 'downloading';
  });
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (document.hidden) { pollTimer = null; return; }
  var delay = _hasActiveTasks() ? 1500 : 8000;
  pollTimer = setTimeout(async function () {
    await pollStatus();
    schedulePoll();
  }, delay);
}

function startPolling() {
  if (pollTimer) return;
  if (!window._dydPollVisBound) {
    window._dydPollVisBound = true;
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        clearTimeout(pollTimer);
        pollTimer = null;
      } else {
        pollTimer = null;
        startPolling();
      }
    });
  }
  if (document.hidden) return;
  pollStatus().then(schedulePoll);
}

function stopPolling() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  polling = false;
}

function kickStatusPoll() {
  pollStatus().then(schedulePoll);
}

async function cancelTask(taskId) {
  try {
    var d = await api('/api/cancel', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    if (!d.ok) { showToast('取消失败（任务可能已结束）', 'warn'); kickStatusPoll(); return; }
    kickStatusPoll();
  } catch (e) {
    showToast(e.message || '取消请求失败', 'err');
  }
}

async function retryTask(btn) {
  var taskId = (btn && btn.dataset ? btn.dataset.id : '') || (typeof btn === 'string' ? btn : '');
  if (!taskId) return;
  if (btn && btn.dataset) {
    if (btn.dataset.retrying === '1') return;
    btn.dataset.retrying = '1';
    btn.disabled = true;
  }
  try {
    await api('/api/retry', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    kickStatusPoll();
  } catch (e) {
    showToast(e.message || '重试失败', 'err');
    if (btn && btn.dataset) {
      btn.dataset.retrying = '';
      btn.disabled = false;
    }
  }
}

async function clearTasks() {
  try {
    var d = await api('/api/tasks/clear', { method: 'POST', body: '{}' });
    if (d.removed) showToast('已清理 ' + d.removed + ' 个已结束任务');
    kickStatusPoll();
  } catch (e) {
    showToast(e.message || '清空失败', 'err');
  }
}

// ==================== 提交下载 ====================
async function _submitItem(it, force) {
  var id = String(it.aweme_id || '');
  var url = itemUrl(it);
  if (!url) throw new Error('缺少原始链接');
  var d = await api('/api/download', {
    method: 'POST', body: JSON.stringify({ url: url, force: !!force, aweme_id: id })
  });
  if (d.already_downloaded) { downloadedSet.add(id); return 'already_downloaded'; }
  if (d.already_active) return 'already_active';
  return 'queued';
}

async function downloadItem(id) {
  id = String(id || '');
  var it = parsedItems.find(function (x) { return String(x.aweme_id) === id; });
  if (!it) { showToast('作品不存在，请重新解析', 'warn'); return; }
  try {
    var res = await _submitItem(it, false);
    if (res === 'already_downloaded') showToast('该作品已下载过', 'warn');
    else if (res === 'already_active') showToast('已有相同下载任务在进行', 'warn');
    else { showToast('已加入下载队列'); setDownloadPanelOpen(true); }
    kickStatusPoll();
    renderCurrentItems();
  } catch (e) {
    showToast(e.message || '提交下载失败', 'err');
  }
}

async function _submitMany(items, label) {
  if (!items.length) { showToast('没有可下载的作品', 'warn'); return; }
  batchSubmitting = true;
  updateSelectedCount();
  var ok = 0, failed = 0, skipped = 0;
  var btn = document.getElementById('batchBtn');
  if (btn) btn.textContent = '提交中…';
  for (var i = 0; i < items.length; i++) {
    var it = items[i];
    var id = String(it.aweme_id || '');
    try {
      var res = await _submitItem(it, false);
      if (res === 'queued') { ok++; selectedIds.delete(id); }
      else if (res === 'already_downloaded') { downloadedSet.add(id); skipped++; selectedIds.delete(id); }
      else { skipped++; selectedIds.delete(id); }
    } catch (e) {
      failed++;
    }
  }
  batchSubmitting = false;
  if (btn) btn.textContent = '批量下载';
  if (ok > 0) setDownloadPanelOpen(true);
  kickStatusPoll();
  renderCurrentItems();
  var msg = label + '：已提交 ' + ok + ' 个';
  if (skipped) msg += '，跳过 ' + skipped + ' 个';
  if (failed) msg += '，失败 ' + failed + ' 个';
  showToast(msg, failed ? 'warn' : 'ok');
}

async function batchDownload() {
  if (batchSubmitting) return;
  var items = parsedItems.filter(function (it) {
    return selectedIds.has(String(it.aweme_id || '')) && !downloadedSet.has(String(it.aweme_id || ''));
  });
  if (!items.length) { showToast('请先勾选要下载的作品', 'warn'); return; }
  await _submitMany(items, '批量下载');
}

async function downloadAllItems() {
  if (batchSubmitting) return;
  if (!parsedItems.length) { showToast('请先解析链接', 'warn'); return; }
  var targets = parsedItems.filter(function (it) { return !downloadedSet.has(String(it.aweme_id || '')); });
  if (!targets.length) { showToast('本次解析的作品均已下载', 'warn'); return; }
  var ok = await askConfirm({
    title: '下载全部',
    message: '将下载本次解析出的 ' + targets.length + ' 个未下载作品，确认开始？',
    foot: '任务会进入底部下载队列，可在下载任务面板查看进度。',
    okText: '开始下载'
  });
  if (!ok) return;
  await _submitMany(targets, '下载全部');
}
