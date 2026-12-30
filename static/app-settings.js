// app-settings.js - 下载设置弹窗（与 BLBLD 对齐：下载行为 + 保存与命名）

var downloadTargetPref = 'server';
function getDownloadTarget() {
  return downloadTargetPref === 'local' ? 'local' : 'server';
}
function isLocalDownloadMode() {
  return getDownloadTarget() === 'local';
}
function updateLocalTargetBadge() {
  var el = document.getElementById('localTargetBadge');
  if (el) el.classList.toggle('hidden', !isLocalDownloadMode());
}
// 页面加载/登录后主动同步服务端下载去向配置（不必等用户打开下载设置弹窗），
// 否则刷新页面后直接点下载会拿默认的 server 覆盖服务端已保存的 local。
async function syncDownloadTarget() {
  try {
    var d = await api('/api/config');
    var c = (d && d.config) || {};
    downloadTargetPref = c.download_target === 'local' ? 'local' : 'server';
    updateDownloadTargetUI();
  } catch (e) {}
}
function updateDownloadTargetUI() {
  updateLocalTargetBadge();
  var sel = document.getElementById('downloadTargetSelect');
  if (sel && sel.value !== getDownloadTarget()) sel.value = getDownloadTarget();
  var hint = document.getElementById('downloadTargetHint');
  if (hint) {
    hint.textContent = getDownloadTarget() === 'local'
      ? '仅影响本页手动下载：服务器下载到临时目录后自动推送到当前浏览器，完整传完即删暂存文件；不写入服务器历史、不上传网盘。自动监控与直播录制仍保存到服务器；多文件自动打 zip。'
      : '保存到服务器下载目录，按模板分目录，写入下载历史并参与网盘同步。';
  }
  if (sel && !sel._dydBound) {
    sel._dydBound = true;
    sel.addEventListener('change', function () {
      // 只预览说明文字，不改生效变量和顶栏胶囊；只有点「保存设置」成功后才生效
      var hint = document.getElementById('downloadTargetHint');
      if (hint) hint.textContent = sel.value === 'local'
        ? '仅影响本页手动下载：服务器下载到临时目录后自动推送到当前浏览器，完整传完即删暂存文件；不写入服务器历史、不上传网盘。自动监控与直播录制仍保存到服务器；多文件自动打 zip。'
        : '保存到服务器下载目录，按模板分目录，写入下载历史并参与网盘同步。';
    });
  }
}

function openDlModal() {
  var m = document.getElementById('dlModal');
  if (!m) return;
  loadDlSettings().then(function (ok) {
    if (ok) {
      if (typeof clearSettingsDirty === 'function') clearSettingsDirty('dlModal');
      m.classList.add('show');
    }
  });
}

function closeDlModal() {
  var m = document.getElementById('dlModal');
  if (m) m.classList.remove('show');
  hideAllHelp();
  if (typeof clearSettingsDirty === 'function') clearSettingsDirty('dlModal');
  if (typeof updateDownloadTargetUI === 'function') updateDownloadTargetUI();
}

function hideAllHelp() {
  ['folderHelp', 'fileHelp'].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
}

function toggleHelp(id) {
  var el = document.getElementById(id);
  if (!el) return;
  var visible = el.style.display === 'block';
  hideAllHelp();
  if (!visible) el.style.display = 'block';
}

async function loadDlSettings() {
  try {
    var d = await api('/api/config');
    var c = d.config || {};
    var setVal = function (id, v) { var el = document.getElementById(id); if (el) el.value = v == null ? '' : v; };
    var setChk = function (id, v) { var el = document.getElementById(id); if (el) el.checked = !!v; };
    setVal('downloadDirInput', c.download_dir || '');
    downloadTargetPref = c.download_target === 'local' ? 'local' : 'server';
    updateDownloadTargetUI();
    setVal('maxConcurrentInput', c.max_concurrent || 2);
    setVal('threadCountInput', c.download_threads || 2);
    setVal('speedLimitInput', c.speed_limit || 0);
    setVal('maxDurationInput', c.max_duration || 0);
    setVal('folderTemplateInput', c.folder_template || '');
    setVal('fileTemplateInput', c.file_template || '');
    setVal('proxyInput', c.proxy || '');
    return true;
  } catch (e) {
    showToast(e.message || '读取设置失败', 'err');
    return false;
  }
}

var dlSaving = false;

async function saveDlSettings() {
  if (dlSaving) return;
  dlSaving = true;
  var btn = document.getElementById('saveDlBtn');
  try {
    var mcEl = document.getElementById('maxConcurrentInput');
    var mc = parseInt(mcEl ? mcEl.value : '', 10);
    if (!(mc >= 1 && mc <= 8)) {
      showToast('并发任务需在 1~8 之间', 'err');
      if (mcEl) { try { mcEl.focus(); } catch (e) {} }
      return;
    }
    var thEl = document.getElementById('threadCountInput');
    var th = parseInt(thEl ? thEl.value : '', 10);
    if (!(th >= 1 && th <= 8)) {
      showToast('下载线程需在 1~8 之间', 'err');
      if (thEl) { try { thEl.focus(); } catch (e) {} }
      return;
    }
    var slEl = document.getElementById('speedLimitInput');
    var sl = parseInt(slEl ? slEl.value : '0', 10);
    if (!(sl >= 0 && sl <= 1024000)) {
      showToast('下载限速需在 0~1024000 KB/s 之间', 'err');
      if (slEl) { try { slEl.focus(); } catch (e) {} }
      return;
    }
    var mdEl = document.getElementById('maxDurationInput');
    var md = parseInt(mdEl ? mdEl.value : '0', 10);
    if (!(md >= 0 && md <= 100000)) {
      showToast('时长上限需为 0~100000 分钟', 'err');
      if (mdEl) { try { mdEl.focus(); } catch (e) {} }
      return;
    }
    var proxyEl = document.getElementById('proxyInput');
    var proxy = (proxyEl ? proxyEl.value : '').trim();
    if (proxy && !/^https?:\/\//i.test(proxy)) {
      showToast('HTTP 代理需以 http:// 或 https:// 开头', 'err');
      if (proxyEl) { try { proxyEl.focus(); } catch (e) {} }
      return;
    }
    var payload = {
      download_dir: ((document.getElementById('downloadDirInput') || {}).value || '').trim(),
      max_concurrent: mc,
      download_threads: th,
      speed_limit: sl,
      max_duration: md,
      folder_template: ((document.getElementById('folderTemplateInput') || {}).value || '').trim(),
      file_template: ((document.getElementById('fileTemplateInput') || {}).value || '').trim(),
      proxy: proxy
    };
    var tsel = document.getElementById('downloadTargetSelect');
    payload.download_target = (tsel && tsel.value === 'local') ? 'local' : 'server';
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    var d = await api('/api/config', { method: 'POST', body: JSON.stringify(payload) });
    if (d && d.ok === false) throw new Error(d.error || '保存失败');
    downloadTargetPref = payload.download_target;
    updateLocalTargetBadge();
    if (typeof clearSettingsDirty === 'function') clearSettingsDirty('dlModal');
    if (typeof renderCurrentItems === 'function') renderCurrentItems();
    if (typeof refreshSelfDownloadedButtons === 'function') refreshSelfDownloadedButtons();
    showToast('设置已保存');
    closeDlModal();
  } catch (e) {
    showToast(e.message || '保存失败', 'err');
  } finally {
    dlSaving = false;
    if (btn) { btn.disabled = false; btn.textContent = '保存设置'; }
    if (typeof isSettingsDirty === 'function' && isSettingsDirty('dlModal')) markSettingsDirty('dlModal');
  }
}
