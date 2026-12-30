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
  return (queued ? '<span class="que">排队 ' + queued + '</span>' : '') +
    '<span class="run">进行 ' + run + '</span>' +
    '<span class="ok">成功 ' + ok + '</span>' +
    '<span class="err">失败 ' + err + '</span>' +
    (cancelled ? '<span class="cancelled">取消 ' + cancelled + '</span>' : '');
}

var retryBusy = {};  // 重试请求期间跨轮询保留按钮禁用，避免 innerHTML 重建后重复点击

// 「下载到本地」：自动触发与任务面板按钮共用
var localSaveTriggered = {};
var _localSaveRequesting = {};
var _localSaveQueue = [];
var _localSaveTimer = null;

function _triggerLocalBrowserDownload(url, filename) {
  try {
    var a = document.createElement('a');
    a.href = url;
    a.download = filename || '';
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { try { a.remove(); } catch (e) {} }, 1000);
  } catch (e) {}
}

function _drainLocalSaveQueue() {
  if (_localSaveTimer) return;
  var next = _localSaveQueue.shift();
  if (!next) return;
  _triggerLocalBrowserDownload(next.url, next.name);
  _localSaveTimer = setTimeout(function () {
    _localSaveTimer = null;
    _drainLocalSaveQueue();
  }, 1200);
}

async function requestLocalSave(taskId, manual) {
  taskId = String(taskId || '').trim();
  if (!taskId || _localSaveRequesting[taskId]) return false;
  _localSaveRequesting[taskId] = true;
  try {
    var d = await api('/api/local_dl/prepare', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    _localSaveQueue.push({ url: location.origin + d.url, name: d.name });
    if (manual || _localSaveQueue.length <= 1) {
      showToast(d.mode === 'zip'
        ? '已打包 zip，正在保存到本机（完整传完后服务器暂存自动删除）'
        : '正在保存到本机（完整传完后服务器暂存自动删除）', 'ok');
    }
    _drainLocalSaveQueue();
    return true;
  } catch (e) {
    showToast(e.message || '本地暂存已清理，请点重试重新下载', 'warn');
    return false;
  } finally {
    delete _localSaveRequesting[taskId];
  }
}

function _dlItemHtml(t) {
  var st = t.status || 'queued';
  var isLocal = t.target === 'local';
  var pct = Math.max(0, Math.min(100, Number(t.progress) || 0));
  var title = t.title || t.message || '无标题';
  var author = t.author || '';
  var stText = DL_STATUS_TEXT[st] || st;
  if (isLocal && st === 'downloading') stText = '本地准备中';
  if (st === 'downloading') stText += ' · ' + pct + '%';
  if (isLocal && st === 'done') stText = '已完成 · 本地';
  var action = '';
  if (st === 'queued' || st === 'downloading') {
    action = '<button class="dl-btn cancel" title="取消" data-id="' + escapeAttr(t.task_id) + '" onclick="cancelTask(this.dataset.id)"><svg class="i"><use href="#ic-x"/></svg></button>';
  } else if (st === 'error') {
    var _dis = retryBusy[t.task_id] ? ' disabled' : '';
    action = '<button class="dl-btn retry" title="重试" data-id="' + escapeAttr(t.task_id) + '" onclick="retryTask(this)"' + _dis + '><svg class="i"><use href="#ic-refresh"/></svg></button>' +
      '<button class="dl-btn delete" title="删除失败任务" data-id="' + escapeAttr(t.task_id) + '" onclick="removeTask(this.dataset.id)"><svg class="i"><use href="#ic-eraser"/></svg></button>';
  } else if (st === 'cancelled') {
    var _dis2 = retryBusy[t.task_id] ? ' disabled' : '';
    action = '<button class="dl-btn retry" title="重试" data-id="' + escapeAttr(t.task_id) + '" onclick="retryTask(this)"' + _dis2 + '><svg class="i"><use href="#ic-refresh"/></svg></button>';
  } else if (st === 'done' && isLocal) {
    action = '<button class="dl-btn retry" title="保存到本机（暂存已清理时请重试任务）" data-id="' + escapeAttr(t.task_id) + '" onclick="requestLocalSave(this.dataset.id, true)"><svg class="i"><use href="#ic-inbox"/></svg></button>' +
      '<button class="dl-btn delete" title="删除任务" data-id="' + escapeAttr(t.task_id) + '" onclick="removeTask(this.dataset.id)"><svg class="i"><use href="#ic-eraser"/></svg></button>';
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
      '<span class="dl-qn-slot">' + (isLocal ? '<span style="font-size:11px;color:#fe2c55;border:1px solid rgba(254,44,85,.45);border-radius:4px;padding:0 4px;margin-left:6px;">本地</span>' : '') + '</span><span class="dl-action-slot">' + action + '</span></div>' +
    '<div class="dl-meta"><span class="dl-up">' + escapeHtml(author) + '</span>' +
      '<span class="dl-st">' + escapeHtml(stText) + '</span>' +
      '<span class="dl-time">' + escapeHtml(fmtDateTime(t.created_at || 0)) + '</span></div>' +
    '<div class="dl-err-slot">' + errHtml + '</div>' +
    '<div class="dl-bar-slot">' + bar + '</div>' +
  '</div>';
}

function renderDownloadPanel() {
  // 状态已离开 error/cancelled（或任务已删除）后释放重试锁
  Object.keys(retryBusy).forEach(function (id) {
    var t = downloadTasks[id];
    if (!t || (t.status !== 'error' && t.status !== 'cancelled')) delete retryBusy[id];
  });
  var list = document.getElementById('downloadList');
  var statsEl = document.getElementById('dlStats');
  var tasks = Object.keys(downloadTasks).map(function (k) { return downloadTasks[k]; });
  if (statsEl) statsEl.innerHTML = _dlStatsHtml(tasks);
  if (!list) return;
  if (!tasks.length) {
    list.innerHTML = '<div style="text-align:center;color:var(--text-label);padding:20px;">暂无下载任务</div>';
    return;
  }
  var rank = { queued: 0, downloading: 1, done: 4, error: 5, cancelled: 6 };
  tasks.sort(function (a, b) {
    var ra = rank[a.status] == null ? 9 : rank[a.status];
    var rb = rank[b.status] == null ? 9 : rank[b.status];
    if (ra !== rb) return ra - rb;
    return (Number(b.created_at) || 0) - (Number(a.created_at) || 0);
  });
  // 按 task_id 复用已有节点：轮询只替换真正变化的卡片，避免每次整表重建
  // 导致重试按钮焦点、错误文本选择丢失。
  var existing = {};
  Array.prototype.slice.call(list.children).forEach(function (node) {
    var tid = node.dataset && node.dataset.taskId;
    if (tid) existing[tid] = node;
    else list.removeChild(node);
  });
  var keep = {};
  tasks.forEach(function (t, idx) {
    var tid = String(t.task_id);
    keep[tid] = true;
    var node = existing[tid];
    var html = _dlItemHtml(t);
    if (!node || node._dlHtml !== html) {
      var tmp = document.createElement('div');
      tmp.innerHTML = html;
      var fresh = tmp.firstElementChild;
      if (node && node.parentNode === list) {
        list.replaceChild(fresh, node);
      } else {
        list.insertBefore(fresh, list.children[idx] || null);
      }
      fresh._dlHtml = html;
      node = fresh;
    }
    if (list.children[idx] !== node) {
      list.insertBefore(node, list.children[idx] || null);
    }
  });
  Array.prototype.slice.call(list.children).forEach(function (node) {
    var tid = node.dataset && node.dataset.taskId;
    if (!tid || !keep[tid]) list.removeChild(node);
  });
}

async function pollStatus() {
  if (_dydAuthLost || polling) return;
  polling = true;
  try {
    var since = Object.keys(taskVersions).length ? encodeURIComponent(JSON.stringify(taskVersions)) : '';
    var d = await api('/api/status' + (since ? ('?since=' + since) : ''));
    if (d.changed && typeof d.changed === 'object') {
      var removedIds = Array.isArray(d.removed) ? d.removed : Object.keys(d.removed || {});
      removedIds.forEach(function (tid) { delete downloadTasks[tid]; });
      removedIds.forEach(function (tid) { delete localSaveTriggered[tid]; });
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
      if (t.target === 'local') {
        // 本地转存不计入服务器历史汇总，不在页面刷新后对旧任务自动弹下载；
        // 只对本次页面轮询观察到从进行中转为完成的 local 任务自动触发浏览器下载。
        if (t.status === 'done' && old && old !== 'done' && !localSaveTriggered[t.task_id]) {
          localSaveTriggered[t.task_id] = true;
          requestLocalSave(t.task_id, false);
        }
        return;
      }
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
      if (typeof refreshSelfDownloadedButtons === 'function') refreshSelfDownloadedButtons();
      if (parsedItems.length && typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
      var hv = document.getElementById('historyView');
      if (hv && !hv.classList.contains('hidden') && typeof loadHistoryPage === 'function') {
        var hbody = document.getElementById('historyBody');
        var htop = hbody ? hbody.scrollTop : 0;
        // 后台任务完成触发的刷新保留用户当前滚动位置，避免看到一半被拉回顶部。
        Promise.resolve(loadHistoryPage(historyPage)).then(function () {
          if (hbody) hbody.scrollTop = htop;
        });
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
  if (_dydAuthLost || document.hidden) { pollTimer = null; return; }
  var delay = _hasActiveTasks() ? 1500 : 8000;
  pollTimer = setTimeout(async function () {
    await pollStatus();
    schedulePoll();
  }, delay);
}

function startPolling() {
  if (pollTimer || _dydAuthLost) return;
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
  if (retryBusy[taskId]) return;
  retryBusy[taskId] = true;
  if (btn && btn.dataset) {
    btn.dataset.retrying = '1';
    btn.disabled = true;
  }
  try {
    await api('/api/retry', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    kickStatusPoll();
  } catch (e) {
    showToast(e.message || '重试失败', 'err');
    delete retryBusy[taskId];
    if (btn && btn.dataset) {
      btn.dataset.retrying = '';
      btn.disabled = false;
    }
  }
}

async function removeTask(taskId) {
  if (!taskId) return;
  try {
    await api('/api/tasks/remove', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    delete downloadTasks[taskId];
    delete taskVersions[taskId];
    renderDownloadPanel();
    kickStatusPoll();
  } catch (e) {
    showToast(e.message || '删除失败', 'err');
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
    method: 'POST', body: JSON.stringify({
      url: url, force: !!force, aweme_id: id,
      target: (typeof getDownloadTarget === 'function' ? getDownloadTarget() : 'server')
    })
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
    else {
      showToast((typeof getDownloadTarget === 'function' && getDownloadTarget() === 'local')
        ? '已提交本地下载：服务器完成后自动保存到当前设备' : '已加入下载队列');
      setDownloadPanelOpen(true);
    }
    kickStatusPoll();
    if (typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
  } catch (e) {
    showToast(e.message || '提交下载失败', 'err');
  }
}

// 分块并发提交（真正并发下载仍由服务端 max_concurrent 控制）
async function _submitBatchItems(items, opts) {
  opts = opts || {};
  var concurrency = Math.max(1, Math.min(20, Number(opts.concurrency) || 10));
  var stats = { ok: 0, skipped: 0, failed: 0, failedItems: [] };
  var done = 0;
  var total = items.length;
  for (var start = 0; start < total; start += concurrency) {
    var chunk = items.slice(start, start + concurrency);
    var jobs = chunk.map(async function (it) {
      var id = String(it.aweme_id || '');
      try {
        var res = await _submitItem(it, false);
        if (res === 'queued') { stats.ok++; selectedIds.delete(id); }
        else if (res === 'already_downloaded') { downloadedSet.add(id); stats.skipped++; selectedIds.delete(id); }
        else { stats.skipped++; selectedIds.delete(id); }
      } catch (e) {
        stats.failed++;
        stats.failedItems.push(it);
      }
      done++;
      if (typeof opts.onProgress === 'function') {
        try { opts.onProgress(done, total); } catch (e) {}
      }
    });
    await Promise.all(jobs);
  }
  return stats;
}

async function _submitMany(items, label) {
  if (!items.length) { showToast('没有可下载的作品', 'warn'); return null; }
  batchSubmitting = true;
  updateSelectedCount();
  var btn = document.getElementById('batchBtn');
  if (btn) btn.textContent = '提交中…';
  var stats = await _submitBatchItems(items, { concurrency: 10 });
  batchSubmitting = false;
  if (btn) btn.textContent = '批量下载';
  if (stats.ok > 0) setDownloadPanelOpen(true);
  kickStatusPoll();
  if (typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
  if (typeof updateSelectedCount === 'function') updateSelectedCount();
  var msg = label + '：已提交 ' + stats.ok + ' 个';
  if (stats.skipped) msg += '，跳过 ' + stats.skipped + ' 个';
  if (stats.failed) msg += '，失败 ' + stats.failed + ' 个';
  showToast(msg, stats.failed ? 'warn' : 'ok');
  return stats;
}

async function batchDownload() {
  if (batchSubmitting) return;
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var items = parsedItems.filter(function (it) {
    return selectedIds.has(String(it.aweme_id || '')) && (isLocal || !downloadedSet.has(String(it.aweme_id || '')));
  });
  if (!items.length) { showToast('请先勾选要下载的作品', 'warn'); return; }
  await _submitMany(items, '批量下载');
}

// ==================== 下载全部（作者模式：跨页汇总，每次最多 100 条） ====================
var DL_ALL_LIMIT = 100;      // 单次最多提交的未下载作品数
var DL_ALL_MAX_PAGES = 30;   // 单次汇总最多扫描的页数
var DL_ALL_PAGE_COUNT = 12;  // 与作者主页翻页一致，复用服务端分页缓冲
var DL_ALL_CONCURRENCY = 10; // 提交并发（实际下载并发由服务端控制）

function _dlAllScopeLabel(scope) {
  if (scope === 'video') return '视频';
  if (scope === 'image') return '图文';
  return '全部内容';
}

function _dlAllKindMatch(it, scope) {
  if (scope !== 'video' && scope !== 'image') return true;
  return String((it && it.kind) || 'video') === scope;
}

function openDlAllScope() {
  var group = document.getElementById('dlAllScopeGroup');
  if (!group) return;
  var nick = (currentUser && currentUser.nickname) || '该作者';
  var preset = (currentTab === 'video' || currentTab === 'image') ? currentTab : 'all';
  var scopes = [
    ['all', '全部内容'],
    ['video', '仅视频'],
    ['image', '仅图文']
  ];
  group.innerHTML = scopes.map(function (s) {
    var on = s[0] === preset;
    return '<label class="dlall-scope-item' + (on ? ' active' : '') + '">' +
      '<input type="radio" name="dlAllScope" value="' + s[0] + '"' + (on ? ' checked' : '') +
      ' onchange="onDlAllScopeChange(this)">' +
      '<span>' + escapeHtml(s[1]) + '</span></label>';
  }).join('');
  var titleEl = document.getElementById('dlAllScopeTitle');
  if (titleEl) titleEl.textContent = '下载全部 · ' + nick;
  var descEl = document.getElementById('dlAllScopeDesc');
  if (descEl) {
    descEl.textContent = (typeof isLocalDownloadMode === 'function' && isLocalDownloadMode())
      ? ('本地模式：每批最多提交 ' + DL_ALL_LIMIT + ' 条内容，不跳过服务器已下载作品。')
      : ('每批最多提交 ' + DL_ALL_LIMIT + ' 条未下载内容；已下载自动跳过。');
  }
  var modal = document.getElementById('dlAllScopeModal');
  if (modal) modal.classList.add('show');
}

function onDlAllScopeChange(radio) {
  var group = document.getElementById('dlAllScopeGroup');
  if (!group) return;
  var items = group.querySelectorAll('.dlall-scope-item');
  for (var i = 0; i < items.length; i++) items[i].classList.remove('active');
  if (radio && radio.closest) {
    var row = radio.closest('.dlall-scope-item');
    if (row) row.classList.add('active');
  }
}

function closeDlAllScope() {
  var modal = document.getElementById('dlAllScopeModal');
  if (modal) modal.classList.remove('show');
}

function confirmDlAllScope() {
  var picked = document.querySelector('input[name="dlAllScope"]:checked');
  if (!picked) { showToast('请先选择下载范围', 'warn'); return; }
  var scope = picked.value || 'all';
  closeDlAllScope();
  downloadAllByScope(scope);
}

async function downloadAllItems() {
  if (batchSubmitting) return;
  if (typeof userMode !== 'undefined' && userMode) {
    if (!currentUser || !currentUser.sec_uid) { showToast('请先搜索一个作者', 'warn'); return; }
    if (!parsedItems.length) { showToast('该作者暂无作品', 'warn'); return; }
    openDlAllScope();
    return;
  }
  // 普通解析模式：只处理当前列表（按当前类型筛选），不做跨页
  if (!parsedItems.length) { showToast('请先解析链接', 'warn'); return; }
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var targets = visibleItems().filter(function (it) {
    return isLocal || !downloadedSet.has(String(it.aweme_id || ''));
  });
  if (!targets.length) { showToast('当前范围内的作品均已下载', 'warn'); return; }
  var kindText = currentTab === 'video' ? '视频' : (currentTab === 'image' ? '图文' : '作品');
  var ok = await askConfirm({
    title: '下载全部',
    message: '将下载当前列表中的 ' + targets.length + ' 个' + (isLocal ? '' : '未下载') + kindText + '，确认开始？',
    foot: '任务会进入底部下载队列，可在下载任务面板查看进度。',
    okText: '开始下载'
  });
  if (!ok) return;
  await _submitMany(targets, '下载全部');
}

async function downloadAllByScope(scope) {
  if (batchSubmitting) return;
  if (!currentUser || !currentUser.sec_uid) { showToast('请先搜索一个作者', 'warn'); return; }
  var btn = document.getElementById('downloadAllBtn');
  if (!btn || btn.dataset.busy === '1') return;
  var secUid = String(currentUser.sec_uid);
  var nick = String(currentUser.nickname || '该作者');
  var scopeLabel = _dlAllScopeLabel(scope);
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();

  batchSubmitting = true;
  btn.dataset.busy = '1';
  btn.disabled = true;
  btn.textContent = '汇总中...';
  updateSelectedCount();

  var todo = [];
  var seenIds = {};
  var scanned = 0;
  var outOfScope = 0;
  var skipDownloaded = 0;
  var exhausted = false;
  var errorMsg = '';

  var restoreBtn = function () {
    batchSubmitting = false;
    delete btn.dataset.busy;
    btn.disabled = false;
    btn.textContent = '下载全部';
    updateSelectedCount();
  };

  try {
    try { await refreshDownloadedIndex(); } catch (e) { /* 忽略，服务端仍会原子去重 */ }

    var page = 1;
    while (todo.length < DL_ALL_LIMIT) {
      var d = await api('/api/user/posts?sec_uid=' + encodeURIComponent(secUid) +
        '&page=' + encodeURIComponent(page) + '&count=' + encodeURIComponent(DL_ALL_PAGE_COUNT));
      scanned = page;
      var rawItems = (d && Array.isArray(d.items)) ? d.items : [];
      if (!rawItems.length) { exhausted = true; break; }
      var served = (d && d.page != null && isFinite(Number(d.page))) ? Number(d.page) : page;
      for (var i = 0; i < rawItems.length; i++) {
        var it = normalizeItem(rawItems[i]);
        var id = String(it.aweme_id || '');
        if (!id || seenIds[id]) continue;
        seenIds[id] = true;
        if (!_dlAllKindMatch(it, scope)) { outOfScope++; continue; }
        if (!isLocal && downloadedSet.has(id)) { skipDownloaded++; continue; }
        todo.push(it);
        if (todo.length >= DL_ALL_LIMIT) break;
      }
      // 服务端在深页会把 page 钳回最后一页，继续请求只会重复同一页
      if (served < page) { exhausted = true; break; }
      if (!d || !d.has_more) { exhausted = true; break; }
      if (page >= DL_ALL_MAX_PAGES) break;
      page++;
    }
  } catch (e) {
    errorMsg = (e && e.message) || '获取作品列表失败';
  }

  if (errorMsg) {
    restoreBtn();
    await askNotice({
      title: '下载全部',
      message: '汇总作品失败：' + errorMsg,
      lines: todo.length ? ['已找到 ' + todo.length + ' 条未下载作品，但汇总未完成，本次未提交下载'] : [],
      foot: '请稍后重试；若提示风控，请等待一段时间再试。'
    });
    return;
  }

  if (!todo.length) {
    restoreBtn();
    var lines = [];
    var msg;
    if (exhausted) {
      if (scope !== 'all' && outOfScope > 0 && skipDownloaded === 0) {
        msg = '该作者没有可下载的' + scopeLabel + '作品';
        lines.push('其余 ' + outOfScope + ' 条不在所选范围内');
      } else {
        msg = '该作者的' + (scope === 'all' ? '全部内容' : scopeLabel + '作品') + '均已下载';
        if (skipDownloaded) lines.push('已跳过已下载作品 ' + skipDownloaded + ' 条');
        if (outOfScope) lines.push('另有 ' + outOfScope + ' 条不在所选范围内');
      }
    } else {
      msg = '已扫描 ' + scanned + ' 页，未找到未下载的' + (scope === 'all' ? '内容' : scopeLabel + '作品');
      lines.push('本次最多扫描 ' + DL_ALL_MAX_PAGES + ' 页，可稍后重试或换一个范围');
      if (outOfScope) lines.push('其中 ' + outOfScope + ' 条不在所选范围内');
      if (skipDownloaded) lines.push('其中 ' + skipDownloaded + ' 条已下载');
    }
    await askNotice({ title: '下载全部', message: msg, lines: lines });
    return;
  }

  var confirmLines = [];
  if (outOfScope) confirmLines.push('另有 ' + outOfScope + ' 条不在所选范围内');
  if (skipDownloaded) confirmLines.push('已跳过已下载作品 ' + skipDownloaded + ' 条');
  if (!exhausted) {
    confirmLines.push('已扫描 ' + scanned + ' 页，可能还有更多作品；本次先提交 ' + todo.length + ' 条');
  }
  var okStart = await askConfirm({
    title: '下载全部 · ' + nick,
    message: (scope === 'all'
      ? ('将下载该作者的 ' + todo.length + ' 条未下载内容，确认开始？')
      : ('将下载该作者的 ' + todo.length + ' 条未下载' + scopeLabel + '作品，确认开始？')),
    lines: confirmLines,
    foot: '任务会进入底部下载队列，可在下载任务面板查看进度。',
    okText: '开始下载'
  });
  if (!okStart) { restoreBtn(); return; }

  setDownloadPanelOpen(true);
  startPolling();
  var stats = await _submitBatchItems(todo, {
    concurrency: DL_ALL_CONCURRENCY,
    onProgress: function (done, total) {
      btn.textContent = '下载中... (' + done + '/' + total + ')';
    }
  });
  restoreBtn();
  if (stats.ok > 0) setDownloadPanelOpen(true);
  kickStatusPoll();
  if (typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
  if (typeof updateSelectedCount === 'function') updateSelectedCount();

  var doneLines = [];
  if (outOfScope) doneLines.push('不在所选范围：' + outOfScope + ' 条');
  if (skipDownloaded) doneLines.push('已下载跳过：' + skipDownloaded + ' 条');
  if (stats.skipped) doneLines.push('提交时跳过（已下载/正在下载）：' + stats.skipped + ' 条');
  if (stats.failed) doneLines.push('提交失败：' + stats.failed + ' 条');
  if (!exhausted) doneLines.push('本次最多扫描 ' + DL_ALL_MAX_PAGES + ' 页，可再次点击「下载全部」继续');
  await askNotice({
    title: stats.ok > 0 ? '下载已提交' : '没有提交成功',
    message: stats.ok > 0
      ? ('已为「' + nick + '」提交 ' + stats.ok + ' 条' + (scope === 'all' ? '' : scopeLabel) + '下载任务')
      : ('为「' + nick + '」提交' + (scope === 'all' ? '作品' : scopeLabel + '作品') + '下载任务失败'),
    lines: doneLines,
    foot: '可在底部「下载任务」面板查看进度。'
  });
}
