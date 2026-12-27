/* 业务界面 2：检测详情（task.html?id=17）
 *
 * 三块内容：
 *   1) 基本信息（含模式选择原因）
 *   2) 播放器：自动播放 + 播放/暂停 + 逐帧 + 进度条跳看 + 报警帧红色标记
 *   3) 报警帧与全部处理帧的快捷跳转
 */
(async function () {
  await requireAuth();
  mountTopbar('tasks');

  /** decision_evidence 是 JSON 字符串；美观输出，解析失败时原样显示。 */
  function prettyEvidence(raw) {
    if (!raw) return '';
    try { return JSON.stringify(JSON.parse(raw), null, 2); } catch { return String(raw); }
  }

  const detailBox = $('#detailBox');
  const taskId = queryParam('id');
  if (!taskId) {
    detailBox.innerHTML = '<div class="card"><div class="empty">缺少任务 ID。</div></div>';
    return;
  }

  let task, frames, boxesByFrame, regionList;
  // 处理中实时状态：renderFrameBoxes 也要读它（角标前缀），所以提前声明
  const LIVE = { running: false, total: null, processed: 0, done: false, frontierMs: 0, waiting: false, wsOk: false, lastFrameAt: 0 };
  try {
    task = await api(`/detect-tasks/${taskId}`);
    frames = await api(`/detect-tasks/${taskId}/frames`);
    const allDets = await api(`/detect-tasks/${taskId}/detections`);
    // 警戒区域：播放时要叠在画面上，所以和检测结果一起加载
    regionList = await api(`/regions?media_id=${task.media_id}`);
    boxesByFrame = new Map();
    for (const d of allDets) {
      if (!boxesByFrame.has(d.frame_index)) boxesByFrame.set(d.frame_index, []);
      boxesByFrame.get(d.frame_index).push(d);
    }
  } catch (err) {
    detailBox.innerHTML = `<div class="card"><div class="empty">加载失败：${esc(err.message)}</div></div>`;
    return;
  }

  const media = task.media || {};
  const isVideo = media.media_type === 'video';
  const hotFrames = frames.filter((f) => f.intrusion_count > 0);
  const stride = media.frame_stride || 1;

  let jumpToFrame = () => {};
  let scrubDragging = false;
  window.addEventListener('pointerup', () => { scrubDragging = false; });

  /** 把连续帧归并成区间：相邻帧的帧号差不超过抽帧步长就算同一段 */
  function groupConsecutive(list, step) {
    const sorted = [...list].sort((a, b) => a.frame_index - b.frame_index);
    const groups = [];
    for (const f of sorted) {
      const last = groups[groups.length - 1];
      if (last && f.frame_index - last[last.length - 1].frame_index <= (step || 1)) {
        last.push(f);
      } else {
        groups.push([f]);
      }
    }
    return groups;
  }

  /** 全部处理帧：按「报警 / 正常」连续段归并 */
  function groupByStatus(list, step) {
    const sorted = [...list].sort((a, b) => a.frame_index - b.frame_index);
    const groups = [];
    for (const f of sorted) {
      const hot = (f.intrusion_count || 0) > 0;
      const last = groups[groups.length - 1];
      if (last && last.hot === hot &&
          f.frame_index - last.frames[last.frames.length - 1].frame_index <= (step || 1)) {
        last.frames.push(f);
      } else {
        groups.push({ hot, frames: [f] });
      }
    }
    return groups;
  }

  function rangeLabel(framesGroup) {
    const a = framesGroup[0].frame_index;
    const b = framesGroup[framesGroup.length - 1].frame_index;
    return a === b ? `帧 ${a}` : `帧 ${a}–${b}`;
  }

  function groupHtml(group, showStatus) {
    const list = group.frames;
    const hot = !!group.hot;
    const count = list.length;
    const slider = (isVideo && count > 1)
      ? `<input type="range" class="frame-scrub" min="0" max="${count - 1}" step="1" value="0" title="拖动查看这一区间的帧" />`
      : '';
    return `<div class="range-group${hot ? ' hot' : ''}">
      <div class="range-head">
        ${showStatus ? `<span class="tag ${hot ? 'err' : 'mut'}">${hot ? '报警' : '正常'}</span>` : '<span class="tag err">报警</span>'}
        <span class="range-label">${rangeLabel(list)}</span>
        <span class="range-count muted-small">${count} 帧</span>
      </div>
      ${slider ? `<div class="range-slider">
        ${slider}
        <span class="scrub-now muted-small">帧 ${list[0].frame_index}</span>
      </div>` : ''}
    </div>`;
  }

  function bindScrubbers(container, groups) {
    container.querySelectorAll('.range-group').forEach((row, idx) => {
      const slider = row.querySelector('.frame-scrub');
      if (!slider) return;
      const g = groups[idx];
      const now = row.querySelector('.scrub-now');
      slider.addEventListener('input', () => {
        const f = g.frames[Number(slider.value)];
        if (!f) return;
        if (now) now.textContent = '帧 ' + f.frame_index;
        jumpToFrame(f);
      });
      slider.addEventListener('pointerdown', () => { scrubDragging = true; });
      // 松开后只恢复实时刷新，不重建 DOM（避免把滑块位置重置回 0）
      const finish = () => { scrubDragging = false; };
      slider.addEventListener('change', finish);
    });
  }

  function renderChips() {
    if (scrubDragging) return;
    const hot = frames.filter((f) => (f.intrusion_count || 0) > 0);
    const hotCount = $('#hotCount');
    if (hotCount) hotCount.textContent = hot.length;

    const hotWrap = $('#hotChipsWrap');
    if (hotWrap) {
      const groups = groupConsecutive(hot, stride).map((fl) => ({ hot: true, frames: fl }));
      hotWrap.innerHTML = groups.length
        ? `<div class="range-groups">${groups.map((g) => groupHtml(g, false)).join('')}</div>`
        : '<div class="empty" style="padding:18px" id="hotEmpty">该任务没有产生侵入告警。检查是否设置了警戒区域，或目标是否落在区域外。</div>';
      bindScrubbers(hotWrap, groups);
    }

    const marks = $('#seekMarks');
    if (marks && isVideo) {
      const dur = media.duration_ms || 0;
      marks.innerHTML = frames
        .filter((f) => (f.intrusion_count || 0) > 0 && f.frame_ts_ms != null)
        .map((f) => {
          const pct = dur ? (f.frame_ts_ms / dur) * 100 : 0;
          return `<div class="mark" style="left:${Math.min(100, Math.max(0, pct))}%"
                    title="第 ${f.frame_index} 帧 · 侵入 ${f.intrusion_count} 个"></div>`;
        }).join('');
    }

    const all = $('#allChips');
    if (all) {
      const groups = groupByStatus(frames, stride);
      all.innerHTML = groups.length
        ? `<div class="range-groups">${groups.map((g) => groupHtml(g, true)).join('')}</div>`
        : '<span class="muted-small" id="allChipsEmpty">暂无（等待第一帧…）</span>';
      bindScrubbers(all, groups);
    }
  }

  document.title = `${media.original_name || '检测任务 ' + task.id} · 检测详情`;

  detailBox.innerHTML = `
    <div class="detail-head">
      <a class="back" href="home.html#secTasks">← 返回列表</a>
      <h1>${esc(media.original_name || '检测任务 ' + task.id)}</h1>
      ${statusTag(task.status)}
      <span class="tag mut">${task.requested_mode}${task.actual_mode ? ' → ' + task.actual_mode : ''}</span>
      ${(task.status === 'pending' || task.status === 'running') ? '<button class="btn sm" id="btnCancel">取消任务</button>' : ''}
    </div>
    ${(task.status === 'failed' || task.status === 'timeout') && task.error_message
      ? `<div class="form-err task-error"><b>${task.status === 'timeout' ? '任务超时' : '检测失败'}：</b>${esc(task.error_message)}。可返回任务列表重试。</div>`
      : task.status === 'pending' ? '<div class="task-state-note">任务已提交，正在等待执行。</div>'
        : task.status === 'running' ? `<div class="task-state-note">检测正在进行，已处理 ${task.frames_processed ?? 0}${media.total_frames != null ? ` / ${media.total_frames}` : ''} 帧。</div>`
          : task.status === 'cancelled' ? '<div class="task-state-note">任务已取消，已处理的部分结果仍可查看。</div>' : ''}

    <div class="card">
      <h2>基本信息</h2>
      <div class="kv">
        <div><span class="k">分辨率</span><span class="v">${media.width && media.height ? `${media.width}×${media.height}` : '—'}</span></div>
        <div><span class="k">帧率</span><span class="v">${media.fps != null ? Number(media.fps).toFixed(2) + ' fps' : '—'}</span></div>
        <div><span class="k">总帧数</span><span class="v">${media.total_frames ?? '—'}</span></div>
        <div><span class="k">总时长</span><span class="v">${media.duration_ms != null ? fmtDuration(media.duration_ms) : '—'}</span></div>
        <div><span class="k">抽帧步长</span><span class="v">每 ${stride} 帧</span></div>
        <div><span class="k">处理帧数</span><span class="v">${task.frames_processed}</span></div>
        <div><span class="k">端到端</span><span class="v">${task.elapsed_ms != null ? task.elapsed_ms + ' ms' : '—'}</span></div>
        <div><span class="k">推理累计</span><span class="v">${task.inference_ms_total != null ? task.inference_ms_total + ' ms' : '—'}</span></div>
      </div>
      <div class="reason"><b>模式选择原因：</b>${esc(task.decision_reason || '—')}</div>
      ${task.decision_evidence ? `<details class="decision-evidence" style="margin-top:8px">
        <summary style="cursor:pointer;color:#94a3b8">查看选择依据（采样帧统计 / 阈值）</summary>
        <pre style="white-space:pre-wrap;font-size:12px;color:#94a3b8;margin:8px 0 0">${esc(prettyEvidence(task.decision_evidence))}</pre>
      </details>` : ''}
    </div>

    <div class="card">
      <h2>画面与进度</h2>
      <div class="player-tools">
        <label class="chk">
          <input type="checkbox" id="chkRegions" ${regionList.length ? 'checked' : 'disabled'} />
          显示警戒区域${regionList.length ? `（${regionList.length} 个）` : '（未设置）'}
        </label>
        <label class="chk" title="只在画面上合并同目标的近邻框，不改数据库/告警">
          <input type="checkbox" id="chkMergeGhosts" checked />
          合并重叠框（演示）
        </label>
        <span style="font-size:12px;color:#94a3b8">实线 = confirmed；虚线 = tentative / static（不告警）</span>
        <span class="spacer"></span>
        ${isVideo ? '<button class="btn sm" id="btnDownload">下载标注视频</button>' : ''}
      </div>
      <div class="player-layout">
        <div class="player-main">
          <div class="player">
            <div class="media-box">
              <div class="fit" id="fitBox">
                ${isVideo
                  ? '<video id="vid" muted playsinline preload="auto"></video>'
                  : '<img class="frame" id="still" alt="检测帧" />'}
                <canvas class="overlay" id="overlay"></canvas>
              </div>
            </div>
          </div>

          ${isVideo ? `
          <div class="seek" id="seek" title="点击或拖动跳看（仅可跳到已处理区间）">
            <div class="track"></div>
            <div class="buffer" id="seekBuffer"></div>
            <div class="fill" id="seekFill"></div>
            <div class="knob" id="seekKnob"></div>
            <div id="seekMarks" style="position:absolute;inset:0;pointer-events:none">
              ${hotFrames.filter((f) => f.frame_ts_ms != null).map((f) => {
                const dur = media.duration_ms || 0;
                const pct = dur ? (f.frame_ts_ms / dur) * 100 : 0;
                return `<div class="mark" style="left:${Math.min(100, Math.max(0, pct))}%"
                          title="第 ${f.frame_index} 帧 · 侵入 ${f.intrusion_count} 个"></div>`;
              }).join('')}
            </div>
          </div>

          <div class="controls">
            <button class="btn sm" id="btnPlay">暂停</button>
            <button class="btn sm" id="btnPrevFrame">◀ 上一帧</button>
            <button class="btn sm" id="btnNextFrame">下一帧 ▶</button>
            <span class="time" id="clock">00:00 / ${fmtClock(media.duration_ms || 0)}</span>
            <span class="spacer"></span>
            <span class="muted-small">自动播放（已静音）</span>
            <span class="frame-badge" id="frameBadge">—</span>
          </div>
          ` : `
          <div class="controls">
            <span class="frame-badge" id="frameBadge">—</span>
            <span class="spacer"></span>
            <span class="muted-small">静态图片，无时间轴</span>
          </div>
          `}
        </div>

        <aside class="frame-panel">
          <div class="frame-panel-head">
            <h3>报警帧（共 <span id="hotCount">${hotFrames.length}</span> 帧）</h3>
            <span class="muted-small">按区间归并，拖动查看</span>
          </div>
          <div id="hotChipsWrap"></div>

          <div class="frame-panel-head" style="margin-top:14px">
            <h3>全部处理帧</h3>
            <span class="muted-small">连续状态归并</span>
          </div>
          <div id="allChips"></div>
        </aside>
      </div>
    </div>`;

  // 初始渲染帧区间（之后实时处理中会由 renderChips 刷新）
  renderChips();

  // 方案 A：任务异步执行时，播放器初始化完成后由 startLive() 接管实时叠加，
  const btnCancel = $('#btnCancel');
  if (btnCancel) {
    btnCancel.onclick = async () => {
      if (!confirm('确定取消这个检测任务？已处理的部分结果会保留。')) return;
      btnCancel.disabled = true;
      btnCancel.textContent = '取消中…';
      try {
        await api(`/detect-tasks/${task.id}/cancel`, { method: 'POST' });
        toast('已请求取消，等待当前帧结束');
        setTimeout(() => location.reload(), 1200);
      } catch (err) {
        toast('取消失败：' + err.message, true);
        btnCancel.disabled = false;
        btnCancel.textContent = '取消任务';
      }
    };
  }

  const fitBox = $('#fitBox');
  const overlay = $('#overlay');
  const badge = $('#frameBadge');

  // 是否叠加显示警戒区域（有区域时默认开）
  let showRegions = regionList.length > 0;
  // 演示用：把同一目标的重叠近邻框在画面上合并为一个；不改 detections/告警
  let mergeGhosts = true;
  // 由「图片 / 视频」两个分支各自赋值，供开关和下载后重绘使用
  let redraw = () => {};

  const chkRegions = $('#chkRegions');
  if (chkRegions) {
    chkRegions.onchange = () => { showRegions = chkRegions.checked; redraw(); };
  }
  const chkMergeGhosts = $('#chkMergeGhosts');
  if (chkMergeGhosts) {
    mergeGhosts = chkMergeGhosts.checked;
    chkMergeGhosts.onchange = () => { mergeGhosts = chkMergeGhosts.checked; redraw(); };
  }

  /* 下载标注视频：区域轮廓 + 检测框烧进画面，后端渲染。
     默认出 MP4(H.264)，没有 ffmpeg 时退回 WebM。
     下载要带 token，不能用 <a href> 直连，所以走 fetch → blob → 临时链。 */
  const btnDownload = $('#btnDownload');
  if (btnDownload) {
    btnDownload.onclick = async () => {
      const old = btnDownload.textContent;
      btnDownload.disabled = true;
      btnDownload.textContent = '渲染中…';
      try {
        const res = await fetch(`${API_BASE}/api/detect-tasks/${task.id}/render`, {
          headers: AUTH.token ? { Authorization: `Bearer ${AUTH.token}` } : {},
        });
        if (!res.ok) {
          let detail = '';
          try { detail = (await res.json()).message || ''; } catch { /* 非 JSON */ }
          throw new Error(detail || `HTTP ${res.status}`);
        }

        // 文件名和格式都以后端返回为准（可能是 mp4，也可能退回 webm）
        let name = `task${task.id}_annotated.mp4`;
        const cd = res.headers.get('content-disposition') || '';
        const m = cd.match(/filename="?([^"]+)"?/);
        if (m) name = m[1];
        const isWebm = name.endsWith('.webm');

        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        toast(`标注视频已开始下载（${isWebm ? 'WebM' : 'MP4'}）`);
      } catch (err) {
        toast('导出失败：' + err.message, true);
      } finally {
        btnDownload.disabled = false;
        btnDownload.textContent = old;
      }
    };
  }

  /* ---------------------------------------------------------- 叠加绘制 */

  /**
   * 把归一化框画到 canvas 上。
   * 关键点：视频/图片按 object-fit 等比缩放后会有留黑边，
   * 所以要先算出"实际显示区域"（缩放比 + 偏移），否则框会整体偏移。
   */


  /**
   * 仅用于画面显示：把同一目标的近邻重影框合并为一个。
   * 不改 detections、不改 track_id、不改告警；分析模式可关闭开关看全部框。
   * 先保留 alert_allowed，再按 score 排序，取中心距离/尺寸最合理者。
   */
  function collapseGhostBoxes(list) {
    if (!mergeGhosts || list.length < 2) return list;
    const sorted = [...list].sort((a, b) => {
      const aa = a.alert_allowed !== false ? 1 : 0, bb = b.alert_allowed !== false ? 1 : 0;
      return bb - aa || (b.score || 0) - (a.score || 0);
    });
    const kept = [];
    for (const b of sorted) {
      const bcx = (b.x1 + b.x2) / 2, bcy = (b.y1 + b.y2) / 2;
      const bd = Math.hypot(b.x2 - b.x1, b.y2 - b.y1) || 1e-6;
      const dup = kept.some((k) => {
        const kcx = (k.x1 + k.x2) / 2, kcy = (k.y1 + k.y2) / 2;
        const kd = Math.hypot(k.x2 - k.x1, k.y2 - k.y1) || 1e-6;
        const dist = Math.hypot(bcx - kcx, bcy - kcy) / Math.max(bd, kd);
        const wr = (b.x2 - b.x1) / Math.max(1e-6, k.x2 - k.x1);
        const hr = (b.y2 - b.y1) / Math.max(1e-6, k.y2 - k.y1);
        const sizeRatio = Math.max(wr, 1 / Math.max(wr, 1e-6)) * Math.max(hr, 1 / Math.max(hr, 1e-6));
        return dist <= 0.30 && sizeRatio <= 3.0;
      });
      if (!dup) kept.push(b);
    }
    return kept;
  }

  function renderFrameBoxes(frameIndex, natW, natH) {
    // frameIndex === null 表示"这个时间点还没处理到"：只画警戒区域，不画任何框
    const rawBoxes = frameIndex == null ? [] : (boxesByFrame.get(frameIndex) || []);
    const boxes = collapseGhostBoxes(rawBoxes);
    const f = frameIndex == null ? null : frames.find((x) => x.frame_index === frameIndex);
    const count = f ? f.intrusion_count : 0;

    if (frameIndex != null) {
      const prefix = LIVE.running
        ? `实时 ${LIVE.processed}${LIVE.total ? '/' + LIVE.total : ''} 帧` + (LIVE.waiting ? '（缓冲中）' : '') + ' · '
        : '';
      badge.textContent = prefix + `帧 ${frameIndex} · 目标 ${boxes.length} 个` + (count ? ` · 侵入 ${count}` : '');
    }

    // 多点侵入就逐个标红；这里按顺序取前 count 个
    const host = fitBox.getBoundingClientRect();
    overlay.width = Math.max(1, Math.round(host.width));
    overlay.height = Math.max(1, Math.round(host.height));
    const ctx = overlay.getContext('2d');
    ctx.clearRect(0, 0, overlay.width, overlay.height);
    if (!natW || !natH) return;

    const scale = Math.min(overlay.width / natW, overlay.height / natH);
    const dw = natW * scale, dh = natH * scale;
    const ox = (overlay.width - dw) / 2, oy = (overlay.height - dh) / 2;
    ctx.lineWidth = 2;
    ctx.font = '12px ui-monospace, Consolas, monospace';

    // ---- 警戒区域：半透明填充 + 橙色轮廓，画在检测框下层 ----
    if (showRegions) {
      for (const r of regionList) {
        const rp = r.points;
        if (!rp || rp.length < 3) continue;

        ctx.beginPath();
        ctx.moveTo(ox + rp[0][0] * dw, oy + rp[0][1] * dh);
        for (let k = 1; k < rp.length; k++) ctx.lineTo(ox + rp[k][0] * dw, oy + rp[k][1] * dh);
        ctx.closePath();

        ctx.fillStyle = 'rgba(245,158,11,.14)';
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = '#f59e0b';
        ctx.stroke();

        // 区域名（canvas 能用系统字体，中文正常显示）
        const nm = r.name || `区域${r.id}`;
        ctx.font = '12px ui-monospace, Consolas, monospace';
        const nw = ctx.measureText(nm).width;
        const nx = ox + rp[0][0] * dw, ny = oy + rp[0][1] * dh;
        ctx.fillStyle = 'rgba(180,83,9,.92)';
        ctx.fillRect(nx, ny, nw + 8, 16);
        ctx.fillStyle = '#fff';
        ctx.fillText(nm, nx + 4, ny + 12);

        ctx.lineWidth = 2;
        ctx.font = '12px ui-monospace, Consolas, monospace';
      }
    }

    boxes.forEach((b, i) => {
      const state = b.track_state || '';
      const isTentative = state === 'tentative';
      const isStatic = state === 'static';
      const tracked = isTentative || isStatic;
      // 只有 confirmed 且 alert_allowed 的框才算“侵入”；tentative/static
      // 保留在画面中作为证据，但不参与入侵计数、不告警。
      const inside = !tracked && b.alert_allowed !== false && i < count;
      const x = ox + b.x1 * dw, y = oy + b.y1 * dh;
      const w = (b.x2 - b.x1) * dw, h = (b.y2 - b.y1) * dh;

      ctx.setLineDash(tracked ? [6, 4] : []);
      if (tracked) {
        ctx.strokeStyle = isStatic ? '#94a3b8' : '#f59e0b';
      } else {
        ctx.strokeStyle = inside ? '#ef4444' : '#22c55e';
      }
      ctx.strokeRect(x, y, w, h);

      const prefix = isTentative ? '暂定 ' : isStatic ? '静态 ' : '';
      const label = prefix + b.score.toFixed(2) + (inside ? ' 侵入' : '');
      const tw = ctx.measureText(label).width;
      if (tracked) {
        ctx.fillStyle = isStatic ? 'rgba(100,116,139,.92)' : 'rgba(245,158,11,.92)';
      } else {
        ctx.fillStyle = inside ? 'rgba(239,68,68,.88)' : 'rgba(34,197,94,.88)';
      }
      ctx.fillRect(x, Math.max(0, y - 15), tw + 8, 15);
      ctx.fillStyle = '#fff';
      ctx.fillText(label, x + 4, Math.max(11, y - 4));
      ctx.setLineDash([]);
    });
  }

  /* ---------------------------------------------------------- 静态图片 */
  if (!isVideo) {
    const still = $('#still');
    // 图片任务很快，但上传后立刻跳转时可能还没跑完；这里轮询到终态再刷新，
    // 避免直接请求 /frames/0 得到 404 或停留在空结果。
    if (task.status === 'pending' || task.status === 'running') {
      badge.textContent = '图片检测中…';
      const timer = setInterval(async () => {
        try {
          const t = await api(`/detect-tasks/${task.id}`);
          if (['succeeded', 'failed', 'timeout', 'cancelled'].includes(t.status)) {
            clearInterval(timer);
            if (t.status === 'succeeded') location.reload();
            else toast('图片检测未成功：' + (t.error_message || t.status), true);
          }
        } catch {
          clearInterval(timer);
        }
      }, 400);
      return;
    }
    const firstIdx = frames.length ? frames[0].frame_index : 0;
    redraw = () => {
      if (still.naturalWidth) renderFrameBoxes(firstIdx, still.naturalWidth, still.naturalHeight);
    };
    try {
      still.src = await blobUrl(`/media/${task.media_id}/frames/${firstIdx}`);
      still.onload = redraw;
    } catch (err) {
      fitBox.innerHTML = `<div class="empty" style="color:#aab">${esc(err.message)}</div>`;
    }
    window.addEventListener('resize', () => redraw());
    return;
  }

  /* ---------------------------------------------------------- 视频 */
  const vid = $('#vid');
  const seek = $('#seek');
  const fillEl = $('#seekFill');
  const knob = $('#seekKnob');
  const clock = $('#clock');
  const btnPlay = $('#btnPlay');
  let durationMs = media.duration_ms || 0;
  let currentFrame = frames.length ? frames[0].frame_index : 0;
  let drawn = false;   // 首帧是否已经绘制过（见 updateOverlay 里的说明）

  function showVideoError(detail) {
    badge.textContent = '';
    fitBox.innerHTML = `
      <div style="padding:34px 20px;text-align:center;color:#cbd5e1">
        <div style="font-size:14px;margin-bottom:6px">浏览器无法播放该视频</div>
        <div style="font-size:12px;color:#94a3b8;line-height:1.7">
          ${esc(detail)}<br>
          常见原因：① 文件是 <b>MPEG-4 Part 2（mp4v）</b> 编码，Chromium 内核不支持；
          ② 文件损坏或下载不完整。<br>
          转码建议：<code style="color:#e2e8f0">ffmpeg -i in.mp4 -c:v libx264 -pix_fmt yuv420p out.mp4</code>
        </div>
      </div>`;
  }

  /** 把 MediaError 翻译成人话——只有它才是"真的解不了"的权威信号 */
  function mediaErrorText(err) {
    if (!err) return '未知错误。';
    switch (err.code) {
      case 1: return '播放被中止（MEDIA_ERR_ABORTED）。';
      case 2: return '网络错误，文件读取中断（MEDIA_ERR_NETWORK）。';
      case 3: return '解码失败，文件可能损坏（MEDIA_ERR_DECODE）。';
      case 4: return '浏览器不支持这种编码（MEDIA_ERR_SRC_NOT_SUPPORTED）。';
      default: return `未知错误（code=${err.code}）。`;
    }
  }

  badge.textContent = '正在加载视频…';
  try {
    vid.src = await blobUrl(`/media/${task.media_id}/video`);
  } catch (err) {
    fitBox.innerHTML = `<div class="empty" style="color:#aab">视频加载失败：${esc(err.message)}</div>`;
    return;
  }

  // ⚠️ 定时器**只做"慢"的提示，不断言"无法播放"**。
  // 实测踩过：headless 的虚拟时间会快进定时器，30MB 的 blob 还在解码时就触发，
  // 于是明明能播也被判成"浏览器无法播放"。权威信号只有 video 的 error 事件。
  const slowTimer = setTimeout(() => {
    if (!vid.videoWidth) badge.textContent = '视频加载较慢，仍在等待…';
  }, 8000);

  vid.addEventListener('loadedmetadata', () => clearTimeout(slowTimer), { once: true });
  vid.addEventListener('error', () => {
    clearTimeout(slowTimer);
    showVideoError(mediaErrorText(vid.error));
  }, { once: true });

  /** 找时间上最接近当前播放位置的"已处理帧" */
  function nearestFrame(ms) {
    let best = null, bestD = Infinity;
    for (const f of frames) {
      if (f.frame_ts_ms == null) continue;
      const d = Math.abs(f.frame_ts_ms - ms);
      if (d < bestD) { bestD = d; best = f; }
    }
    return best;
  }

  function updateOverlay(force = false) {
    if (!vid.videoWidth) return;
    const ms = vid.currentTime * 1000;
    const f = nearestFrame(ms);

    // 处理中：播放头落到"还没处理到"的时间段时，不要拿最近邻的框硬套（会张冠李戴），
    // 只画警戒区域。容差取一个抽帧间隔 × 0.9。
    let target = null;
    if (f) {
      const strideMs = stride * (1000 / (Number(media.fps) || 25));
      const near = f.frame_ts_ms != null && Math.abs(f.frame_ts_ms - ms) <= strideMs * 0.9;
      if (near) target = f.frame_index;
    }

    // 不能只用"帧号变了"来判断是否重绘：currentFrame 初始就是第一帧，
    // 首次调用会因"没变化"而跳过，导致首帧框画不出来、角标停在"正在加载视频…"。
    if (force || !drawn || target !== currentFrame) {
      currentFrame = target;
      if (target == null && LIVE.running) {
        badge.textContent = `实时 ${LIVE.processed}${LIVE.total ? '/' + LIVE.total : ''} 帧 · 当前时间点尚未处理`;
      }
      renderFrameBoxes(target, vid.videoWidth, vid.videoHeight);
      drawn = true;
    }
  }

  function updateProgress() {
    const total = durationMs || (vid.duration ? vid.duration * 1000 : 0);
    const pct = total ? Math.min(100, (vid.currentTime * 1000 / total) * 100) : 0;
    fillEl.style.width = pct + '%';
    knob.style.left = pct + '%';
    clock.textContent = `${fmtClock(vid.currentTime * 1000)} / ${fmtClock(total)}`;
    updateBufferBar();
  }

  vid.addEventListener('loadedmetadata', () => {
    clearTimeout(slowTimer);
    if (!durationMs && vid.duration) durationMs = vid.duration * 1000;
    clock.textContent = `00:00 / ${fmtClock(durationMs)}`;
    updateProgress();
    updateOverlay();

    // ---- 自动播放 ----
    // 浏览器策略：静音才允许自动播放（本项目的视频没有音轨，静音无感）
    vid.muted = true;
    if (LIVE.running && LIVE.frontierMs <= 0) {
      // 一帧都还没处理完：先别播，否则会把未处理的片段播出去（虽然马上会被暂停）
      LIVE.waiting = true;
      refreshLiveBadge();
      vid.pause();
      return;
    }
    const p = vid.play();
    if (p && p.catch) {
      p.catch(() => {
        // 被拦截时退回手动，并提示
        btnPlay.textContent = '播放';
        toast('浏览器拦截了自动播放，请点「播放」');
      });
    }
  });
  vid.addEventListener('timeupdate', () => { updateProgress(); checkFrontier(); updateOverlay(); syncPlayBtn(); });
  // 按钮文案按实际状态推导，避免 play/pause/ended 的事件顺序问题
  function syncPlayBtn() {
    btnPlay.textContent = vid.ended ? '重播' : (vid.paused ? '播放' : '暂停');
  }
  vid.addEventListener('play', syncPlayBtn);
  vid.addEventListener('pause', syncPlayBtn);
  vid.addEventListener('ended', syncPlayBtn);
  vid.addEventListener('seeked', updateOverlay);

  // 播放守卫：用 requestAnimationFrame 同时做两件事：
  // 1) 检查 "已处理边界"（不能只靠 timeupdate，它只有 ~4Hz）；
  // 2) 按当前 video.currentTime 重算/重绘检测框。
  //    不能只在 timeupdate 里 updateOverlay：25fps 视频下 timeupdate 约 4Hz，
  //    框会落后 5–6 帧（约 200–250ms），看起来就像"框追不上目标"。
  let guardRaf = 0;
  function guardTick() {
    checkFrontier();
    updateOverlay();
    updateProgress();
    guardRaf = requestAnimationFrame(guardTick);
  }
  function startGuard() {
    if (!guardRaf) guardRaf = requestAnimationFrame(guardTick);
  }
  function stopGuard() {
    if (guardRaf) { cancelAnimationFrame(guardRaf); guardRaf = 0; }
  }
  vid.addEventListener('play', startGuard);
  vid.addEventListener('pause', stopGuard);
  vid.addEventListener('ended', stopGuard);

  btnPlay.onclick = () => {
    if (vid.ended) { vid.currentTime = 0; vid.play().catch(() => {}); return; }
    if (vid.paused) vid.play().catch(() => toast('无法播放', true));
    else vid.pause();
  };

  const step = media.fps ? 1 / media.fps : 1 / 25;
  $('#btnPrevFrame').onclick = () => {
    vid.pause();
    vid.currentTime = Math.max(0, vid.currentTime - step);
  };
  $('#btnNextFrame').onclick = () => {
    vid.pause();
    // 同样不能越过已处理边界，否则会停在一张"还没有框"的帧上
    vid.currentTime = clampToFrontier(vid.currentTime * 1000 + step * 1000) / 1000;
  };

  // 进度条：点击/拖动跳看（手动跳转会停止"跟随处理进度"）
  let dragging = false;
  function seekTo(clientX) {
    const r = seek.getBoundingClientRect();
    const pct = Math.min(1, Math.max(0, (clientX - r.left) / r.width));
    const total = durationMs || (vid.duration ? vid.duration * 1000 : 0);
    if (total) vid.currentTime = clampToFrontier(pct * total) / 1000;
  }
  seek.addEventListener('mousedown', (e) => {
    dragging = true;
    vid.pause();
    seekTo(e.clientX);
    e.preventDefault();
  });
  window.addEventListener('mousemove', (e) => { if (dragging) seekTo(e.clientX); });
  window.addEventListener('mouseup', () => { dragging = false; });

  // 帧区间进度条：拖动时跳转到对应帧（上方画面同步显示）
  jumpToFrame = (f) => {
    if (!f || f.frame_ts_ms == null) { toast('该帧没有时间戳', true); return; }
    // 选帧后**保持暂停**，方便停在画面上看框和区域
    vid.pause();
    vid.currentTime = clampToFrontier(Number(f.frame_ts_ms)) / 1000;
    updateOverlay(true);
  };

  redraw = () => {
    if (vid.videoWidth) renderFrameBoxes(currentFrame, vid.videoWidth, vid.videoHeight);
  };
  window.addEventListener('resize', () => redraw());

  /* ---------------- 方案 A：处理中实时叠加（就地播放器，不另开预览） ---------------- */

  function refreshLiveBadge() {
    if (!LIVE.running) return;
    badge.textContent =
      `实时 ${LIVE.processed}${LIVE.total ? '/' + LIVE.total : ''} 帧` +
      ` · 可播放到 ${fmtClock(LIVE.frontierMs)}` +
      (LIVE.waiting ? ' · 缓冲中…' : '');
  }


  let chipsQueued = false;
  function scheduleChips() {
    if (chipsQueued) return;
    chipsQueued = true;
    requestAnimationFrame(() => { chipsQueued = false; renderChips(); });
  }

  /** 进度条上的"已处理区间"（浅色缓冲条）：处理中只能播到这里 */
  function updateBufferBar() {
    const el = $('#seekBuffer');
    if (!el) return;
    const total = durationMs || (vid.duration ? vid.duration * 1000 : 0);
    const pct = total && LIVE.running ? Math.min(100, (LIVE.frontierMs / total) * 100) : 100;
    el.style.width = pct + '%';
  }

  /** 播到已处理边界就暂停等待（像视频网站缓冲） */
  function checkFrontier() {
    if (!LIVE.running || !vid.duration) return;
    if (vid.currentTime * 1000 >= LIVE.frontierMs - 30 && !LIVE.waiting) {
      LIVE.waiting = true;
      vid.pause();
      // 播放头可能刚好越过边界（rAF 也有 <1 帧的粒度），回退到最后一张已处理帧，
      // 否则暂停画面里会有一个"没有框"的目标，看起来像漏检
      if (LIVE.frontierMs > 0 && vid.currentTime * 1000 > LIVE.frontierMs) {
        vid.currentTime = LIVE.frontierMs / 1000;
      }
      refreshLiveBadge();
    }
  }

  /** 跳转钳制：处理中不允许跳到还没处理的位置 */
  function clampToFrontier(ms) {
    if (!LIVE.running) return ms;
    if (ms > LIVE.frontierMs) {
      toast('该位置还在处理，已跳到最新已处理处', true);
      return LIVE.frontierMs;
    }
    return ms;
  }

  /** 收到一帧检测结果：并入本地数据 → 刷新区间 → 跟随播放头 */
  function onLiveFrame(m) {
    if (m.frame_index == null) return;
    const entry = {
      frame_index: m.frame_index,
      frame_ts_ms: m.ts_ms,
      target_count: (m.boxes || []).length,
      intrusion_count: (m.region_ids || []).length,
      max_score: (m.boxes || []).reduce((a, b) => Math.max(a, b.score), 0) || null,
    };
    if (!frames.some((x) => x.frame_index === entry.frame_index)) frames.push(entry);
    boxesByFrame.set(m.frame_index, (m.boxes || []).map((b) => ({ ...b, frame_index: m.frame_index })));
    LIVE.processed = m.processed || frames.length;
    LIVE.lastFrameAt = Date.now();
    if (m.total) LIVE.total = m.total;
    refreshLiveBadge();
    scheduleChips();

    // 缓冲边界前移：更新"可播放"区间；如果之前在等，缓冲够 0.8 秒就自动续播
    if (m.ts_ms != null) {
      LIVE.frontierMs = Math.max(LIVE.frontierMs, m.ts_ms);
      updateBufferBar();
      if (LIVE.waiting && LIVE.frontierMs - vid.currentTime * 1000 > 1500) {
        LIVE.waiting = false;
        refreshLiveBadge();
        vid.play().catch(() => {});
      }
    }
    updateOverlay(true);
  }

  function finishLive(reason) {
    if (LIVE.done) return;
    LIVE.done = true;
    LIVE.running = false;
    if (reason === 'error') toast('检测失败，刷新后查看错误信息', true);
    // 数据已经实时写进来了，重载只为了拿到最终状态（很快）
    window.location.reload();
  }

  /** WS 不可用时的降级：轮询任务 + 定期重拉 frames/detections */
  function pollFallback(taskId) {
    let last = -1;
    const timer = setInterval(async () => {
      try {
        const t = await api(`/detect-tasks/${taskId}`);
        if (!LIVE.wsOk) badge.textContent = `已处理 ${t.frames_processed ?? 0} 帧（轮询刷新中）`;
        // 关键：/frames + /detections 是数据库已 commit 的快照，WS 可能已经领先
        // 若干帧（DB 每 50 帧才 commit）。这里必须**合并**，不能整体覆盖/清空，
        // 否则 WS 新帧被清掉，画面上会间歇性缺框。
        if ((t.frames_processed ?? 0) !== last) {
          last = t.frames_processed;
          const all = await api(`/detect-tasks/${taskId}/frames`);
          const dets = await api(`/detect-tasks/${taskId}/detections`);
          const byIndex = new Map(frames.map((f) => [f.frame_index, f]));
          for (const f of all) byIndex.set(f.frame_index, f);
          frames.length = 0;
          frames.push(...[...byIndex.values()].sort((a, b) => a.frame_index - b.frame_index));
          const dbBoxes = new Map();
          for (const d of dets) {
            if (!dbBoxes.has(d.frame_index)) dbBoxes.set(d.frame_index, []);
            dbBoxes.get(d.frame_index).push(d);
          }
          // 已有 WS 框的帧保留 WS 版本；只在缺失时补 DB 版本。
          for (const [idx, bs] of dbBoxes) {
            if (!boxesByFrame.has(idx)) boxesByFrame.set(idx, bs);
          }
          renderChips();
        }
        if (['succeeded', 'failed', 'timeout', 'cancelled'].includes(t.status)) {
          clearInterval(timer);
          finishLive(t.status === 'failed' ? 'error' : 'ok');
        }
      } catch {
        clearInterval(timer);
      }
      updateBufferBar();
      updateOverlay(true);
    }, 2000);
  }

  function startLive(taskId) {
    LIVE.running = true;
    LIVE.processed = frames.length;
    refreshLiveBadge();

    // 保底刷新：不依赖 WebSocket。每 2 秒拉一次 frames/detections，
    // 保证"新处理的帧/框"一定会出现（WS 只是让它更即时）。
    pollFallback(taskId);

    let fellBack = false;
    const fallback = () => {
      LIVE.wsOk = false;
      if (!fellBack && !LIVE.done) {
        fellBack = true;
        console.warn('[live] WebSocket 不可用，继续用轮询');
      }
    };

    try {
      const wsUrl = `${API_BASE.replace(/^http/, 'ws')}/api/ws/tasks/${taskId}?token=${encodeURIComponent(AUTH.token)}`;
      const ws = new WebSocket(wsUrl);
      let gotFrame = false;
      const watchdog = setTimeout(() => {
        if (!gotFrame && !LIVE.done) {
          console.warn('[live] 8 秒内没有收到任何帧，降级为轮询');
          fallback();
        }
      }, 8000);
      ws.onopen = () => { LIVE.wsOk = true; console.info('[live] WebSocket 已连接', wsUrl); };
      ws.onmessage = (ev) => {
        let m;
        try { m = JSON.parse(ev.data); } catch { return; }
        if (m.type === 'ping') return;
        if (m.type === 'started') {
          if (m.total) { LIVE.total = m.total; refreshLiveBadge(); }
          return;
        }
        if (m.type === 'frame') {
          if (!gotFrame) { gotFrame = true; clearTimeout(watchdog); }
          onLiveFrame(m);
          return;
        }
        if (m.type === 'done' || m.type === 'error') {
          finishLive(m.type === 'error' ? 'error' : 'ok');
        }
      };
      ws.onerror = fallback;
      ws.onclose = () => { if (!LIVE.done) fallback(); };
    } catch {
      fallback();
    }
  }

  if (task.status === 'pending' || task.status === 'running') {
    startLive(task.id);
  }
})();
