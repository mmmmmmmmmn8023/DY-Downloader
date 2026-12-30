// app-search.js - 链接解析、作者卡片、类型 Tab、作品卡片与勾选

var parsedItems = [];
var currentTab = 'all';
var selectedIds = new Set();
var downloadedSet = new Set();
var searchSeq = 0;
var lastResolveErrors = [];
var batchSubmitting = false;

function normalizeItem(it) {
  it = it || {};
  var kind = it.kind === 'image' ? 'image' : 'video';
  var titleRaw = String(it.title || '').trim();
  var descRaw = String(it.desc || '').trim();
  var displayTitle = titleRaw || descRaw || '无标题';
  var displayDesc = descRaw || titleRaw || '';
  return {
    aweme_id: String(it.aweme_id || ''),
    kind: kind,
    title: displayTitle,
    desc: displayDesc,
    author: String(it.author || ''),
    author_uid: String(it.author_uid || ''),
    author_unique_id: String(it.author_unique_id || ''),
    sec_uid: String(it.sec_uid || ''),
    avatar: String(it.avatar || ''),
    cover: String(it.cover || ''),
    preview_cover: String(it.preview_cover || it.cover || ''),
    duration_sec: Number(it.duration_sec) || 0,
    publish_time: Number(it.publish_time) || 0,
    pinned: !!it.pinned,
    is_cooperation: !!(it.is_cooperation || (Array.isArray(it.co_creators) && it.co_creators.length)),
    co_creators: Array.isArray(it.co_creators) ? it.co_creators : [],
    co_creator_nums: Number(it.co_creator_nums) || 0,
    cooperation_tag: String(it.cooperation_tag || ''),
    images: Array.isArray(it.images) ? it.images : [],
    video_urls: Array.isArray(it.video_urls) ? it.video_urls : [],
    share_url: String(it.share_url || ''),
    source_url: String(it.source_url || it.final_url || it.share_url || ''),
    final_url: String(it.final_url || '')
  };
}

function itemUrl(it) {
  return it.source_url || it.share_url || it.final_url || '';
}

// 从后端拉取已下载作品 ID 集合
async function refreshDownloadedIndex() {
  try {
    var d = await api('/api/history/keys');
    downloadedSet = new Set((d.keys || []).map(String));
  } catch (e) { /* 忽略，不阻断页面 */ }
  return downloadedSet;
}

function visibleItems() {
  if (currentTab === 'video') return parsedItems.filter(function (x) { return x.kind === 'video'; });
  if (currentTab === 'image') return parsedItems.filter(function (x) { return x.kind === 'image'; });
  return parsedItems;
}

function setActiveTabUI() {
  document.querySelectorAll('#tabs .tab').forEach(function (el) {
    el.classList.toggle('active', el.getAttribute('data-tab') === 'all');
  });
  renderKindFilterPills();
}

function renderKindFilterPills() {
  var box = document.getElementById('dynFilterTabs');
  if (!box) return;
  if (!parsedItems.length) { box.innerHTML = ''; return; }
  var defs = [
    ['video', '视频'],
    ['image', '图文']
  ];
  box.innerHTML = defs.map(function (d) {
    var n = parsedItems.filter(function (x) { return x.kind === d[0]; }).length;
    return '<button class="dyn-filter-btn' + (currentTab === d[0] ? ' active' : '') +
      '" onclick="setKindFilter(\'' + d[0] + '\')">' + d[1] +
      ' <span class="f-count">' + n + '</span></button>';
  }).join('');
  box.style.display = 'flex';
}

function setKindFilter(kind) {
  // 再次点击当前激活的胶囊 → 取消筛选，回到全部（与 BLBLD 交互一致）
  currentTab = (currentTab === kind) ? 'all' : kind;
  renderKindFilterPills();
  renderCurrentItems();
}

function updateTabCounts() {
  var all = parsedItems.length;
  if (typeof userMode !== 'undefined' && userMode && typeof userTotal !== 'undefined' && userTotal > 0) {
    all = userTotal;
  }
  var cAll = document.getElementById('tabCountAll');
  if (cAll) cAll.textContent = String(all);
  renderKindFilterPills();
  var tabs = document.getElementById('tabs');
  if (tabs) tabs.classList.toggle('hidden', all === 0);
}

function switchTab(tab) {
  currentTab = 'all';
  setActiveTabUI();
  renderCurrentItems();
}

function itemCard(it) {
  var id = String(it.aweme_id || '');
  var kind = it.kind === 'image' ? 'image' : 'video';
  var isDl = downloadedSet.has(id);
  var checked = selectedIds.has(id);
  var coverSrc = it.cover ? thumbUrl(it.cover) : '';
  var titleRaw = String(it.title || '').trim();
  var desc = String(it.desc || '').trim();
  var title = titleRaw || (desc && desc !== '-' ? desc : '') || '无标题';
  var images = (Array.isArray(it.images) ? it.images : []).map(function (im) {
    return im && im.url ? String(im.url) : '';
  }).filter(Boolean);
  var typeLabel = kind === 'image' ? '图文' : '视频';
  var typeCls = kind === 'image' ? 'image' : 'video';
  var co = Array.isArray(it.co_creators) ? it.co_creators : [];
  var isCoop = !!(it.is_cooperation || co.length);
  var coNames = co.map(function (x) {
    return x && (x.nickname || x.name || '');
  }).filter(Boolean);
  var coopBadge = isCoop
    ? '<span class="coop-tag" title="' + escapeAttr('主作者：' + (it.author || '未知作者') + '\n共创作者：' + (coNames.join('、') || '-')) + '">共创</span>'
    : '';
  var timeStr = it.publish_time ? fmtDateTime(it.publish_time) : '';
  var shortTimeStr = it.publish_time ? fmtDate(it.publish_time) : '';
  var safeShare = (typeof safeHttpUrl === 'function') ? safeHttpUrl(it.share_url) : '';
  var direct = safeShare
    ? '<a class="btn-direct" href="' + escapeAttr(safeShare) + '" target="_blank" rel="noopener">直达</a>'
    : '';
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var lockDl = isDl && !isLocal;
  var checkbox = lockDl ? '<span class="item-checkbox-placeholder"></span>'
    : '<input type="checkbox" class="item-checkbox" data-id="' + escapeAttr(id) + '"' +
      (checked ? ' checked' : '') + ' onchange="onItemCheck(this.dataset.id, this.checked)">';
  var dlBtn = lockDl
    ? '<button class="btn-download downloaded" disabled>已下载</button>'
    : '<button class="btn-download" title="' + escapeAttr(isDl ? '服务器已下载过，点此保存到当前设备' : '') + '" data-id="' + escapeAttr(id) + '" onclick="downloadItem(this.dataset.id)">' +
      '下载</button>';
  var hasImage = kind === 'image' ? images.length > 0 : !!coverSrc;
  var typeBadge = '<span class="dy-type ' + typeCls + '">' + typeLabel + '</span>';
  var hasText = desc && desc !== '-' && desc !== title.trim();
  // 有图也显示与标题不同的独立文案；标题与文案相同时不重复渲染。
  var showText = hasText;
  // 有图的动态把独立文案收进固定两行文案区，媒体容器仍与视频封面从同一水平线开始。
  var imageCaptionInHead = hasImage && showText;
  var headTextHtml = imageCaptionInHead
    ? '<div class="dy-text dy-title-caption">' + escapeHtml(desc) + '</div>'
    : '';
  var titleWrapClass = 'dy-title-wrap' + (imageCaptionInHead ? ' has-caption' : '') + (titleRaw ? ' has-title' : '');
  var titleHtml = '<div class="' + titleWrapClass + '"><div class="dy-title">' + escapeHtml(title) + '</div>' + headTextHtml + '</div>';
  var textHtml = (showText && !imageCaptionInHead)
    ? '<div class="dy-text' + (hasImage ? '' : ' dy-text-fill') + '">' + escapeHtml(desc) + '</div>'
    : '';
  var coverHtml = '';
  if (kind === 'video') {
    if (coverSrc) {
      (window.dydVideoById = window.dydVideoById || {})[id] = {
        urls: Array.isArray(it.video_urls) ? it.video_urls.slice() : [],
        title: title,
        cover: it.preview_cover || it.cover || ''
      };
      coverHtml = '<div class="dy-cover-wrap">' +
        '<img class="dy-cover" src="' + escapeAttr(coverSrc) + '" data-preview="' + escapeAttr(it.preview_cover || it.cover || '') + '" alt="' + escapeAttr(title) + '" title="' + escapeAttr(title) + '" loading="lazy" onclick="previewImage(this.dataset.preview)" onerror="thumbError(this,\'hide\')">' +
        '<span class="dy-duration">' + escapeHtml(it.duration_sec ? fmtDuration(it.duration_sec) : '视频') + '</span>' +
        '<button type="button" class="dy-play-btn" onclick="event.stopPropagation();openDydVideo(this.closest(\'.dynamic-card\').dataset.id)" aria-label="播放视频" title="播放视频"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" fill="currentColor"/></svg></button>' +
        '</div>';
    }
  } else if (images.length) {
    (window.dydGalleryById = window.dydGalleryById || {})[id] = images;
    var imageCount = images.length > 1
      ? '<span class="dy-image-count">' + images.length + ' 张</span>'
      : '';
    coverHtml = '<div class="dy-cover-wrap">' +
      '<img class="dy-cover" src="' + escapeAttr(thumbUrl(images[0])) + '" alt="' + escapeAttr(title) + '" title="' + escapeAttr(title) + '" loading="lazy" onclick="openDydGallery(this.closest(\'.dynamic-card\').dataset.id, 0)" onerror="thumbError(this,\'hide\')">' +
      imageCount +
      '</div>';
  }
  return '<div class="card dynamic-card kind-' + kind + (checked ? ' selected' : '') + '" data-id="' + escapeAttr(id) + '">' +
    '<div class="dy-header-wrap"><div class="dy-header">' +
      checkbox +
      (it.pinned ? '<span class="dy-pinned">置顶</span>' : '') +
      typeBadge +
      coopBadge +
      '<span class="dy-time" title="' + escapeAttr(timeStr) + '"><span class="dy-time-full">' + escapeHtml(timeStr) + '</span><span class="dy-time-compact">' + escapeHtml(shortTimeStr) + '</span></span>' +
    '</div></div>' +
    titleHtml + textHtml + coverHtml +
    '<div class="dy-actions-wrap"><div class="dy-actions">' + direct + dlBtn + '</div></div>' +
  '</div>';
}

function renderCurrentItems() {
  var box = document.getElementById('content');
  if (!box) return;
  var daBtn = document.getElementById('downloadAllBtn');
  // 下载全部运行中不能覆盖进度文案（轮询/切换作者会触发重渲染）
  if (daBtn && daBtn.dataset.busy !== '1') daBtn.textContent = '下载全部';
  var items = visibleItems();
  if (!parsedItems.length) {
    if (typeof userMode !== 'undefined' && userMode) {
      var _uLoading = (typeof userLoading !== 'undefined') && !!userLoading;
      if (_uLoading) {
        box.innerHTML = '<div class="loading"><div class="spinner"></div>正在加载作品…</div>';
      } else {
        box.innerHTML = '<div class="empty">' +
          '<div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div>' +
          '<div>该作者暂无作品</div>' +
          '<div class="empty-hint">可以换一位作者或稍后再试</div></div>';
      }
    } else {
      box.innerHTML = '<div class="empty">' +
        '<div class="icon"><svg class="i"><use href="#ic-dyd-logo"/></svg></div>' +
        '<div>粘贴抖音链接、视频 ID 或作者主页开始搜索</div></div>';
    }
    updateSelectedCount();
    return;
  }
  var errs = (lastResolveErrors || []).filter(Boolean);
  var banner = '';
  if (errs.length) {
    banner = '<div class="video-fallback-banner"><svg class="i"><use href="#ic-alert"/></svg>部分链接未解析成功：' +
      errs.map(function (x) { return escapeHtml(String(x).slice(0, 160)); }).join('；') + '</div>';
  }
  if (!items.length) {
    box.innerHTML = banner + '<div class="empty">' +
      '<div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div>' +
      '<div>该分类下暂无作品</div></div>' + _userPaginationHtml();
    updateSelectedCount();
    return;
  }
  var topPager = _userPaginationHtml('userPageInputTop', 'top');
  var bottomPager = _userPaginationHtml('userPageInput', 'bottom');
  box.innerHTML = banner + topPager + '<div class="dyn-grid">' + items.map(itemCard).join('') + '</div>' + bottomPager;
  updateSelectedCount();
}

// 用户主页模式：与 BLBLD 作者页 renderDynPagination 一致的紧凑翻页控件
// （« 首页 / ‹ 上一页 / 页码信息 / 页码输入 + 跳转 / 下一页 ›，上下各一份）
function renderUserPagination(current, total, inputId, position) {
  inputId = inputId || 'userPageInput';
  var pagerPos = position === 'top' ? 'top' : 'bottom';
  var hasMore = !!(typeof userHasMore !== 'undefined' && userHasMore);
  var infoClass = hasMore ? 'page-info' : 'page-info all-loaded';
  var html = '<div class="pagination compact" data-pager-position="' + pagerPos + '">';
  html += '<button class="page-btn" onclick="loadUserPage(1, this)" ' + (current <= 1 ? 'disabled' : '') + '>« 首页</button>';
  html += '<button class="page-btn" onclick="loadUserPage(' + (current - 1) + ', this)" ' + (current <= 1 ? 'disabled' : '') + '>‹ 上一页</button>';
  html += '<span class="' + infoClass + '">第 ' + current + ' 页</span>';
  html += '<input type="number" class="page-input" id="' + inputId + '" min="1" max="' + total + '" placeholder="页" onkeydown="if(event.key===\'Enter\')jumpUserPage(\'' + inputId + '\', this)" />';
  html += '<button class="page-btn" onclick="jumpUserPage(\'' + inputId + '\', this)">跳转</button>';
  html += '<button class="page-btn" onclick="loadUserPage(' + (current + 1) + ', this)" ' + (current >= total ? 'disabled' : '') + '>下一页 ›</button>';
  html += '</div>';
  return html;
}

function _isBottomPager(trigger) {
  var pager = trigger && trigger.closest ? trigger.closest('.pagination') : null;
  return !!(pager && pager.dataset.pagerPosition === 'bottom');
}

function jumpUserPage(inputId, trigger) {
  inputId = inputId || 'userPageInput';
  var input = document.getElementById(inputId);
  if (!input) return;
  var p = parseInt(input.value, 10);
  if (isNaN(p) || p < 1) return;
  if (typeof userTotalPages !== 'undefined' && userTotalPages > 0 && p > userTotalPages) p = userTotalPages;
  loadUserPage(p, trigger);
}

function _userPaginationHtml(inputId, position) {
  if (typeof userMode === 'undefined' || !userMode) return '';
  if (typeof userPage === 'undefined' || typeof userTotalPages === 'undefined') return '';
  if (userTotalPages <= 1) return '';
  return renderUserPagination(userPage, userTotalPages, inputId, position);
}

function selectableVisibleItems() {
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  return visibleItems().filter(function (it) { return isLocal || !downloadedSet.has(String(it.aweme_id || '')); });
}

function updateSelectedCount() {
  // 服务器模式下已下载完成的项从勾选集合里剔除；本地模式允许勾选服务器已下载作品
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  Array.from(selectedIds).forEach(function (id) {
    if (!isLocal && downloadedSet.has(id)) selectedIds.delete(id);
  });
  var n = selectedIds.size;
  var countEl = document.getElementById('selectedCount');
  if (countEl) countEl.textContent = n > 0 ? ('已选 ' + n) : '';
  var batchBtn = document.getElementById('batchBtn');
  if (batchBtn) batchBtn.disabled = n === 0 || batchSubmitting;
  var area = document.getElementById('selectAllArea');
  var cb = document.getElementById('selectAllCheckbox');
  var selectable = selectableVisibleItems();
  if (area) area.style.display = selectable.length ? '' : 'none';
  if (cb) {
    var picked = selectable.filter(function (it) { return selectedIds.has(String(it.aweme_id || '')); }).length;
    cb.checked = selectable.length > 0 && picked === selectable.length;
    cb.indeterminate = picked > 0 && picked < selectable.length;
  }
}

// 只就地同步可见卡片的按钮文字/禁用态、复选框和选中高亮，不重建卡片 DOM：
// 避免点一下下载或勾一下复选框就丢失按钮焦点、文本选择和滚动位置。
function syncVisibleItemCardsUI() {
  if (typeof downloadedSet === 'undefined') return;
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var nodes = document.querySelectorAll('.dynamic-card[data-id]');
  for (var i = 0; i < nodes.length; i++) {
    var node = nodes[i];
    var id = String((node.dataset && node.dataset.id) || '');
    if (!id) continue;
    var isDl = downloadedSet.has(id);
    node.classList.toggle('selected', selectedIds.has(id));
    var lockDl = isDl && !isLocal;
    var cb = node.querySelector('.item-checkbox');
    var ph = node.querySelector('.item-checkbox-placeholder');
    if (cb) {
      cb.checked = selectedIds.has(id);
      if (lockDl) {
        var sp = document.createElement('span');
        sp.className = 'item-checkbox-placeholder';
        cb.parentNode.replaceChild(sp, cb);
      }
    } else if (ph && !lockDl) {
      var tmp = document.createElement('div');
      tmp.innerHTML = '<input type="checkbox" class="item-checkbox" data-id="' + escapeAttr(id) + '"' +
        (selectedIds.has(id) ? ' checked' : '') + ' onchange="onItemCheck(this.dataset.id, this.checked)">';
      if (tmp.firstElementChild) ph.parentNode.replaceChild(tmp.firstElementChild, ph);
    }
    var btn = node.querySelector('.btn-download');
    if (btn) {
      btn.className = lockDl ? 'btn-download downloaded' : 'btn-download';
      btn.disabled = lockDl;
      btn.textContent = lockDl ? '已下载' : '下载';
      btn.title = (isDl && isLocal) ? '服务器已下载过，点此保存到当前设备' : '';
    }
  }
}

function toggleSelectAll(checked) {
  selectableVisibleItems().forEach(function (it) {
    var id = String(it.aweme_id || '');
    if (checked) selectedIds.add(id); else selectedIds.delete(id);
  });
  syncVisibleItemCardsUI();
  updateSelectedCount();
}

function onItemCheck(id, checked) {
  id = String(id || '');
  if (!id) return;
  if (checked) selectedIds.add(id); else selectedIds.delete(id);
  var nodes = document.querySelectorAll('.dynamic-card[data-id="' + id + '"]');
  for (var i = 0; i < nodes.length; i++) nodes[i].classList.toggle('selected', !!checked);
  updateSelectedCount();
}

function renderAuthorCard(items) {
  var card = document.getElementById('userCard');
  if (!card) return;
  if (!items || !items.length) {
    card.classList.add('hidden');
    currentAuthor = null;
    if (typeof updateUserActionButtons === 'function') updateUserActionButtons();
    return;
  }
  var keys = new Set(items.map(function (it) { return it.sec_uid || it.author_uid || it.author || ''; }));
  if (keys.size !== 1) {
    card.classList.add('hidden');
    currentAuthor = null;
    if (typeof updateUserActionButtons === 'function') updateUserActionButtons();
    return;
  }
  var first = items[0];
  var name = first.author || '未知作者';
  var uid = first.author_uid || first.sec_uid || '';
  currentAuthor = {
    sec_uid: String(first.sec_uid || ''),
    author_uid: String(first.author_uid || ''),
    author_unique_id: String(first.author_unique_id || ''),
    author: String(first.author || ''),
    avatar: String(first.avatar || '')
  };
  var nameEl = document.getElementById('userName');
  if (nameEl) nameEl.textContent = name;
  var uidEl = document.getElementById('userUid');
  if (uidEl) uidEl.textContent = first.author_unique_id ? ('抖音号：' + first.author_unique_id) : '';
  var signEl = document.getElementById('userSign');
  if (signEl) signEl.textContent = '';
  var countLabel = document.getElementById('userItemCountLabel');
  if (countLabel) countLabel.textContent = '作品数';
  var countEl = document.getElementById('userItemCount');
  if (countEl) countEl.textContent = String(items.length);
  if (typeof setUserAvatar === 'function') setUserAvatar(first.avatar, name);
  card.classList.remove('hidden');
  if (typeof updateUserActionButtons === 'function') updateUserActionButtons();
}

async function doSearch() {
  var input = document.getElementById('searchInput');
  var text = input ? input.value.trim() : '';
  if (!text) { showToast('请先输入抖音视频链接或视频 ID', 'warn'); return; }
  if (typeof isUserInput === 'function' && isUserInput(text)) {
    await doUserSearch(text);
    return;
  }
  var singleVideo = isSingleVideoInput(text);
  var seq = ++searchSeq;
  var content = document.getElementById('content');
  userMode = false;
  currentUser = null;
  currentAuthor = null;
  if (typeof resetUserPageState === 'function') resetUserPageState();
  userLoadSeq++;
  var tabsEl = document.getElementById('tabs');
  if (tabsEl) tabsEl.classList.add('hidden');
  var card = document.getElementById('userCard');
  if (card) card.classList.add('hidden');
  if (content) content.innerHTML = '<div class="loading"><div class="spinner"></div>' +
    (singleVideo ? '正在解析视频…' : '正在解析链接…') + '</div>';
  try {
    var endpoint = singleVideo ? '/api/video/resolve' : '/api/resolve';
    var d = await api(endpoint, { method: 'POST', body: JSON.stringify({ text: text }) });
    if (seq !== searchSeq) return;
    parsedItems = (d.items || []).map(normalizeItem);
    if (singleVideo) parsedItems = parsedItems.slice(0, 1);
    lastResolveErrors = d.errors || [];
    selectedIds = new Set();
    currentTab = 'all';
    setActiveTabUI();
    updateTabCounts();
    renderAuthorCard(parsedItems);
    renderCurrentItems();
    if (!parsedItems.length) showToast('未解析到可下载作品', 'warn');
  } catch (e) {
    if (seq !== searchSeq) return;
    // 原解析失败时尝试按作者主页兜底
    if (typeof tryUserFallback === 'function') {
      var fallbackUser = await tryUserFallback(text, seq);
      if (seq !== searchSeq) return;
      if (fallbackUser && typeof applyUserHome === 'function') {
        await applyUserHome(fallbackUser, seq);
        return;
      }
    }
    parsedItems = [];
    lastResolveErrors = [];
    selectedIds = new Set();
    userMode = false;
    currentUser = null;
    currentAuthor = null;
    updateTabCounts();
    if (typeof updateUserActionButtons === 'function') updateUserActionButtons();
    if (card) card.classList.add('hidden');
    if (content) {
      content.innerHTML = '<div class="empty"><div class="icon"><svg class="i i-warn"><use href="#ic-error"/></svg></div>' +
        '<div>' + escapeHtml(e.message || '解析失败') + '</div>' +
        '<div class="empty-hint">' + (singleVideo
          ? '请检查视频链接或视频 ID 是否正确、作品是否公开'
          : '请检查链接是否有效、作品是否公开') + '</div></div>';
    }
    showToast(e.message || '解析失败', 'err');
  }
}

function isSingleVideoInput(text) {
  var t = String(text || '').trim();
  if (!t) return false;
  var urls = t.match(/https?:\/\/[^\s<>"'，。！？、）)]+/gi) || [];
  var cleaned = t;
  urls.forEach(function (u) { cleaned = cleaned.split(u).join(' '); });
  var ids = [];
  var re = /(?:^|\D)(\d{15,25})(?!\d)/g;
  var m;
  while ((m = re.exec(cleaned)) !== null) {
    if (ids.indexOf(m[1]) < 0) ids.push(m[1]);
  }
  if (urls.length === 1 && ids.length === 0) {
    var u = urls[0].toLowerCase();
    if (/douyin\.com\/user\//i.test(u) || /\/share\/user\//i.test(u)) return false;
    if (/v\.douyin\.com\//i.test(u) || /douyin\.com\/(video|note|slides)\//i.test(u)
        || /\/share\/(video|note|slides)\//i.test(u)
        || /[?&](modal_id|vid|item_id)=\d{15,25}/i.test(u)) {
      return true;
    }
    return false;
  }
  return urls.length === 0 && ids.length === 1;
}
