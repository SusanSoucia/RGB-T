/* 首页（单页整合）：上传素材 + 报警情况 + 检测任务。
 *
 * 顶部固定导航，点击平滑滚动到对应 section，滚动时高亮当前 section。
 * 数据策略：登录后并行拉「任务第 1 页 + 报警第 1 页」，任务列表滚到底自动加载下一页。
 */

/* ===================== 鉴权 + 导航 ===================== */
(async function () {
  await requireAuth();

  // 用户信息
  const u = AUTH.user;
  if (u) {
    $('#who').textContent = `${u.display_name || u.username}（${u.role === 'admin' ? '管理员' : '用户'}）`;
  }

  // 退出
  $('#btnLogout').onclick = async () => {
    try { await api('/auth/logout', { method: 'POST' }); } catch { /* 忽略 */ }
    logoutLocal();
    location.replace('login.html');
  };

  // 导航点击：平滑滚动
  $$('.home-nav-links a').forEach((a) => {
    a.onclick = (e) => {
      e.preventDefault();
      const sec = document.getElementById(a.dataset.target);
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    };
  });

  // 滚动高亮：观察每个 section，落在视口中间窄带的即为当前 section
  const links = $$('.home-nav-links a');
  const byId = {};
  links.forEach((a) => { byId[a.dataset.target] = a; });
  const secs = ['secUpload', 'secAlerts', 'secTasks']
    .map((id) => document.getElementById(id))
    .filter(Boolean);
  const spy = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (en.isIntersecting) {
        links.forEach((l) => l.classList.remove('active'));
        const a = byId[en.target.id];
        if (a) a.classList.add('active');
      }
    });
  }, { rootMargin: '-40% 0px -55% 0px', threshold: 0 });
  secs.forEach((s) => spy.observe(s));

  // 三个业务模块（各自独立作用域，避免变量冲突）
  initUpload();
  initAlerts();
  initTasks();
})();

/* ===================== 上传素材 ===================== */
function initUpload() {
  (async function () {
    const canvas = $('#stage');
    const ctx = canvas.getContext('2d');

    const st = {
      media: null, img: null, regions: [], pending: [], drag: null, previewTag: '', thumb: null,
    };
    let drawing = false;

    const MIN_SIZE = 0.02;
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

    $('#fileRgb').addEventListener('change', (ev) => {
      const f = ev.target.files && ev.target.files[0];
      if (f) loadLocalPreview(f);
    });

    async function loadLocalPreview(file) {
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
      st.media = null; st.regions = []; st.pending = []; st.drag = null;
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
        `${st.previewTag} · ${img.naturalWidth}×${img.naturalHeight} · 可直接拖拽画框，也可填百分比后回车`;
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
        v.muted = true; v.playsInline = true; v.preload = 'auto';
        v.onloadeddata = () => { v.currentTime = Math.min(0.1, (v.duration || 1) * 0.1); };
        v.onseeked = () => {
          if (!v.videoWidth || !v.videoHeight) return finish(null);
          const c = document.createElement('canvas');
          c.width = v.videoWidth; c.height = v.videoHeight;
          c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
          const img = new Image();
          img.onload = () => finish(img);
          img.onerror = () => finish(null);
          img.src = c.toDataURL('image/jpeg', 0.92);
        };
        v.onerror = () => finish(null);
        setTimeout(() => finish(null), 8000);
        v.src = url;
        v.load();
      });
    }

    const uploadBtn = $('#btnUpload');
    let uploadRequest = null;
    const mediaType = (file) => file && file.type.startsWith('image/') ? 'image' : 'video';
    const uploadBytes = (n) => {
      if (n < 1024) return `${n} B`;
      if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
      if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
      return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
    };

    function updatePairStatus() {
      const rgb = $('#fileRgb').files[0];
      const ir = $('#fileIr').files[0];
      const box = $('#pairStatus');
      const mode = $('#mode').value;
      if (!rgb && ir) box.textContent = '请先选择可见光文件；红外文件不能单独上传。';
      else if (rgb && ir && mediaType(rgb) !== mediaType(ir)) box.textContent = '两路素材类型不一致，请选择同为图片或同为视频的文件。';
      else if (rgb && ir) box.textContent = `已配对：${rgb.name} + ${ir.name}。可使用自动、可见光、红外或双模态模式。`;
      else if (rgb) box.textContent = mode === 'ir' || mode === 'fusion'
        ? '当前没有红外文件；红外和双模态模式不可用。'
        : '已选择可见光素材。红外为可选项。';
      else box.textContent = '红外文件可选；选择后将与可见光文件一起上传。';
      $('#modeHint').textContent = mode === 'ir' || mode === 'fusion'
        ? '此模式要求红外文件与可见光文件成对上传。'
        : mode === 'rgb' ? '仅使用可见光通道，不需要红外文件。'
          : '自动模式根据素材情况选择检测通道；有红外素材时也可能采用双模态。';
    }
    $('#fileRgb').addEventListener('change', updatePairStatus);
    $('#fileIr').addEventListener('change', updatePairStatus);
    $('#mode').addEventListener('change', updatePairStatus);

    function uploadMedia() {
      const f = $('#fileRgb').files[0];
      const ir = $('#fileIr').files[0];
      const msg = $('#uploadMsg');
      if (!f) { msg.innerHTML = '<div class="form-err">请先选择可见光文件</div>'; return; }
      if (ir && mediaType(f) !== mediaType(ir)) {
        msg.innerHTML = '<div class="form-err">可见光与红外素材类型不一致，请选择两张图片或两个视频。</div>'; return;
      }
      const fd = new FormData();
      fd.append('file', f);
      if (ir) fd.append('ir_file', ir);
      const xhr = new XMLHttpRequest();
      uploadRequest = xhr;
      uploadBtn.disabled = true;
      uploadBtn.textContent = '上传中…';
      msg.innerHTML = `<div class="upload-progress"><div class="upload-progress-head"><span>准备上传…</span><span data-pct>0%</span></div><div class="upload-progress-track"><div data-fill></div></div><button type="button" class="btn sm" data-cancel-upload>取消上传</button></div>`;
      const pct = $('[data-pct]', msg), fill = $('[data-fill]', msg);
      $('[data-cancel-upload]', msg).onclick = () => xhr.abort();
      xhr.open('POST', API_BASE + '/api/media');
      if (AUTH.token) xhr.setRequestHeader('Authorization', `Bearer ${AUTH.token}`);
      xhr.upload.onprogress = (e) => {
        const n = e.lengthComputable ? Math.min(100, Math.round(e.loaded / e.total * 100)) : null;
        pct.textContent = n == null ? `${uploadBytes(e.loaded)} 已发送` : `${n}% · ${uploadBytes(e.loaded)} / ${uploadBytes(e.total)}`;
        if (n != null) fill.style.width = `${n}%`;
      };
      xhr.onload = async () => {
        uploadRequest = null;
        if (xhr.status === 401) {
          logoutLocal();
          location.replace('login.html');
          return;
        }
        let data;
        try { data = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch { data = null; }
        if (xhr.status < 200 || xhr.status >= 300) {
          const error = new Error(data?.message || data?.detail || `HTTP ${xhr.status}`);
          error.code = data?.code;
          failUpload(error);
          return;
        }
        const media = data;
        st.media = media;
        msg.innerHTML = `<div class="form-ok">上传成功：${esc(media.original_name)}（${media.media_type}${media.width ? '，' + media.width + '×' + media.height : ''}${media.has_ir ? '，含红外' : ''}）</div>`;
        $('#cardRegion').style.display = '';
        $('#cardDetect').style.display = '';
        if (!st.img) await loadPoster();
        else {
          st.previewTag = `${media.original_name}（服务端已入库）`;
          $('#stageHint').textContent = `${st.previewTag} · ${st.img.naturalWidth}×${st.img.naturalHeight}`;
        }
        await refreshRegions();
        await flushPending();
      };
      xhr.onerror = () => { uploadRequest = null; failUpload(new Error('网络连接中断')); };
      xhr.onabort = () => {
        uploadRequest = null;
        uploadBtn.disabled = false;
        uploadBtn.textContent = '上传';
        msg.innerHTML = '<div class="form-err">已取消上传。可以重新上传所选文件。</div>';
      };
      xhr.send(fd);
    }

    function failUpload(err) {
      uploadBtn.disabled = false;
      uploadBtn.textContent = '重试上传';
      const modeAdvice = err.code === 'MEDIA_TOO_LARGE' ? '请压缩文件后重试。'
        : err.code === 'MEDIA_UNSUPPORTED_FORMAT' ? '请改用支持的图片或视频格式。' : '';
      $('#uploadMsg').innerHTML = `<div class="form-err">上传失败：${esc(err.message)} ${modeAdvice}</div><button type="button" class="btn sm" data-retry-upload>重试上传</button>`;
      $('[data-retry-upload]', $('#uploadMsg')).onclick = uploadMedia;
    }

    uploadBtn.onclick = uploadMedia;

    async function loadPoster() {
      try {
        const url = await blobUrl(`/media/${st.media.id}/poster`);
        await new Promise((resolve) => {
          const img = new Image();
          img.onload = () => { setPreview(img, `${st.media.original_name}（服务端预览）`); resolve(); };
          img.onerror = () => { $('#stageHint').textContent = '预览图加载失败'; resolve(); };
          img.src = url;
        });
      } catch (err) {
        $('#stageHint').textContent = '预览图加载失败：' + err.message;
      }
    }

    function buildThumb() {
      if (!st.img) return;
      const w = 160;
      const h = Math.max(1, Math.round((w * st.img.naturalHeight) / st.img.naturalWidth));
      const c = document.createElement('canvas');
      c.width = w; c.height = h;
      c.getContext('2d').drawImage(st.img, 0, 0, w, h);
      st.thumb = c;
    }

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
      let sum = 0, n = 0;
      for (let i = 0; i < d.length; i += 4) {
        sum += 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
        n += 1;
      }
      return n ? sum / n : 128;
    }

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
      ctx.lineWidth = lw * 3;
      ctx.strokeStyle = pal.halo;
      ctx.stroke();
      ctx.lineWidth = lw;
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
        strokePoly([[r.x1, r.y1], [r.x2, r.y1], [r.x2, r.y2], [r.x1, r.y2]], W, H, lw, pal, true);
        labelWithHalo(
          `x ${(r.x1 * 100).toFixed(1)}%  y ${(r.y1 * 100).toFixed(1)}%  ` +
          `w ${((r.x2 - r.x1) * 100).toFixed(1)}%  h ${((r.y2 - r.y1) * 100).toFixed(1)}%`,
          r.x1 * W + lw * 2, Math.max(20, r.y1 * H - lw * 2), W, pal
        );
      }
    }

    function drawRegion(r, W, H, lw, kind) {
      const pts = r.points;
      if (!pts || pts.length < 3) return;
      const xs = pts.map((p) => p[0]);
      const ys = pts.map((p) => p[1]);
      const pal = palette(kind, rectLum(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)));
      strokePoly(pts, W, H, lw, pal, kind === 'pending');
      labelWithHalo(r.name || '区域', pts[0][0] * W + lw * 2, pts[0][1] * H + Math.max(20, W / 40), W, pal);
    }

    function numVal(sel) {
      const v = parseFloat($(sel).value);
      return Number.isFinite(v) ? v : NaN;
    }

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
      if (!valid(dragRect())) { st.drag = null; updateButtons(); }
      else { syncNums(); }
      render();
    }
    canvas.addEventListener('mouseup', endDrag);
    window.addEventListener('mouseup', endDrag);

    $('#btnClearDrag').onclick = () => {
      st.drag = null; drawing = false; updateButtons(); render();
    };

    async function saveCurrentRegion() {
      const r = dragRect();
      if (!valid(r)) { toast('请先在画面拖出框，或填写百分比后按回车', true); return; }
      const pts = [[r.x1, r.y1], [r.x2, r.y1], [r.x2, r.y2], [r.x1, r.y2]]
        .map((p) => [+p[0].toFixed(5), +p[1].toFixed(5)]);
      const region = { name: `区域${st.regions.length + st.pending.length + 1}`, shape_type: 'rect', points: pts };
      if (!st.media) {
        st.pending.push(region);
        st.drag = null; updateButtons(); render(); renderRegionList();
        toast('已暂存（区域会在上传完成后自动保存）');
        return;
      }
      try {
        const saved = await api('/regions', { method: 'POST', body: { media_id: st.media.id, ...region } });
        toast(`区域 #${saved.id} 已保存`);
        st.drag = null; updateButtons();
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
      box.innerHTML = parts.length ? parts.join('<br>') : '尚未创建区域（没有区域就不会产生侵入告警）';
    }

    $('#btnDetect').onclick = async () => {
      if (!st.media) return;
      const mode = $('#mode').value;
      if ((mode === 'ir' || mode === 'fusion') && !st.media.has_ir) {
        $('#detectMsg').innerHTML = '<div class="form-err">所选模式需要红外通道。请先选择红外文件并重新上传，或改用自动/可见光模式。</div>';
        return;
      }
      const btn = $('#btnDetect');
      const msg = $('#detectMsg');
      msg.innerHTML = '';
      btn.disabled = true;
      btn.textContent = '检测中…';
      try {
        const task = await api('/detect-tasks', { method: 'POST', body: { media_id: st.media.id, requested_mode: mode } });
        location.href = `task.html?id=${task.id}`;
      } catch (err) {
        msg.innerHTML = `<div class="form-err">检测失败：${esc(err.message)}</div>`;
        btn.disabled = false;
        btn.textContent = '开始检测';
      }
    };
  })();
}

/* ===================== 报警情况 ===================== */
function initAlerts() {
  (async function () {
    const box = $('#alertsBox');
    const filter = $('#alertFilter');

    async function load() {
      box.innerHTML = '<div class="card"><div class="empty">加载中…</div></div>';
      const status = filter.value;
      try {
        const page = await api(`/alerts?page=1&page_size=60${status ? '&status=' + status : ''}`);
        if (!page.items.length) {
          box.innerHTML = '<div class="card"><div class="empty">暂无报警记录。</div></div>';
          return;
        }
        box.innerHTML = `<div class="gallery">${page.items.map(cardHtml).join('')}</div>`;

        $$('.thumb-card', box).forEach((card) => {
          card.onclick = (e) => {
            if (e.target.closest('[data-confirm]')) return;
            location.href = `task.html?id=${card.dataset.task}`;
          };
        });

        $$('[data-confirm]', box).forEach((btn) => {
          btn.onclick = async (e) => {
            e.stopPropagation();
            btn.disabled = true;
            try {
              await api(`/alerts/${btn.dataset.confirm}/confirm`, { method: 'POST' });
              toast('已确认');
              await load();
            } catch (err) {
              toast(err.message, true);
              btn.disabled = false;
            }
          };
        });

        $$('.thumb', box).forEach(async (el) => {
          const src = el.dataset.src;
          if (!src) { el.innerHTML = '<span class="ph">无截图</span>'; return; }
          try {
            const url = await blobUrl(src);
            el.innerHTML = `<img alt="报警帧" src="${url}" />`;
          } catch {
            el.innerHTML = '<span class="ph">截图加载失败</span>';
          }
        });
      } catch (err) {
        box.innerHTML = `<div class="card"><div class="empty">加载失败：${esc(err.message)}</div></div>`;
      }
    }

    function cardHtml(a) {
      return `
        <div class="thumb-card" data-task="${a.task_id}" data-frame="${a.frame_index}">
          <div class="thumb" data-src="${a.snapshot_url || ''}">
            <span class="ph">加载缩略图…</span>
          </div>
          <div class="info">
            <div class="t1">
              <span>${esc(a.media_name || '媒体 ' + a.media_id)}</span>
              <span>帧 ${a.frame_index}</span>
            </div>
            <div class="t2">${fmtTime(a.first_seen_at)}</div>
            <div class="t1" style="margin-top:4px">
              <span>分数 ${a.score_max.toFixed(3)}</span>
              <span>×${a.occurrence_count}</span>
            </div>
            <div class="row2">
              ${a.status === 'confirmed'
                ? '<span class="tag ok">已确认</span>'
                : '<span class="tag warn">未确认</span>'}
              ${a.status === 'confirmed'
                ? ''
                : `<button class="btn sm" data-confirm="${a.id}">确认</button>`}
            </div>
          </div>
        </div>`;
    }

    $('#refreshAlerts').onclick = load;
    filter.onchange = load;
    await load();
  })();
}

/* ===================== 检测任务（无限滚动） ===================== */
function initTasks() {
  (async function () {
    const box = $('#tasksBox');
    const state = { page: 1, pageSize: 20, total: 0, items: [], selected: new Set(), loading: false };
    let observer = null;

    function fmtBytes(n) {
      if (n == null || Number.isNaN(Number(n))) return '—';
      const v = Number(n);
      if (v < 1024) return v + ' B';
      if (v < 1024 ** 2) return (v / 1024).toFixed(1) + ' KB';
      if (v < 1024 ** 3) return (v / 1024 ** 2).toFixed(1) + ' MB';
      return (v / 1024 ** 3).toFixed(2) + ' GB';
    }

    function readFilters() {
      return {
        status: $('#fStatus').value,
        mode: $('#fMode').value,
        q: $('#fQ').value.trim(),
        from: $('#fFrom').value,
        to: $('#fTo').value,
      };
    }

    function buildUrl(page) {
      const f = readFilters();
      const p = new URLSearchParams({ page, page_size: state.pageSize });
      if (f.status) p.set('status', f.status);
      if (f.mode) p.set('requested_mode', f.mode);
      if (f.q) p.set('q', f.q);
      if (f.from) p.set('created_from', `${f.from}T00:00:00`);
      if (f.to) p.set('created_to', `${f.to}T23:59:59`);
      return `/detect-tasks?${p.toString()}`;
    }

    function syncBulk() {
      const btn = $('#bulkDelete');
      if (!btn) return;
      const n = state.selected.size;
      btn.disabled = n === 0;
      btn.textContent = n ? `删除选中（${n}）` : '删除选中';
    }

    function showConfirm({ title, lines, okText = '确定删除' }) {
      return new Promise((resolve) => {
        const mask = document.createElement('div');
        mask.className = 'modal-mask';
        mask.innerHTML = `
          <div class="modal" role="dialog" aria-modal="true">
            <h3>${esc(title)}</h3>
            <div class="modal-body">${lines.map((l) => `<p>${esc(l)}</p>`).join('')}</div>
            <div class="modal-btns">
              <button class="btn sm" data-act="cancel">取消</button>
              <button class="btn sm danger" data-act="ok">${esc(okText)}</button>
            </div>
          </div>`;
        document.body.appendChild(mask);
        let closed = false;
        function finish(v) {
          if (closed) return;
          closed = true;
          document.removeEventListener('keydown', onKey);
          mask.remove();
          resolve(v);
        }
        function onKey(e) { if (e.key === 'Escape') finish(false); }
        document.addEventListener('keydown', onKey);
        mask.addEventListener('click', (e) => { if (e.target === mask) finish(false); });
        mask.querySelector('[data-act="cancel"]').onclick = () => finish(false);
        mask.querySelector('[data-act="ok"]').onclick = () => finish(true);
      });
    }

    async function load() {
      state.page = 1;
      state.items = [];
      state.selected.clear();
      box.innerHTML = '<div class="empty">加载中…</div>';
      try {
        const page = await api(buildUrl(1));
        state.items = page.items || [];
        state.total = page.total || 0;
        render();
      } catch (err) {
        box.innerHTML = `<div class="empty">加载失败：${esc(err.message)}</div>`;
      }
    }

    async function loadMore() {
      if (state.loading || state.items.length >= state.total) return;
      state.loading = true;
      try {
        const page = await api(buildUrl(state.page + 1));
        state.page += 1;
        state.items = state.items.concat(page.items || []);
        state.total = page.total || state.total;
        render();
      } catch (err) {
        toast('加载更多失败：' + err.message, true);
      } finally {
        state.loading = false;
      }
    }

    function rowHtml(t) {
      const m = t.media || {};
      const res = m.width && m.height ? `${m.width}×${m.height}` : '—';
      const fps = m.fps != null ? `${Number(m.fps).toFixed(1)} fps` : '—';
      const frames = m.total_frames != null ? m.total_frames : '—';
      const dur = m.duration_ms != null ? fmtDuration(m.duration_ms) : '—';
      const mode = `${t.requested_mode}${t.actual_mode && t.actual_mode !== t.requested_mode ? ' → ' + t.actual_mode : ''}`;
      const running = t.status === 'running' || t.status === 'pending';
      const stateHint = t.status === 'pending' ? '任务正在等待执行' : t.status === 'running'
        ? `正在处理 ${t.frames_processed ?? 0}${frames !== '—' ? ' / ' + frames : ''} 帧`
        : (t.status === 'failed' || t.status === 'timeout') ? (t.error_message || '可重试任务') : '';
      return `<tr data-id="${t.id}">
        <td><input type="checkbox" class="rowchk" data-id="${t.id}" ${state.selected.has(t.id) ? 'checked' : ''} /></td>
        <td class="mono">${t.id}</td>
        <td class="name" title="${esc(m.original_name || '')}">${esc(m.original_name || '(未知媒体)')}</td>
        <td class="mono">${fmtBytes(m.size_bytes)}</td>
        <td class="mono">${res}</td>
        <td class="mono">${fps}</td>
        <td class="mono">${frames}</td>
        <td class="mono">${dur}</td>
        <td class="mono">${mode}</td>
        <td title="${esc(stateHint)}">${statusTag(t.status)}${stateHint ? `<div class="muted-small">${esc(stateHint)}</div>` : ''}</td>
        <td class="mono">${t.frames_processed}</td>
        <td class="mono">${t.elapsed_ms != null ? t.elapsed_ms + ' ms' : '—'}</td>
        <td class="mono">${fmtTime(t.created_at)}</td>
        <td class="ops">${running
          ? `<button class="btn sm" data-cancel="${t.id}">取消</button>`
          : `<button class="btn sm" data-retry="${t.id}">重试</button>
             <button class="btn sm danger" data-del="${t.id}">删除</button>`}</td>
      </tr>`;
    }

    function render() {
      if (!state.items.length) {
        box.innerHTML = '<div class="empty">没有符合条件的任务。可以先到「上传素材」跑一次检测，或清空筛选条件。</div>';
        syncBulk();
        return;
      }
      const shown = state.items.length;
      const hasMore = shown < state.total;
      box.innerHTML = `
        <div class="table-wrap">
          <table class="grid">
            <thead>
              <tr>
                <th style="width:34px"><input type="checkbox" id="chkAll" /></th>
                <th>ID</th><th>媒体文件</th><th>大小</th><th>分辨率</th><th>帧率</th>
                <th>总帧数</th><th>总时长</th><th>模式</th><th>状态</th>
                <th>处理帧数</th><th>耗时</th><th>创建时间</th><th style="width:120px">操作</th>
              </tr>
            </thead>
            <tbody>${state.items.map(rowHtml).join('')}</tbody>
          </table>
        </div>
        <div class="list-status">已显示 ${shown} / 共 ${state.total} 条</div>
        <div class="load-more" id="tasksSentinel">${hasMore ? '向下滚动加载更多…' : '已全部加载'}</div>`;
      bind();
      syncBulk();
      observeSentinel();
    }

    function observeSentinel() {
      const s = $('#tasksSentinel');
      if (!s) return;
      if (observer) observer.disconnect();
      observer = new IntersectionObserver((entries) => {
        if (entries[0].isIntersecting) loadMore();
      }, { rootMargin: '200px 0px' });
      observer.observe(s);
    }

    function setPageChecked(checked) {
      state.items.forEach((t) => {
        if (checked) state.selected.add(t.id); else state.selected.delete(t.id);
      });
      $$('.rowchk', box).forEach((el) => { el.checked = checked; });
      const all = $('#chkAll');
      if (all) all.checked = checked;
      syncBulk();
    }

    function bind() {
      $$('tbody tr', box).forEach((tr) => {
        tr.ondblclick = (e) => {
          if (e.target.closest('input,button')) return;
          location.href = `task.html?id=${tr.dataset.id}`;
        };
      });

      $$('.rowchk', box).forEach((el) => {
        el.onchange = () => {
          const id = Number(el.dataset.id);
          if (el.checked) state.selected.add(id); else state.selected.delete(id);
          syncBulk();
        };
      });

      const all = $('#chkAll');
      if (all) {
        all.checked = state.items.length > 0 && state.items.every((t) => state.selected.has(t.id));
        all.onchange = () => setPageChecked(all.checked);
      }

      $$('button[data-del]', box).forEach((btn) => {
        btn.onclick = () => deleteTasks([Number(btn.dataset.del)]);
      });
      $$('button[data-retry]', box).forEach((btn) => {
        btn.onclick = () => retryTask(Number(btn.dataset.retry));
      });
      $$('button[data-cancel]', box).forEach((btn) => {
        btn.onclick = () => cancelTask(Number(btn.dataset.cancel), btn);
      });
    }

    function closeCtxMenu() {
      const m = document.getElementById('ctxMenu');
      if (m) m.remove();
      document.removeEventListener('mousedown', onAnyMouseDown, true);
    }

    function onAnyMouseDown(e) {
      const m = document.getElementById('ctxMenu');
      if (m && !m.contains(e.target)) closeCtxMenu();
    }

    function openCtxMenu(x, y) {
      closeCtxMenu();
      const menu = document.createElement('div');
      menu.className = 'ctxmenu';
      menu.id = 'ctxMenu';
      const n = state.selected.size;
      menu.innerHTML = `
        <button data-ctx="all">全选此页（${state.items.length}）</button>
        <button data-ctx="none" ${n ? '' : 'disabled'}>取消全选</button>
        <div class="ctx-sep"></div>
        <button data-ctx="del" ${n ? '' : 'disabled'}>删除选中（${n}）</button>`;
      document.body.appendChild(menu);
      const w = menu.offsetWidth;
      const h = menu.offsetHeight;
      menu.style.left = `${Math.min(x, window.innerWidth - w - 8)}px`;
      menu.style.top = `${Math.min(y, window.innerHeight - h - 8)}px`;
      menu.querySelectorAll('button').forEach((b) => {
        b.onclick = () => {
          const act = b.dataset.ctx;
          if (act === 'all') setPageChecked(true);
          if (act === 'none') setPageChecked(false);
          if (act === 'del') deleteTasks([...state.selected]);
          closeCtxMenu();
        };
      });
      setTimeout(() => document.addEventListener('mousedown', onAnyMouseDown, true), 0);
      const esc = (e) => { if (e.key === 'Escape') { closeCtxMenu(); document.removeEventListener('keydown', esc); } };
      document.addEventListener('keydown', esc);
      window.addEventListener('scroll', closeCtxMenu, { once: true, passive: true });
    }

    box.addEventListener('contextmenu', (e) => {
      if (!$('#tasksBox .grid')) return;
      if (e.target.closest('button')) return;
      e.preventDefault();
      openCtxMenu(e.clientX, e.clientY);
    });

    async function deleteTasks(ids) {
      if (!ids.length) { toast('先勾选要删除的任务', true); return; }
      const labels = ids.length === 1 ? `任务 #${ids[0]}` : `${ids.length} 条任务`;
      const ok = await showConfirm({
        title: `删除${labels}？`,
        lines: [
          '会同时删除：任务记录、检测框、帧记录、告警，以及对应的媒体文件（原始视频 / 红外 + 抽帧图）。',
          '同一媒体若还有其它任务，则保留该媒体文件。',
          '此操作不可恢复。',
        ],
        okText: '删除',
      });
      if (!ok) return;
      try {
        if (ids.length === 1) {
          await api(`/detect-tasks/${ids[0]}?delete_media=true`, { method: 'DELETE' });
          toast(`已删除任务 #${ids[0]}（记录与文件已清理，共享媒体除外）`);
        } else {
          const r = await api('/detect-tasks/bulk-delete', { method: 'POST', body: { ids, delete_media: true } });
          const skipped = (r.skipped || []).length;
          if (!r.deleted && !skipped) {
            toast('没有删除任何任务（可能已不存在或已结束）', true);
            await load();
            return;
          }
          toast(skipped ? `已删除 ${r.deleted} 条，跳过 ${skipped} 条（${r.skipped[0].reason}）` : `已删除 ${r.deleted} 条（记录与文件已清理，共享媒体除外）`, skipped > 0);
        }
        state.selected.clear();
        syncBulk();
        await load();
      } catch (err) {
        toast(`删除失败：${err.message}${err.code ? '（' + err.code + '）' : ''}`, true);
      }
    }

    async function retryTask(id) {
      try {
        await api(`/detect-tasks/${id}/retry`, { method: 'POST' });
        toast(`任务 #${id} 已重新排队`);
        await load();
      } catch (err) {
        toast(`重试失败：${err.message}${err.code ? '（' + err.code + '）' : ''}`, true);
      }
    }

    async function cancelTask(id, btn) {
      btn.disabled = true;
      btn.textContent = '取消中…';
      try {
        await api(`/detect-tasks/${id}/cancel`, { method: 'POST' });
        toast(`任务 #${id} 已请求取消`);
        await load();
      } catch (err) {
        toast(`取消失败：${err.message}${err.code ? '（' + err.code + '）' : ''}`, true);
        btn.disabled = false;
        btn.textContent = '取消';
      }
    }

    $('#refreshTasks').onclick = load;
    $('#btnSearch').onclick = load;
    $('#btnReset').onclick = () => {
      $('#fStatus').value = '';
      $('#fMode').value = '';
      $('#fQ').value = '';
      $('#fFrom').value = '';
      $('#fTo').value = '';
      load();
    };
    $('#fQ').onkeydown = (e) => { if (e.key === 'Enter') load(); };
    $('#bulkDelete').onclick = () => deleteTasks([...state.selected]);

    await load();
  })();
}
