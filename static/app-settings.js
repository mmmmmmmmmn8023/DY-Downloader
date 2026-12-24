// app-settings.js - 下载设置弹窗（与 BLBLD 对齐：下载行为 + 保存与命名）

function openDlModal() {
  var m = document.getElementById('dlModal');
  if (!m) return;
  loadDlSettings().then(function (ok) {
    if (ok) m.classList.add('show');
  });
}

function closeDlModal() {
  var m = document.getElementById('dlModal');
  if (m) m.classList.remove('show');
  hideAllHelp();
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

async function saveDlSettings() {
  var btn = document.getElementById('saveDlBtn');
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
  var payload = {
    download_dir: (document.getElementById('downloadDirInput') || {}).value || '',
    max_concurrent: mc,
    download_threads: th,
    speed_limit: sl,
    max_duration: md,
    folder_template: (document.getElementById('folderTemplateInput') || {}).value || '',
    file_template: (document.getElementById('fileTemplateInput') || {}).value || '',
    proxy: (document.getElementById('proxyInput') || {}).value || ''
  };
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  try {
    await api('/api/config', { method: 'POST', body: JSON.stringify(payload) });
    showToast('设置已保存');
    closeDlModal();
  } catch (e) {
    showToast(e.message || '保存失败', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '保存设置'; }
  }
}
