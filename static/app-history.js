// app-history.js - 下载记录面板（与 BLBLD 对齐：搜索、分页跳页、仅看当前作者、移除、清空）

var historyPage = 1;
var historyPages = 1;
var historyKeyword = '';
var historyTotal = 0;
var historyItems = [];
var HISTORY_PAGE_SIZE = 50;
var historyOnlyCurrent = false;
var historyAuthorFilter = '';
var historyAuthorSecUid = '';
var historyLoadSeq = 0;

function openHistoryView() {
  historyPage = 1;
  historyKeyword = '';
  var input = document.getElementById('historySearchInput');
  if (input) input.value = '';
  historyOnlyCurrent = false;
  var cb = document.getElementById('historyOnlyCurrent');
  if (cb) cb.checked = false;
  var filterEl = document.getElementById('historyFilter');
  var nameEl = document.getElementById('historyFilterName');
  var ca = (typeof getCurrentAuthorInfo === 'function') ? getCurrentAuthorInfo() : null;
  historyAuthorFilter = (ca && ca.nickname) ? String(ca.nickname) : '';
  historyAuthorSecUid = (ca && ca.sec_uid) ? String(ca.sec_uid) : '';
  if (filterEl) filterEl.classList.toggle('hidden', !historyAuthorFilter);
  if (nameEl) nameEl.textContent = historyAuthorFilter;
  var view = document.getElementById('historyView');
  if (view) view.classList.remove('hidden');
  var body = document.getElementById('historyBody');
  if (body) body.innerHTML = _histEmpty('ic-inbox', '加载中…', '');
  var topPager = document.getElementById('historyPagerTop');
  if (topPager) topPager.style.display = 'none';
  loadHistoryPage(1);
}

function closeHistoryView() {
  var view = document.getElementById('historyView');
  if (view) view.classList.add('hidden');
}

function toggleHistoryFilter(checked) {
  historyOnlyCurrent = !!checked;
  historyPage = 1;
  loadHistoryPage(1);
}

function doHistorySearch() {
  var el = document.getElementById('historySearchInput');
  historyKeyword = (el ? el.value : '').trim().slice(0, 100);
  historyPage = 1;
  loadHistoryPage(1);
}

function clearHistorySearch() {
  var el = document.getElementById('historySearchInput');
  if (el) el.value = '';
  historyKeyword = '';
  historyPage = 1;
  loadHistoryPage(1);
}

function _histEmpty(icon, text, hint) {
  return '<div class="empty"><div class="icon"><svg class="i"><use href="#' + icon + '"/></svg></div>' +
    '<div>' + escapeHtml(text) + '</div>' +
    (hint ? '<div class="empty-hint">' + escapeHtml(hint) + '</div>' : '') + '</div>';
}

function _historyFilterAuthor() {
  return (historyOnlyCurrent && historyAuthorFilter) ? historyAuthorFilter : '';
}

function _historyFilterSecUid() {
  return (historyOnlyCurrent && historyAuthorSecUid) ? historyAuthorSecUid : '';
}

function renderHistoryPagination() {
  var top = document.getElementById('historyPagerTop');
  var box = document.getElementById('historyPagination');
  if (!box) return;
  if (historyPages <= 1) {
    if (top) top.style.display = 'none';
    box.innerHTML = '';
    return;
  }
  var html = '';
  if (historyPage > 1) {
    html += '<button class="page-btn" onclick="loadHistoryPage(1)">首页</button>' +
      '<button class="page-btn" onclick="loadHistoryPage(' + (historyPage - 1) + ')">上一页</button>';
  }
  html += '<span class="page-info">' + historyPage + '/' + historyPages + '</span>';
  if (historyPage < historyPages) {
    html += '<button class="page-btn" onclick="loadHistoryPage(' + (historyPage + 1) + ')">下一页</button>' +
      '<button class="page-btn" onclick="loadHistoryPage(' + historyPages + ')">末页</button>';
  }
  html += '<span class="page-jump">' +
    '<input id="historyJumpInput" class="page-jump-input" type="number" inputmode="numeric" min="1" max="' + historyPages + '" value="' + historyPage + '" data-total="' + historyPages + '" aria-label="跳转到第几页" onkeydown="if(event.key===\'Enter\'){event.preventDefault();historyJumpTo()}">' +
    '<button class="page-btn" onclick="historyJumpTo()">跳转</button></span>';
  box.innerHTML = html;
  if (top) top.style.display = '';
}

function historyJumpTo() {
  var el = document.getElementById('historyJumpInput');
  if (!el) return;
  var total = parseInt(el.dataset.total || '0', 10) || 1;
  var n = parseInt(el.value, 10);
  if (!isFinite(n)) n = historyPage;
  n = Math.max(1, Math.min(total, n));
  el.value = n;
  if (n === historyPage) return;
  historyPage = n;
  loadHistoryPage(n);
}

function historyItemHtml(it) {
  var aid = String(it.aweme_id || '');
  var kind = it.kind === 'image' ? 'image' : 'video';
  var title = String(it.title || '').trim() || '无标题';
  var author = String(it.author || '');
  var authorUid = String(it.author_uid || '').trim();
  var badge = kind === 'image'
    ? '<span class="history-type dynamic">图文</span>'
    : '<span class="history-type video">视频</span>';
  var co = Array.isArray(it.co_creators) ? it.co_creators : [];
  var isCoop = !!(it.is_cooperation || co.length);
  var coNames = co.map(function (x) {
    return x && (x.nickname || x.name || '');
  }).filter(Boolean);
  var coopBadge = isCoop
    ? '<span class="coop-tag" title="' + escapeAttr('主作者：' + (author || '未知作者') + '\n共创作者：' + (coNames.join('、') || '-')) + '">共创</span>'
    : '';
  var upHtml = author
    ? '<b class="history-upname" title="' + escapeAttr(author) + '">' + escapeHtml(author) + '</b>'
    : '<span class="history-upname"></span>';
  return '<div class="history-item" title="' + escapeAttr(title) + '">' +
    badge +
    upHtml +
    '<div class="history-title-cell">' +
      '<div class="history-name">' + escapeHtml(title) + '</div>' +
      coopBadge +
    '</div>' +
    '<div class="history-line2-ids">' +
      '<span class="history-uid">UID ' + escapeHtml(authorUid || '-') + '</span>' +
      '<span class="history-ids">ID ' + escapeHtml(aid) + '</span>' +
    '</div>' +
    '<div class="history-line3-meta">' +
      '<span class="history-time">' + escapeHtml(fmtDate(it.created_at || 0).replace(/^\d{4}-/, '')) + '</span>' +
    '</div>' +
    '<button class="history-del" onclick="event.stopPropagation();confirmRemoveHistory(this.dataset.aweme)" title="从记录中移除" aria-label="移除" data-aweme="' + escapeAttr(aid) + '"><svg class="i"><use href="#ic-x"/></svg></button>' +
  '</div>';
}

function renderHistory() {
  var body = document.getElementById('historyBody');
  var stat = document.getElementById('historyStat');
  if (!body) return;
  var total = Number(historyTotal) || 0;
  var filterAuthor = _historyFilterAuthor();
  if (stat) {
    stat.textContent = total > 0 ? ('共 ' + total + ' 条')
      : (historyKeyword ? '没有匹配的记录' : '暂无下载记录');
  }
  if (total === 0) {
    var tip, hint, icon;
    if (historyKeyword) {
      tip = '没有找到与「' + historyKeyword + '」匹配的记录';
      hint = '换个关键词试试，或点上方「清除」恢复全部记录';
      icon = 'ic-search';
    } else if (filterAuthor) {
      tip = '当前作者还没有下载记录';
      hint = '取消「仅看当前作者」可以查看全部记录';
      icon = 'ic-inbox';
    } else {
      tip = '还没有下载记录';
      hint = '下载完成的视频与图文会自动记录在这里';
      icon = 'ic-inbox';
    }
    body.innerHTML = _histEmpty(icon, tip, hint);
    if (body) body.scrollTop = 0;
    var pg0 = document.getElementById('historyPagination');
    if (pg0) pg0.innerHTML = '';
    var top0 = document.getElementById('historyPagerTop');
    if (top0) top0.style.display = 'none';
    return;
  }
  body.innerHTML = (historyItems || []).map(historyItemHtml).join('');
  if (body) body.scrollTop = 0;
  renderHistoryPagination();
}

async function loadHistoryPage(page) {
  var pg = Number(page) || 1;
  historyPage = Math.max(1, pg);
  var seq = ++historyLoadSeq;
  var body = document.getElementById('historyBody');
  var stat = document.getElementById('historyStat');
  if (body) body.innerHTML = _histEmpty('ic-inbox', '加载中…', '');
  var author = _historyFilterAuthor();
  var secUid = _historyFilterSecUid();
  var url = '/api/history?page=' + historyPage + '&page_size=' + HISTORY_PAGE_SIZE +
    (historyKeyword ? '&q=' + encodeURIComponent(historyKeyword) : '') +
    (author ? '&author=' + encodeURIComponent(author) : '') +
    (secUid ? '&sec_uid=' + encodeURIComponent(secUid) : '');
  try {
    var d = await api(url);
    if (seq !== historyLoadSeq) return;
    var pages = Math.max(1, Number(d.pages) || 1);
    if (pg > pages) {
      historyPage = pages;
      return loadHistoryPage(pages);
    }
    historyTotal = Number(d.total) || 0;
    historyPages = pages;
    historyItems = d.items || [];
    renderHistory();
  } catch (e) {
    if (seq !== historyLoadSeq) return;
    if (body) body.innerHTML = _histEmpty('ic-error', e.message || '加载失败', '');
    if (stat) stat.textContent = '';
  }
}

async function confirmRemoveHistory(awemeId) {
  awemeId = String(awemeId || '');
  if (!awemeId) return;
  var found = (historyItems || []).find(function (x) { return String(x.aweme_id) === awemeId; });
  var title = found ? String(found.title || '') : '';
  var ok = await askConfirm({
    title: '从下载记录中移除',
    message: '确定要把这条记录从「下载记录」中移除吗？',
    lines: title ? ['标题：' + title] : [],
    foot: '已下载的文件不会被删除，只是从下载记录列表中移除这条记录。',
    okText: '移除',
    danger: true
  });
  if (!ok) return;
  try {
    await api('/api/history/remove', { method: 'POST', body: JSON.stringify({ aweme_id: awemeId }) });
    downloadedSet.delete(awemeId);
    if (parsedItems.length && typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
    await loadHistoryPage(historyPage);
  } catch (e) {
    showToast(e.message || '移除失败', 'err');
  }
}

async function confirmClearHistory() {
  var author = _historyFilterAuthor();
  var secUid = _historyFilterSecUid();
  var ok = await askConfirm({
    title: '清空下载记录',
    message: author
      ? ('确定要清空「' + historyAuthorFilter + '」的下载记录吗？')
      : '确定要清空所有下载记录吗？',
    lines: author ? ['其它作者的记录会保留'] : [],
    foot: '已下载的文件不会被删除，只是清除「已下载」标记。',
    okText: '清空',
    danger: true
  });
  if (!ok) return;
  try {
    var payload = {};
    if (author) payload.author = author;
    if (secUid) payload.sec_uid = secUid;
    var d = await api('/api/history/clear', { method: 'POST', body: JSON.stringify(payload) });
    showToast('已清空 ' + (d.removed || 0) + ' 条记录');
    if (typeof refreshDownloadedIndex === 'function') await refreshDownloadedIndex();
    else downloadedSet = new Set();
    if (parsedItems.length && typeof syncVisibleItemCardsUI === 'function') syncVisibleItemCardsUI();
    historyPage = 1;
    await loadHistoryPage(1);
  } catch (e) {
    showToast(e.message || '清空失败', 'err');
  }
}
