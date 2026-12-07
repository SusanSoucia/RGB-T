/* 上传素材 + 划定警戒区域 + 发起检测
 *
 * 2026-12 改版：
 *   1. 选定文件后**立刻**在本地提取视频首帧做预览，不用等上传完成；
 *   2. 上传过程中就能画框，画好的区域先暂存，上传成功后自动落库；
 *   3. 支持键盘输入 左/上/宽/高（百分比）来定义框，替代鼠标拖拽。
 *
 * 坐标约定（与 MVP/后端一致）：归一化到 [0,1]，原点左上；界面上按百分比输入。
 */
(async function () {
  await requireAuth();
  mountTopbar('tasks');

  const canvas = $('#stage');
  const ctx = canvas.getContext('2d');

  const st = {
    media: null,        // 已上传的媒体
    img: null,          // 当前预览图（Image）
    regions: [],        // 已落库的区域
    pending: [],        // 上传前画好、等上传后落库的区域
    drag: null,         // 正在画/已画好的矩形（归一化）
    previewTag: '',     // 预览来源说明
  };

  const MIN_SIZE = 0.02;
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

  /* ---------------------------------------------------------- 本地预览 */

  $('#fileRgb').addEventListener('change', (ev) => {
    const f = ev.target.files && ev.target.files[0];
    if (f) loadLocalPreview(f);
  });

  async function loadLocalPreview(file) {
    // 换文件 = 换媒体：之前暂存的区域、已上传的 media 都不能带到新文件上
    resetForNewFile();
    $('#cardRegion').style.display = '';
    const hint = $('#stageHint');
    hint.textContent = '正在从本地文件提取预览帧…';
    try {
      const isImage = file.type.startsWith('image/');
      const img = isImage ? await imageFromFile(file) : await firstFrameFromVideo(file);
      if (!img) {
        hint.textContent = '浏览器无法解码这个视频，上传完成后会用服务端预览帧';
        return;
      }
      setPreview(img, `${file.name}（${isImage ? '本地图片' : '本地预览，取 0.1s 处帧'}）`);
    } catch (err) {
      hint.textContent = `本地预览失败：${err.message}（上传后可用服务端预览）`;
    }
  }

  function resetForNewFile() {
    st.media = null;
    st.regions = [];
    st.pending = [];
    st.drag = null;
    drawing = false;
    $('#cardDetect').style.display = 'none';
    $('#uploadMsg').innerHTML = '';
    renderRegionList();
  }

  function setPreview(img, tag) {
    st.img = img;
    st.previewTag = tag || '';
    buildThumb();
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    $('#cardRegion').style.display = '';
    render();
    $('#stageHint').textContent =
      `${st.previewTag} · ${img.naturalWidth}×${img.naturalHeight} · ` +
      '可直接拖拽画框，也可填下面的百分比后回车';
  }

  function imageFromFile(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片解码失败')); };
      img.src = url;
    });
  }

  /** 从本地视频文件抓一帧（0.1s 处，避开首帧黑屏）；浏览器解不了就返回 null */
  function firstFrameFromVideo(file) {
    return new Promise((resolve) => {
      const url = URL.createObjectURL(file);
      const v = document.createElement('video');
      let done = false;
      const finish = (img) => {
        if (done) return;
        done = true;
        URL.revokeObjectURL(url);
        try { v.removeAttribute('src'); v.load(); } catch { /* 忽略 */ }
        resolve(img);
      };

      v.muted = true;
      v.playsInline = true;
      v.preload = 'auto';
      v.onloadeddata = () => {
        v.currentTime = Math.min(0.1, (v.duration || 1) * 0.1);
      };
      v.onseeked = () => {
        if (!v.videoWidth || !v.videoHeight) return finish(null);
        const c = document.createElement('canvas');
        c.width = v.videoWidth;
        c.height = v.videoHeight;
        c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
        const img = new Image();
        img.onload = () => finish(img);
        img.onerror = () => finish(null);
        img.src = c.toDataURL('image/jpeg', 0.92);
      };
      v.onerror = () => finish(null);
      setTimeout(() => finish(null), 8000);   // 大文件解码慢，兜底超时
      v.src = url;
      v.load();
    });
  }

  /* ---------------------------------------------------------- 上传 */

  $('#btnUpload').onclick = async () => {
    const f = $('#fileRgb').files[0];
    const msg = $('#uploadMsg');
    msg.innerHTML = '';
    if (!f) { msg.innerHTML = '<div class="form-err">请先选择可见光文件</div>'; return; }

    const fd = new FormData();
    fd.append('file', f);
    const ir = $('#fileIr').files[0];
    if (ir) fd.append('ir_file', ir);

    const btn = $('#btnUpload');
    btn.disabled = true;
    btn.textContent = '上传中…（可以先画框）';
    try {
      const media = await api('/media', { method: 'POST', body: fd });
      st.media = media;
      msg.innerHTML = `<div class="form-ok">上传成功：${esc(media.original_name)}
        （${media.media_type}${media.width ? '，' + media.width + '×' + media.height : ''}
        ${media.has_ir ? '，含红外' : ''}）</div>`;

      $('#cardRegion').style.display = '';
      $('#cardDetect').style.display = '';

      if (!st.img) {
        await loadPoster();          // 本地解码失败时的兜底
      } else {
        st.previewTag = `${media.original_name}（服务端已入库）`;
        $('#stageHint').textContent =
          `${st.previewTag} · ${st.img.naturalWidth}×${st.img.naturalHeight}`;
      }
      await refreshRegions();
      await flushPending();          // 上传前画的区域，现在落库
    } catch (err) {
      msg.innerHTML = `<div class="form-err">上传失败：${esc(err.message)}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = '上传';
    }
  };

  /** 兜底：服务端首帧（本地解码失败时用） */
  async function loadPoster() {
    try {
      const url = await blobUrl(`/media/${st.media.id}/poster`);
      await new Promise((resolve) => {
        const img = new Image();
        img.onload = () => {
          setPreview(img, `${st.media.original_name}（服务端预览）`);
          resolve();
        };
        img.onerror = () => { $('#stageHint').textContent = '预览图加载失败'; resolve(); };
        img.src = url;
      });
    } catch (err) {
      $('#stageHint').textContent = '预览图加载失败：' + err.message;
    }
  }

  /** 缩略图：用于快速采样某个矩形区域的背景亮度（不直接读大图，性能好） */
  function buildThumb() {
    if (!st.img) return;
    const w = 160;
    const h = Math.max(1, Math.round((w * st.img.naturalHeight) / st.img.naturalWidth));
    const c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    c.getContext('2d').drawImage(st.img, 0, 0, w, h);
    st.thumb = c;
  }

  /** 矩形区域（归一化）的平均亮度，0–255 */
  function rectLum(x1, y1, x2, y2) {
    const t = st.thumb;
    if (!t) return 128;
    const g = t.getContext('2d');
    const L = Math.min(x1, x2), R = Math.max(x1, x2);
    const T = Math.min(y1, y2), B = Math.max(y1, y2);
    const sx = Math.max(0, Math.floor(L * t.width));
    const sy = Math.max(0, Math.floor(T * t.height));
    const sw = Math.min(t.width - sx, Math.max(1, Math.ceil((R - L) * t.width)));
    const sh = Math.min(t.height - sy, Math.max(1, Math.ceil((B - T) * t.height)));
    if (sw <= 0 || sh <= 0) return 128;
    const d = g.getImageData(sx, sy, sw, sh).data;
    let sum = 0;
    let n = 0;
    for (let i = 0; i < d.length; i += 4) {
      sum += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
      n += 1;
    }
    return n ? sum / n : 128;
  }

  /**
   * 按背景亮度选色。
   * 关键不是"挑一个好看的颜色"，而是**亮背景用深色线、暗背景用浅色线**，
   * 再给线加一圈相反亮度的描边（halo），这样在云层、天空、暗路面都不会糊掉。
   */
  function palette(kind, lum) {
    const bright = lum >= 140;
    if (kind === 'drag') {
      return bright
        ? { line: '#b91c1c', halo: 'rgba(255,255,255,.92)', text: '#7f1d1d', fill: 'rgba(0,0,0,.07)' }
        : { line: '#fca5a5', halo: 'rgba(0,0,0,.85)', text: '#fee2e2', fill: 'rgba(255,255,255,.08)' };
    }
    if (kind === 'pending') {
      return bright
        ? { line: '#0e7490', halo: 'rgba(255,255,255,.92)', text: '#155e75', fill: 'rgba(0,0,0,.05)' }
        : { line: '#67e8f9', halo: 'rgba(0,0,0,.85)', text: '#cffafe', fill: 'rgba(255,255,255,.06)' };
    }
    return bright
      ? { line: '#b45309', halo: 'rgba(255,255,255,.92)', text: '#7c2d12', fill: 'rgba(0,0,0,.05)' }
      : { line: '#fbbf24', halo: 'rgba(0,0,0,.85)', text: '#fef3c7', fill: 'rgba(255,255,255,.06)' };
  }

  function strokePoly(pts, W, H, lw, pal, dashed) {
    ctx.beginPath();
    ctx.moveTo(pts[0][0] * W, pts[0][1] * H);
    for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0] * W, pts[i][1] * H);
    ctx.closePath();
    ctx.fillStyle = pal.fill;
    ctx.fill();
    if (dashed) ctx.setLineDash([8, 6]);
    ctx.lineWidth = lw * 3;            // 先画浅/深色光晕
    ctx.strokeStyle = pal.halo;
    ctx.stroke();
    ctx.lineWidth = lw;                // 再画主色线
    ctx.strokeStyle = pal.line;
    ctx.stroke();
    ctx.setLineDash([]);
  }

  function labelWithHalo(text, x, y, W, pal) {
    ctx.font = `${Math.max(13, Math.round(W / 60))}px ui-monospace, monospace`;
    ctx.lineWidth = Math.max(3, Math.round(W / 200));
    ctx.strokeStyle = pal.halo;
    ctx.strokeText(text, x, y);
    ctx.fillStyle = pal.text;
    ctx.fillText(text, x, y);
  }

  /* ---------------------------------------------------------- 绘制 */

  function render() {
    if (!st.img) return;
    const W = canvas.width, H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    ctx.drawImage(st.img, 0, 0, W, H);

    const lw = Math.max(3, Math.round(W / 300));

    for (const r of st.regions) drawRegion(r, W, H, lw, 'saved');
    for (const r of st.pending) drawRegion(r, W, H, lw, 'pending');

    if (st.drag) {
      const r = dragRect();
      const pal = palette('drag', rectLum(r.x1, r.y1, r.x2, r.y2));
      strokePoly(
        [[r.x1, r.y1], [r.x2, r.y1], [r.x2, r.y2], [r.x1, r.y2]],
        W, H, lw, pal, true
      );
      labelWithHalo(
        `x ${(r.x1 * 100).toFixed(1)}%  y ${(r.y1 * 100).toFixed(1)}%  ` +
        `w ${((r.x2 - r.x1) * 100).toFixed(1)}%  h ${((r.y2 - r.y1) * 100).toFixed(1)}%`,
        r.x1 * W + lw * 2,
        Math.max(20, r.y1 * H - lw * 2),
        W, pal
      );
    }
  }

  function drawRegion(r, W, H, lw, kind) {
    const pts = r.points;
    if (!pts || pts.length < 3) return;
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    const pal = palette(
      kind,
      rectLum(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys))
    );
    strokePoly(pts, W, H, lw, pal, kind === 'pending');
    labelWithHalo(
      r.name || '区域',
      pts[0][0] * W + lw * 2,
      pts[0][1] * H + Math.max(20, W / 40),
      W, pal
    );
  }

  /* ---------------------------------------------------------- 数值输入 */

  function numVal(sel) {
    const v = parseFloat($(sel).value);
    return Number.isFinite(v) ? v : NaN;
  }

  /** 百分比 → 归一化矩形；越界自动钳制 */
  function readRectPct() {
    let x = numVal('#rx'), y = numVal('#ry'), w = numVal('#rw'), h = numVal('#rh');
    if ([x, y, w, h].some(Number.isNaN)) return null;
    if (w <= 0 || h <= 0) return null;
    x = clamp(x, 0, 100); y = clamp(y, 0, 100);
    w = clamp(w, 0.5, 100 - x); h = clamp(h, 0.5, 100 - y);
    return { x, y, w, h };
  }

  function applyNumbers() {
    const r = readRectPct();
    if (!r) { toast('请填写有效的 左/上/宽/高（百分比）', true); return false; }
    st.drag = { x1: r.x / 100, y1: r.y / 100, x2: (r.x + r.w) / 100, y2: (r.y + r.h) / 100 };
    updateButtons();
    render();
    return true;
  }

  /** 鼠标画完 → 把矩形回填到输入框 */
  function syncNums() {
    const r = dragRect();
    if (!r) return;
    const p = (v) => (Math.round(v * 1000) / 10).toFixed(1);
    $('#rx').value = p(r.x1);
    $('#ry').value = p(r.y1);
    $('#rw').value = p(r.x2 - r.x1);
    $('#rh').value = p(r.y2 - r.y1);
  }

  $('#btnApplyNums').onclick = () => applyNumbers();
  ['#rx', '#ry', '#rw', '#rh'].forEach((sel) => {
    $(sel).addEventListener('keydown', (ev) => {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();
      if (ev.ctrlKey || ev.metaKey) saveCurrentRegion();
      else applyNumbers();
    });
  });

  /* ---------------------------------------------------------- 画框交互 */

  let drawing = false;

  function norm(ev) {
    const r = canvas.getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)),
      y: Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height)),
    };
  }

  function dragRect() {
    if (!st.drag) return null;
    return {
      x1: Math.min(st.drag.x1, st.drag.x2), y1: Math.min(st.drag.y1, st.drag.y2),
      x2: Math.max(st.drag.x1, st.drag.x2), y2: Math.max(st.drag.y1, st.drag.y2),
    };
  }

  const valid = (r) => !!r && (r.x2 - r.x1) >= MIN_SIZE && (r.y2 - r.y1) >= MIN_SIZE;

  function updateButtons() {
    $('#btnSaveRegion').disabled = !valid(dragRect());
    $('#btnClearDrag').disabled = !st.drag;
  }

  canvas.addEventListener('mousedown', (ev) => {
    if (!st.img || ev.button !== 0) return;
    ev.preventDefault();
    const p = norm(ev);
    st.drag = { x1: p.x, y1: p.y, x2: p.x, y2: p.y };
    drawing = true;
    updateButtons();
    render();
  });

  canvas.addEventListener('mousemove', (ev) => {
    if (!drawing || !st.drag) return;
    const p = norm(ev);
    st.drag.x2 = p.x;
    st.drag.y2 = p.y;
    updateButtons();
    render();
  });

  function endDrag() {
    if (!drawing) return;
    drawing = false;
    if (!valid(dragRect())) {
      st.drag = null;
      updateButtons();
    } else {
      syncNums();
    }
    render();
  }
  canvas.addEventListener('mouseup', endDrag);
  window.addEventListener('mouseup', endDrag);

  $('#btnClearDrag').onclick = () => {
    st.drag = null;
    drawing = false;
    updateButtons();
    render();
  };

  /* ---------------------------------------------------------- 保存区域 */

  async function saveCurrentRegion() {
    const r = dragRect();
    if (!valid(r)) { toast('请先在画面拖出框，或填写百分比后按回车', true); return; }

    const pts = [[r.x1, r.y1], [r.x2, r.y1], [r.x2, r.y2], [r.x1, r.y2]]
      .map((p) => [+p[0].toFixed(5), +p[1].toFixed(5)]);
    const region = {
      name: `区域${st.regions.length + st.pending.length + 1}`,
      shape_type: 'rect',
      points: pts,
    };

    // 还没上传：先暂存，上传成功后自动落库
    if (!st.media) {
      st.pending.push(region);
      st.drag = null;
      updateButtons();
      render();
      renderRegionList();
      toast('已暂存（区域会在上传完成后自动保存）');
      return;
    }

    try {
      const saved = await api('/regions', {
        method: 'POST',
        body: { media_id: st.media.id, ...region },
      });
      toast(`区域 #${saved.id} 已保存`);
      st.drag = null;
      updateButtons();
      await refreshRegions();
    } catch (err) {
      toast('保存区域失败：' + err.message, true);
    }
  }

  $('#btnSaveRegion').onclick = saveCurrentRegion;

  async function flushPending() {
    if (!st.media || !st.pending.length) return;
    const list = st.pending.splice(0);
    for (const r of list) {
      try {
        await api('/regions', { method: 'POST', body: { media_id: st.media.id, ...r } });
      } catch (err) {
        st.pending.push(r);
        toast(`区域「${r.name}」自动保存失败：${err.message}`, true);
      }
    }
    await refreshRegions();
  }

  async function refreshRegions() {
    st.regions = st.media ? await api('/regions?media_id=' + st.media.id) : [];
    renderRegionList();
    render();
  }

  function renderRegionList() {
    const box = $('#regionList');
    const parts = [];
    for (const x of st.regions) parts.push(`#${x.id} ${esc(x.name)}（${x.shape_type}，${x.points.length} 点）`);
    for (const x of st.pending) parts.push(`<span style="color:#0e7490">${esc(x.name)}（待上传后保存）</span>`);
    box.innerHTML = parts.length
      ? parts.join('<br>')
      : '尚未创建区域（没有区域就不会产生侵入告警）';
  }

  /* ---------------------------------------------------------- 发起检测 */

  $('#btnDetect').onclick = async () => {
    if (!st.media) return;
    const btn = $('#btnDetect');
    const msg = $('#detectMsg');
    msg.innerHTML = '';
    btn.disabled = true;
    btn.textContent = '检测中…';
    try {
      const task = await api('/detect-tasks', {
        method: 'POST',
        body: { media_id: st.media.id, requested_mode: $('#mode').value },
      });
      location.href = `task.html?id=${task.id}`;
    } catch (err) {
      msg.innerHTML = `<div class="form-err">检测失败：${esc(err.message)}</div>`;
      btn.disabled = false;
      btn.textContent = '开始检测';
    }
  };
})();
