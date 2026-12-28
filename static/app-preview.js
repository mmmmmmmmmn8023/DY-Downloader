// ==================== 图片全屏预览（对齐 BLBLD）====================
// DYD 的图片通过 /api/thumbnail 代理加载，预览同样走代理，避免抖音 CDN 防盗链。
let previewImages = [];
let previewIndex = 0;
let previewSwiped = false;
let previewLoadToken = 0;
const previewPreload = new Map();

function normalizeImageUrl(url) {
  const raw = String(url == null ? "" : url).trim();
  if (!raw) return "";
  if (/^\/\//.test(raw)) return "https:" + raw;
  if (/^http:\/\//i.test(raw)) return raw.replace(/^http:\/\//i, "https://");
  if (/^https:\/\//i.test(raw)) return raw;
  return "";
}

function previewProxyUrl(url) {
  const raw = normalizeImageUrl(url);
  return raw ? ('/api/thumbnail?url=' + encodeURIComponent(raw)) : "";
}

function preloadPreviewImage(url) {
  if (!url) return null;
  let im = previewPreload.get(url);
  if (im) return im;
  im = new Image();
  im.decoding = "async";
  im.addEventListener("error", () => {
    if (previewPreload.get(url) === im) previewPreload.delete(url);
  }, { once: true });
  im.src = url;
  if (typeof im.decode === "function") {
    try { im.decode().catch(() => {}); } catch (e) {}
  }
  previewPreload.set(url, im);
  while (previewPreload.size > 4) {
    const oldest = previewPreload.keys().next().value;
    previewPreload.delete(oldest);
  }
  return im;
}

function preloadPreviewAround(index) {
  const n = previewImages.length;
  if (!n) return;
  const at = ((index % n) + n) % n;
  const idxs = [at];
  if (n > 1) idxs.push((at + 1) % n, (at - 1 + n) % n);
  for (const idx of idxs) {
    const url = previewImages[idx] || "";
    if (url) preloadPreviewImage(url);
  }
}

function waitPreviewImage(url) {
  const im = preloadPreviewImage(url);
  if (!im) return Promise.resolve(null);
  return new Promise((resolve) => {
    const finish = () => {
      if (typeof im.decode === "function") {
        try {
          im.decode().then(
            () => resolve(im.naturalWidth > 0 ? im : null),
            () => resolve(im.naturalWidth > 0 ? im : null)
          );
          return;
        } catch (e) {}
      }
      resolve(im);
    };
    if (im.complete) {
      if (im.naturalWidth > 0) finish();
      else { previewPreload.delete(url); resolve(null); }
      return;
    }
    im.addEventListener("load", finish, { once: true });
    im.addEventListener("error", () => {
      previewPreload.delete(url);
      resolve(null);
    }, { once: true });
  });
}

function previewImage(url) {
  const safe = previewProxyUrl(url);
  openImagePreview(safe ? [safe] : [], 0);
}

function openDydGallery(id, startIndex) {
  const imgs = ((window.dydGalleryById || {})[id] || []).map(previewProxyUrl).filter(Boolean);
  if (!imgs.length) return;
  openImagePreview(imgs, startIndex);
}

function openImagePreview(images, startIndex) {
  if (!images || !images.length) return;
  previewImages = images;
  previewIndex = Math.max(0, Math.min(images.length - 1, Number(startIndex) || 0));
  preloadPreviewAround(previewIndex);
  const overlay = document.getElementById("imgPreview");
  if (overlay) overlay.classList.add("show");
  document.body.classList.add("img-preview-open");
  renderImagePreview();
}

function renderImagePreview() {
  const img = document.getElementById("imgPreviewImg");
  if (!img) return;
  const overlay = document.getElementById("imgPreview");
  const url = previewImages[previewIndex] || "";
  img.onload = null;
  img.onerror = null;
  preloadPreviewAround(previewIndex);
  const token = ++previewLoadToken;
  if (img.getAttribute("src") !== url) {
    if (overlay) overlay.classList.add("loading");
    waitPreviewImage(url).then((loaded) => {
      if (token !== previewLoadToken) return;
      if ((previewImages[previewIndex] || "") !== url) return;
      if (overlay) overlay.classList.remove("loading");
      if (!loaded) {
        // 失败时不能把上一张旧图留在屏幕上冒充当前图。
        img.removeAttribute("src");
        return;
      }
      img.src = url;
    });
  } else if (overlay) {
    overlay.classList.remove("loading");
  }
  const count = document.getElementById("imgPreviewCount");
  if (count) count.textContent = previewImages.length > 1
    ? `${previewIndex + 1} / ${previewImages.length}` : "";
  const prev = document.getElementById("imgPreviewPrev");
  const next = document.getElementById("imgPreviewNext");
  const single = previewImages.length <= 1;
  if (prev) prev.style.display = single ? "none" : "";
  if (next) next.style.display = single ? "none" : "";
}

function imagePreviewStep(delta) {
  if (previewImages.length <= 1) return;
  previewIndex = (previewIndex + delta + previewImages.length) % previewImages.length;
  renderImagePreview();
}

function closeImagePreview() {
  const overlay = document.getElementById("imgPreview");
  if (overlay) overlay.classList.remove("show");
  document.body.classList.remove("img-preview-open");
  if (overlay) overlay.classList.remove("loading");
  previewLoadToken++;
  const img = document.getElementById("imgPreviewImg");
  if (img) {
    img.onload = null;
    img.onerror = null;
    img.removeAttribute("src");
  }
  for (const im of previewPreload.values()) {
    try { im.src = ""; } catch (e) {}
  }
  previewPreload.clear();
  previewImages = [];
  previewIndex = 0;
}

function onImagePreviewBackdropClick() {
  if (previewSwiped) { previewSwiped = false; return; }
  closeImagePreview();
}

(function bindImagePreview() {
  const overlay = document.getElementById("imgPreview");
  if (!overlay) return;
  let sx = 0, sy = 0, tracking = false;
  overlay.addEventListener("touchstart", (e) => {
    if (e.touches.length !== 1) return;
    sx = e.touches[0].clientX;
    sy = e.touches[0].clientY;
    tracking = true;
  }, { passive: true });
  overlay.addEventListener("touchend", (e) => {
    if (!tracking) return;
    tracking = false;
    const t = e.changedTouches[0];
    const dx = t.clientX - sx;
    const dy = t.clientY - sy;
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      previewSwiped = true;
      setTimeout(() => { previewSwiped = false; }, 400);
      imagePreviewStep(dx < 0 ? 1 : -1);
    }
  }, { passive: true });
})();

document.addEventListener("keydown", function (e) {
  const overlay = document.getElementById("imgPreview");
  if (!overlay || !overlay.classList.contains("show")) return;
  if (e.key === "Escape" || e.key === "Esc") {
    e.preventDefault();
    e.stopPropagation();
    closeImagePreview();
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    imagePreviewStep(-1);
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    imagePreviewStep(1);
  }
}, true);

// ==================== 视频播放预览 ====================
let videoPreviewUrls = [];
let videoPreviewIndex = 0;
let videoPreviewActive = false;

function setVideoPreviewSource() {
  const player = document.getElementById("videoPreviewPlayer");
  if (!player) return;
  const url = videoPreviewUrls[videoPreviewIndex] || "";
  if (!url) return;
  player.src = url;
  player.load();
  const promise = player.play();
  if (promise && typeof promise.catch === "function") promise.catch(() => {});
}

function openDydVideo(id) {
  const info = ((window.dydVideoById || {})[id]) || null;
  if (!info) return;
  if (!info.urls || !info.urls.length) {
    if (info.cover) previewImage(info.cover);
    else showToast("暂无可用视频地址", "warn");
    return;
  }
  const overlay = document.getElementById("videoPreview");
  const title = document.getElementById("videoPreviewTitle");
  const error = document.getElementById("videoPreviewError");
  if (!overlay) return;
  videoPreviewUrls = info.urls.slice();
  videoPreviewIndex = 0;
  videoPreviewActive = true;
  if (title) title.textContent = info.title || "视频播放";
  if (error) error.textContent = "";
  overlay.classList.add("show");
  document.body.classList.add("video-preview-open");
  setVideoPreviewSource();
}

function closeVideoPreview() {
  const overlay = document.getElementById("videoPreview");
  const player = document.getElementById("videoPreviewPlayer");
  videoPreviewActive = false;
  videoPreviewUrls = [];
  videoPreviewIndex = 0;
  if (player) {
    player.pause();
    player.removeAttribute("src");
    player.load();
  }
  if (overlay) overlay.classList.remove("show");
  document.body.classList.remove("video-preview-open");
}

function onVideoPreviewBackdropClick() {
  closeVideoPreview();
}

function onVideoPreviewError() {
  if (!videoPreviewActive) return;
  if (videoPreviewIndex + 1 < videoPreviewUrls.length) {
    videoPreviewIndex += 1;
    setVideoPreviewSource();
    return;
  }
  const error = document.getElementById("videoPreviewError");
  if (error) error.textContent = "视频加载失败，链接可能已失效，请尝试「直达」或在下载列表重试。";
  const player = document.getElementById("videoPreviewPlayer");
  if (player) player.pause();
}

(function bindVideoPreview() {
  const player = document.getElementById("videoPreviewPlayer");
  if (!player) return;
  player.addEventListener("error", onVideoPreviewError);
})();

document.addEventListener("keydown", function (e) {
  const overlay = document.getElementById("videoPreview");
  if (!overlay || !overlay.classList.contains("show")) return;
  if (e.key === "Escape" || e.key === "Esc") {
    e.preventDefault();
    e.stopPropagation();
    closeVideoPreview();
  }
}, true);
