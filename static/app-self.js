// app-self.js - 我的抖音：顶部头像胶囊 + 点击查看点赞/收藏作品（BLBLD 式翻页）

var selfProfile = null;
var selfProfileLoading = false;
var selfProfileSeq = 0;
var selfProfileError = '';
var selfViewOpen = false;
var selfActiveTab = 'likes';
var selfPerPage = 12; // 与 BLBLD 的 SELF_PER_PAGE 一致
var selfItems = { likes: [], favorites: [] };      // 已加载的连续条目缓冲
var selfCursor = { likes: 0, favorites: 0 };
var selfHasMore = { likes: false, favorites: false };
var selfLoaded = { likes: false, favorites: false };
var selfLoadingTab = { likes: false, favorites: false };
var selfError = { likes: '', favorites: '' };
var selfPage = { likes: 1, favorites: 1 };
var selfSeq = { likes: 0, favorites: 0 };
var selfFavFolderId = '';          // '' = 全部收藏；非空 = 选中的抖音收藏夹
var selfFavFolders = [];
var selfFavFoldersLoaded = false;
var selfFavFoldersLoading = false;
var selfFavFoldersError = '';

function _selfProfileAvatarUrl(p) {
  return (p && p.avatar) ? avatarImageUrl(String(p.avatar), 160) : '';
}

function renderSelfChip() {
  var chip = document.getElementById('selfChip');
  if (!chip) return;
  var auth = authUser || '';
  if (!auth) {
    chip.classList.add('hidden');
    return;
  }
  chip.classList.remove('hidden');
  var prof = selfProfile || null;
  var name = (prof && prof.nickname) ? String(prof.nickname) : auth;
  var nm = document.getElementById('selfChipName');
  if (nm) nm.textContent = name;
  var img = document.getElementById('selfChipAvatar');
  var fb = document.getElementById('selfChipFallback');
  var av = _selfProfileAvatarUrl(prof);
  if (img && av) {
    img.onload = function () {
      img.classList.remove('hidden');
      if (fb) fb.classList.add('hidden');
    };
    img.onerror = function () { thumbError(this, 'avatar'); };
    img.src = av;
    if (fb) fb.textContent = (name || '抖').slice(0, 1);
  } else {
    if (img) { img.classList.add('hidden'); img.removeAttribute('src'); }
    if (fb) { fb.textContent = (name || '抖').slice(0, 1).toUpperCase(); fb.classList.remove('hidden'); }
  }
}

async function loadSelfProfile(force) {
  if (selfProfileLoading) return;
  if (!authUser) {
    selfProfile = null;
    renderSelfChip();
    return;
  }
  selfProfileLoading = true;
  var _pseq = ++selfProfileSeq;
  try {
    var url = '/api/self/info' + (force ? '?refresh=1' : '');
    var d = await api(url);
    if (_pseq !== selfProfileSeq) return;
    if (d && d.ok && d.logged_in && d.profile) {
      var prev = selfProfile || {};
      var prevId = String(prev.uid || prev.sec_uid || prev.unique_id || '');
      var newId = String(d.profile.uid || d.profile.sec_uid || d.profile.unique_id || '');
      if (prevId && newId && prevId !== newId) resetSelfData();
      selfProfile = d.profile;
      selfProfileError = '';
    } else if (d && d.ok === false) {
      selfProfileError = d.error || '';
    } else {
      selfProfile = null;
      selfProfileError = '';
      resetSelfData();
    }
  } catch (e) {
    if (_pseq !== selfProfileSeq) return;
    selfProfileError = (e && e.message) || '读取失败';
  } finally {
    if (_pseq !== selfProfileSeq) return;
    selfProfileLoading = false;
    renderSelfChip();
    if (selfViewOpen) {
      renderSelfHeader();
      renderSelfContent();
      if (selfProfile && !selfLoaded[selfActiveTab] && !selfLoadingTab[selfActiveTab]) {
        loadSelfPage(1);
      }
    }
  }
}

function onCookieStatusRefreshed(hasCookie) {
  if (!hasCookie) {
    selfProfile = null;
    selfProfileError = '';
    resetSelfData();
    renderSelfChip();
    if (selfViewOpen) {
      renderSelfHeader();
      renderSelfContent();
    }
    return;
  }
  loadSelfProfile(false);
}

function resetSelfData() {
  // 递增而不是归零：旧账号在途请求的 seq 不能与重置后的新请求撞号。
  selfProfileSeq++;
  selfProfileLoading = false;
  selfProfile = null;
  selfItems = { likes: [], favorites: [] };
  selfCursor = { likes: 0, favorites: 0 };
  selfHasMore = { likes: false, favorites: false };
  selfLoaded = { likes: false, favorites: false };
  selfLoadingTab = { likes: false, favorites: false };
  selfError = { likes: '', favorites: '' };
  selfPage = { likes: 1, favorites: 1 };
  selfSeq.likes = (selfSeq.likes || 0) + 1;
  selfSeq.favorites = (selfSeq.favorites || 0) + 1;
  selfFavFolderId = '';
  selfFavFolders = [];
  selfFavFoldersLoaded = false;
  selfFavFoldersLoading = false;
  selfFavFoldersError = '';
  renderSelfFavFolders();
}

function renderSelfHeader() {
  var prof = selfProfile || null;
  var name = (prof && prof.nickname) ? String(prof.nickname) : (authUser || '我的抖音');
  var nameEl = document.getElementById('selfViewName');
  if (nameEl) nameEl.textContent = name;
  var uidEl = document.getElementById('selfViewUid');
  if (uidEl) {
    if (prof && (prof.unique_id || prof.uid || prof.sec_uid)) {
      uidEl.textContent = prof.unique_id ? ('抖音号：' + prof.unique_id) : ('UID：' + (prof.uid || prof.sec_uid));
    } else {
      uidEl.textContent = '';
    }
  }
  var img = document.getElementById('selfViewAvatar');
  var fb = document.getElementById('selfViewAvatarFallback');
  var av = _selfProfileAvatarUrl(prof);
  if (img && av) {
    img.onload = function () { img.style.display = ''; if (fb) fb.style.display = 'none'; };
    img.onerror = function () { thumbError(this, 'avatar'); };
    img.src = av;
    if (fb) { fb.textContent = (name || '抖').slice(0, 1); fb.style.display = 'none'; }
  } else {
    if (img) img.style.display = 'none';
    if (fb) { fb.textContent = (name || '抖').slice(0, 1); fb.style.display = 'flex'; }
  }
  updateSelfTabCounts();
}

function selfDeclaredCount(tab) {
  var prof = selfProfile || {};
  if (tab === 'likes') return parseInt(prof.favoriting_count || 0, 10) || 0;
  if (selfFavFolderId) {
    for (var i = 0; i < (selfFavFolders || []).length; i++) {
      if (String(selfFavFolders[i].id) === String(selfFavFolderId)) {
        return parseInt(selfFavFolders[i].media_count || 0, 10) || 0;
      }
    }
  }
  return parseInt(prof.collect_count || 0, 10) || 0;
}

function selfTotalPages(tab) {
  var loaded = (selfItems[tab] || []).length;
  if (selfLoaded[tab] && !selfHasMore[tab]) {
    return Math.max(1, Math.ceil(loaded / selfPerPage));
  }
  var declared = selfDeclaredCount(tab);
  var count = Math.max(declared, loaded);
  return Math.max(1, Math.ceil(count / selfPerPage));
}

function selfTotalCount(tab) {
  var loaded = (selfItems[tab] || []).length;
  var pages = selfTotalPages(tab);
  var declared = selfDeclaredCount(tab);
  if (selfLoaded[tab] && !selfHasMore[tab]) return loaded;
  if (declared > 0) return declared;
  return Math.max(loaded, (pages - 1) * selfPerPage + (selfHasMore[tab] ? selfPerPage : 0));
}

function updateSelfTabCounts() {
  var lc = document.getElementById('selfLikeCount');
  var fc = document.getElementById('selfFavCount');
  if (lc) lc.textContent = String(selfTotalCount('likes'));
  if (fc) fc.textContent = String(selfTotalCount('favorites'));
}

function renderSelfFavFolders() {
  var box = document.getElementById('selfFavFolderTabs');
  if (!box) return;
  var show = selfActiveTab === 'favorites';
  box.classList.toggle('hidden', !show);
  box.style.display = show ? 'flex' : 'none';
  if (!show) return;
  var prof = selfProfile || {};
  var total = parseInt(prof.collect_count || 0, 10) || 0;
  var html = '<div class="fav-sub-tab' + (!selfFavFolderId ? ' active' : '') +
    '" data-fav-folder="" onclick="switchSelfFavFolder(this)" title="全部收藏">全部收藏 <span>' + total + '</span></div>';
  var folders = selfFavFolders || [];
  for (var i = 0; i < folders.length; i++) {
    var f = folders[i] || {};
    var id = String(f.id || '');
    if (!id) continue;
    var title = String(f.title || '未命名收藏夹');
    var cnt = parseInt(f.media_count || 0, 10) || 0;
    html += '<div class="fav-sub-tab' + (String(selfFavFolderId) === id ? ' active' : '') +
      '" data-fav-folder="' + escapeAttr(id) + '" onclick="switchSelfFavFolder(this)" title="' + escapeAttr(title) + '">' +
      escapeHtml(title) + ' <span>' + cnt + '</span></div>';
  }
  box.innerHTML = html;
}

async function loadSelfFavFolders() {
  if (selfFavFoldersLoading) return;
  selfFavFoldersLoading = true;
  selfFavFoldersError = '';
  try {
    var d = await api('/api/self/favorite-folders');
    if (!d || d.ok === false) throw new Error((d && d.error) || '加载收藏夹失败');
    selfFavFolders = Array.isArray(d.folders) ? d.folders : [];
    selfFavFoldersLoaded = true;
  } catch (e) {
    selfFavFoldersError = (e && e.message) || '加载收藏夹失败';
  } finally {
    selfFavFoldersLoading = false;
    renderSelfFavFolders();
  }
}

function switchSelfFavFolder(el) {
  if (!el) return;
  var id = el.dataset ? String(el.dataset.favFolder || '') : '';
  if (id === selfFavFolderId) return;
  selfFavFolderId = id;
  selfItems.favorites = [];
  selfCursor.favorites = 0;
  selfHasMore.favorites = false;
  selfLoaded.favorites = false;
  selfLoadingTab.favorites = false;
  selfError.favorites = '';
  selfPage.favorites = 1;
  selfSeq.favorites++;
  renderSelfFavFolders();
  if (!authUser) return;
  loadSelfPage(1);
}

function _selfTabLabel(tab) {
  return tab === 'favorites' ? '收藏' : '点赞';
}

function selfCardHtml(it, source) {
  it = it || {};
  var id = String(it.aweme_id || '');
  var title = String(it.title || it.desc || '无标题');
  var author = String(it.author || '未知作者');
  var kind = it.kind === 'image' ? 'image' : 'video';
  var co = Array.isArray(it.co_creators) ? it.co_creators : [];
  var isCoop = !!(it.is_cooperation || co.length);
  var coNames = co.map(function (x) {
    return x && (x.nickname || x.name || '');
  }).filter(Boolean);
  var coopBadge = isCoop
    ? '<span class="coop-tag" title="' + escapeAttr('主作者：' + author + '\n共创作者：' + (coNames.join('、') || '-')) + '">共创</span>'
    : '';
  var cover = it.cover ? thumbUrl(it.cover) : '';
  // 视频作品与动态卡一致：注册播放地址到 dydVideoById 并提供封面左下角播放按钮（右下角留给时长角标）
  var playBtnHtml = '';
  if (kind === 'video' && id) {
    (window.dydVideoById = window.dydVideoById || {})[id] = {
      urls: Array.isArray(it.video_urls) ? it.video_urls.slice() : [],
      title: title,
      cover: it.preview_cover || it.cover || ''
    };
    if (cover) {
      playBtnHtml = '<button type="button" class="dy-play-btn" onclick="event.stopPropagation();openDydVideo(this.closest(\'.self-card\').dataset.id)" aria-label="播放视频" title="播放视频"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" fill="currentColor"/></svg></button>';
    }
  }
  var imgHtml = cover
    ? '<img class="sc-cover" loading="lazy" src="' + escapeAttr(cover) + '" alt="' + escapeAttr(title) + '" onerror="thumbError(this,\'fade25\')">'
    : '<div class="sc-cover" style="display:flex;align-items:center;justify-content:center;color:var(--text-sub);font-size:12px;">无封面</div>';
  var badge;
  if (kind === 'image') {
    var n = (it.images && it.images.length) ? it.images.length : 0;
    badge = '图文' + (n ? ' · ' + n + ' 张' : '');
  } else {
    badge = (typeof fmtDuration === 'function' && it.duration_sec) ? fmtDuration(it.duration_sec) : '视频';
  }
  var link = typeof safeHttpUrl === 'function' ? safeHttpUrl(it.share_url || it.source_url || '') : String(it.share_url || it.source_url || '');
  var isDl = !!(id && ((typeof downloadedSet !== 'undefined' && downloadedSet.has(id)) || it.downloaded));
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var direct = link ? '<a class="btn-direct" href="' + escapeAttr(link) + '" target="_blank" rel="noopener">直达</a>' : '';
  var dlBtn = '';
  if (isDl && !isLocal) {
    dlBtn = '<button class="btn-download downloaded" disabled>已下载</button>';
  } else if (link) {
    dlBtn = '<button class="btn-download" title="' + escapeAttr(isDl ? '服务器已下载过，点此保存到当前设备' : '') + '" data-url="' + escapeAttr(link) + '" data-id="' + escapeAttr(id) + '" data-source="' + escapeAttr(source || '') + '" onclick="selfGoDownload(this.dataset.url, this.dataset.source, this.dataset.id)">' + '下载</button>';
  }
  var awemeType = (it.aweme_type !== undefined && it.aweme_type !== null && String(it.aweme_type) !== '')
    ? String(it.aweme_type) : (kind === 'image' ? '68' : '0');
  var removeKind = source === 'likes' ? 'likes' : 'favorites';
  var removeBtn = id
    ? '<button class="btn-remove" data-remove-kind="' + removeKind + '" data-aweme-id="' + escapeAttr(id) +
      '" data-aweme-type="' + escapeAttr(awemeType) + '" onclick="removeSelfItem(this)">移除</button>'
    : '';
  // 收藏作者：加入/移出「常用作者」（与顶部「收藏当前」同一份 favUps）
  var sec = String(it.sec_uid || '');
  var isFav = !!(sec && typeof isFavUp === 'function' && isFavUp(sec));
  var favBtn = sec
    ? '<button class="btn-favup sc-fav-btn' + (isFav ? ' added' : '') + '"' + (isFav ? ' disabled' : '') + ' data-fav-sec="' + escapeAttr(sec) +
      '" data-fav-name="' + escapeAttr(author) + '" data-fav-avatar="' + escapeAttr(String(it.avatar || '')) +
      '" onclick="selfToggleFavAuthor(this)" title="' + escapeAttr(isFav ? '已收藏；如需移除请到「常用作者」列表点 ×' : '把作者加入常用作者') + '">' +
      (isFav ? '已收藏' : '收藏作者') + '</button>'
    : '';
  // 操作栏统一顺序：收藏作者 → 移除 → 直达 → 下载，与 BLD 保持一致
  var actions = (favBtn || removeBtn || direct || dlBtn) ? (favBtn + removeBtn + direct + dlBtn) : '';
  return '<div class="self-card" data-id="' + escapeAttr(id) + '">' +
    '<div class="sc-cover-wrap">' + imgHtml + playBtnHtml + '<span class="sc-duration">' + escapeHtml(badge) + '</span></div>' +
    '<div class="sc-body">' +
      '<div class="sc-title" title="' + escapeAttr(title) + '">' + escapeHtml(title) + '</div>' +
      '<div class="sc-owner"><span class="sc-owner-name">@' + escapeHtml(author) + '</span>' + coopBadge + '</div>' +
      (actions ? '<div class="dy-actions">' + actions + '</div>' : '') +
    '</div>' +
  '</div>';
}

function selfToggleFavAuthor(btn) {
  if (!btn || typeof toggleFavUpAuthor !== 'function') return;
  toggleFavUpAuthor(btn.dataset.favSec || '', btn.dataset.favName || '', btn.dataset.favAvatar || '');
}

// 常用作者变化后，原地刷新当前「我的抖音」卡片上的收藏按钮状态（不重渲染、不丢滚动）
function refreshSelfFavButtons() {
  var box = document.getElementById('selfContent');
  if (!box) return;
  var btns = box.querySelectorAll('.sc-fav-btn');
  for (var i = 0; i < btns.length; i++) {
    var sec = btns[i].dataset.favSec || '';
    var on = !!(sec && typeof isFavUp === 'function' && isFavUp(sec));
    btns[i].classList.toggle('added', on);
    btns[i].disabled = on;
    btns[i].textContent = on ? '已收藏' : '收藏作者';
    btns[i].title = on ? '已收藏；如需移除请到「常用作者」列表点 ×' : '把作者加入常用作者';
  }
}

// 下载完成后只更新当前视图卡片的「已下载」按钮，不重渲染整页、不丢滚动/翻页位置
function refreshSelfDownloadedButtons() {
  var box = document.getElementById('selfContent');
  if (!box || typeof downloadedSet === 'undefined') return;
  var isLocal = typeof isLocalDownloadMode === 'function' && isLocalDownloadMode();
  var cards = box.querySelectorAll('.self-card');
  for (var i = 0; i < cards.length; i++) {
    var id = String(cards[i].dataset.id || '');
    if (!id || !downloadedSet.has(id)) continue;
    var btn = cards[i].querySelector('.btn-download');
    if (!btn) continue;
    if (isLocal) {
      if (btn.getAttribute('data-url')) {
        btn.classList.remove('downloaded');
        btn.disabled = false;
        btn.textContent = '下载';
        btn.title = '服务器已下载过，点此保存到当前设备';
      }
    } else if (!btn.classList.contains('downloaded')) {
      btn.classList.add('downloaded');
      btn.disabled = true;
      btn.textContent = '已下载';
      btn.removeAttribute('onclick');
    }
  }
}

function renderSelfContent() {
  var box = document.getElementById('selfContent');
  if (!box) return;
  renderSelfFavFolders();
  var tab = selfActiveTab;
  var label = _selfTabLabel(tab);
  var buffer = selfItems[tab] || [];
  var page = selfPage[tab] || 1;
  var loading = !!selfLoadingTab[tab];
  var err = selfError[tab] || '';
  var totalPages = selfTotalPages(tab);
  if (page > totalPages) page = totalPages;
  var start = (page - 1) * selfPerPage;
  var items = buffer.slice(start, start + selfPerPage);
  updateSelfTabCounts();

  if (!authUser) {
    box.innerHTML = '<div class="empty"><div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div><div>请先登录 DYD</div></div>';
    return;
  }
  if (!selfProfile && !selfProfileLoading) {
    var noCookieMsg = '未获取到你的抖音账号信息，请先在「设置 → 账号设置」填写抖音 Cookie';
    if (/未设置|Cookie|登录|过期|无效/i.test(err)) noCookieMsg = err;
    box.innerHTML = '<div class="empty"><div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div>' +
      '<div>' + escapeHtml(noCookieMsg) + '</div>' +
      '<div class="empty-hint" style="margin-top:10px;">' +
      '<button class="btn-secondary" onclick="closeSelfView();openAccountModal()">去账号设置填写 Cookie</button></div></div>';
    return;
  }
  if (loading && (buffer.length < page * selfPerPage) && (selfHasMore[tab] || !selfLoaded[tab])) {
    box.innerHTML = '<div class="empty"><div class="icon"><svg class="i i-spin"><use href="#ic-loading"/></svg></div><div>正在加载第 ' + page + ' 页…</div></div>';
    return;
  }
  if (err && !items.length) {
    box.innerHTML = '<div class="empty"><div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div>' +
      '<div>' + escapeHtml(err) + '</div><div class="empty-hint" style="margin-top:10px;">' +
      '<button class="btn-secondary" onclick="retrySelfTab()">重试</button></div></div>';
    return;
  }
  if (!items.length) {
    box.innerHTML = '<div class="empty"><div class="icon"><svg class="i"><use href="#ic-inbox"/></svg></div><div>还没有' + label + '作品</div></div>';
    return;
  }
  var html = '<div class="self-grid">';
  for (var i = 0; i < items.length; i++) html += selfCardHtml(items[i], tab);
  html += '</div>';
  if (totalPages > 1) {
    html += renderPagination(page, totalPages, 'loadSelfPage');
  }
  if (err) {
    html += '<div class="auto-adv-foot" style="text-align:center;color:#f0883e;margin-top:8px;">' + escapeHtml(err) + '</div>';
  }
  box.innerHTML = html;
}

async function openSelfView() {
  if (!authUser) return;
  if (typeof closeNavSettings === 'function') closeNavSettings();
  selfViewOpen = true;
  var view = document.getElementById('selfView');
  if (view) view.classList.remove('hidden');
  document.body.classList.add('self-open');
  var tabs = document.querySelectorAll('#selfTabs .self-tab');
  for (var i = 0; i < tabs.length; i++) {
    tabs[i].classList.toggle('active', tabs[i].getAttribute('data-stab') === selfActiveTab);
  }
  renderSelfHeader();
  renderSelfContent();
  if (!selfFavFoldersLoaded && !selfFavFoldersLoading) loadSelfFavFolders();
  if (typeof refreshDownloadedIndex === 'function') {
    refreshDownloadedIndex().then(function () {
      if (selfViewOpen) refreshSelfDownloadedButtons();
    }).catch(function () {});
  }
  if (!selfProfile && !selfProfileLoading) {
    await loadSelfProfile(false);
  }
  if (selfProfile && !selfLoaded[selfActiveTab] && !selfLoadingTab[selfActiveTab]) {
    loadSelfPage(selfPage[selfActiveTab] || 1);
  }
}

function closeSelfView() {
  selfViewOpen = false;
  var view = document.getElementById('selfView');
  if (view) view.classList.add('hidden');
  document.body.classList.remove('self-open');
}

function switchSelfTab(tab) {
  if (tab !== 'likes' && tab !== 'favorites') return;
  if (tab === 'favorites' && !selfFavFoldersLoaded && !selfFavFoldersLoading) loadSelfFavFolders();
  if (selfActiveTab === tab && selfLoaded[tab]) {
    renderSelfContent();
    return;
  }
  selfActiveTab = tab;
  var tabs = document.querySelectorAll('#selfTabs .self-tab');
  for (var i = 0; i < tabs.length; i++) {
    tabs[i].classList.toggle('active', tabs[i].getAttribute('data-stab') === tab);
  }
  renderSelfContent();
  if (!selfLoaded[tab] && !selfLoadingTab[tab]) {
    loadSelfPage(selfPage[tab] || 1);
  }
}

function retrySelfTab() {
  loadSelfPage(selfPage[selfActiveTab] || 1);
}

async function loadSelfPage(page) {
  if (!authUser) return;
  var tab = selfActiveTab;
  if (tab !== 'likes' && tab !== 'favorites') return;
  page = Math.max(1, parseInt(page, 10) || 1);
  var totalPages = selfTotalPages(tab);
  if (page > totalPages) return;
  selfPage[tab] = page;
  var seq = ++selfSeq[tab];
  selfLoadingTab[tab] = true;
  selfError[tab] = '';
  renderSelfContent();

  try {
    var need = page * selfPerPage;
    var guard = 0;
    while ((selfItems[tab] || []).length < need && (selfHasMore[tab] || !selfLoaded[tab]) && guard++ < 50) {
      var prevCursor = selfCursor[tab];
      var url = (tab === 'likes' ? '/api/self/likes' : '/api/self/favorites') +
        '?cursor=' + encodeURIComponent(selfCursor[tab] || 0) + '&count=18';
      if (tab === 'favorites' && selfFavFolderId) {
        url += '&collects_id=' + encodeURIComponent(selfFavFolderId);
      }
      var d = await api(url);
      if (seq !== selfSeq[tab]) return;
      if (!d || d.ok === false) throw new Error((d && d.error) || '加载失败');
      var incoming = Array.isArray(d.items) ? d.items : [];
      var base = selfItems[tab] || [];
      var seen = {};
      base.forEach(function (it) { seen[String(it.aweme_id || '')] = true; });
      var added = 0;
      incoming.forEach(function (it) {
        var id = String(it.aweme_id || '');
        if (id && seen[id]) return;
        if (id) seen[id] = true;
        base.push(it);
        added++;
      });
      selfItems[tab] = base;
      selfCursor[tab] = (d.cursor != null) ? d.cursor : 0;
      selfHasMore[tab] = !!d.has_more;
      selfLoaded[tab] = true;
      var cursorSame = String(selfCursor[tab]) === String(prevCursor);
      if (!incoming.length || added === 0 || cursorSame) {
        selfHasMore[tab] = false;
        break;
      }
    }
    if ((selfItems[tab] || []).length < need) selfHasMore[tab] = false;
    var totalNow = selfTotalPages(tab);
    if (page > totalNow) page = totalNow;
    selfPage[tab] = page;
    selfLoadingTab[tab] = false;
    renderSelfContent();
    var view = document.getElementById('selfView');
    if (view) view.scrollTop = 0;
  } catch (e) {
    if (seq !== selfSeq[tab]) return;
    selfLoadingTab[tab] = false;
    selfError[tab] = (e && e.message) || '加载失败';
    renderSelfContent();
  }
}

async function selfGoDownload(url, source, awemeId) {
  url = String(url || '').trim();
  if (!url) return;
  var id = String(awemeId || '');
  var target = (typeof getDownloadTarget === 'function') ? getDownloadTarget() : 'server';
  try {
    var d = await api('/api/download', {
      method: 'POST', body: JSON.stringify({ url: url, force: false, source: source || '', aweme_id: id, target: target })
    });
    if (d && d.already_downloaded) {
      if (id && typeof downloadedSet !== 'undefined') downloadedSet.add(id);
      showToast('该作品已下载过', 'warn');
      refreshSelfDownloadedButtons();
      return;
    }
    if (d && d.already_active) {
      showToast('已有相同下载任务在进行', 'warn');
      if (typeof setDownloadPanelOpen === 'function') setDownloadPanelOpen(true);
      if (typeof kickStatusPoll === 'function') kickStatusPoll();
      return;
    }
    showToast(target === 'local' ? '已提交本地下载：服务器完成后自动保存到当前设备' : '已加入下载队列');
    if (typeof setDownloadPanelOpen === 'function') setDownloadPanelOpen(true);
    if (typeof kickStatusPoll === 'function') kickStatusPoll();
  } catch (e) {
    showToast((e && e.message) || '提交下载失败', 'err');
  }
}

// 从点赞/收藏列表移除作品：只操作抖音账号列表，不动本地下载记录与文件
async function removeSelfItem(btn) {
  if (!btn || btn.disabled) return;
  var kind = btn.dataset.removeKind === 'likes' ? 'likes' : 'favorites';
  var aid = String(btn.dataset.awemeId || '');
  var awemeType = parseInt(btn.dataset.awemeType, 10);
  if (isNaN(awemeType) || awemeType < 0) awemeType = 0;
  if (!aid) return;
  var isLikes = kind === 'likes';
  var card = btn.closest ? btn.closest('.self-card') : null;
  var titleEl = card ? card.querySelector('.sc-title') : null;
  var title = (titleEl && titleEl.textContent) || '该作品';
  var ok = await askConfirm({
    title: isLikes ? '取消点赞' : '取消收藏',
    message: '确定把「' + title + '」从' + (isLikes ? '点赞' : '收藏') + '列表移除吗？',
    foot: isLikes
      ? '只取消抖音账号的点赞，不会删除本地下载记录和文件；需要时可回到抖音重新点赞。'
      : '只取消抖音账号的收藏，不会删除本地下载记录和文件；需要时可回到抖音重新收藏。',
    okText: '移除',
    danger: true
  });
  if (!ok) return;
  btn.disabled = true;
  var oldText = btn.textContent;
  btn.textContent = '移除中…';
  try {
    var d = await api('/api/self/' + kind + '/remove', {
      method: 'POST',
      body: JSON.stringify({ aweme_id: aid, aweme_type: awemeType })
    });
    if (!d || d.ok === false || d.error) throw new Error((d && d.error) || '移除失败');
    showToast(isLikes ? '已取消点赞' : '已取消收藏');
    var list = (selfItems[kind] || []).filter(function (x) {
      return String(x.aweme_id || '') !== aid;
    });
    selfItems[kind] = list;
    if (selfProfile) {
      var field = isLikes ? 'favoriting_count' : 'collect_count';
      var v = parseInt(selfProfile[field] || 0, 10);
      if (v > 0) selfProfile[field] = v - 1;
    }
    if (!isLikes) {
      selfFavFoldersLoaded = false;
      loadSelfFavFolders();
    }
    var loadedPages = Math.max(1, Math.ceil(list.length / selfPerPage));
    if ((selfPage[kind] || 1) > loadedPages) selfPage[kind] = loadedPages;
    renderSelfContent();
  } catch (e) {
    showToast('移除失败：' + ((e && e.message) || '网络异常'), 'err');
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

document.addEventListener('keydown', function (e) {
  if ((e.key === 'Escape' || e.key === 'Esc') && selfViewOpen) {
    // 确认框/预览等更高层弹层打开时交给通用 Esc 逻辑，不能先把「我的」关掉。
    if (document.querySelector('.modal-overlay.show, .img-preview-overlay.show, .video-preview-overlay.show')) return;
    e.preventDefault();
    e.stopPropagation();
    closeSelfView();
  }
}, true);
