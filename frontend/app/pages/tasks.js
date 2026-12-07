/* 业务界面 1：检测任务列表（查询 / 分页 / 批量删除 / 右键全选） */
(async function () {
  await requireAuth();
  mountTopbar('tasks');

  const box = $('#tasksBox');
  const state = { page: 1, pageSize: 20, total: 0, items: [], selected: new Set() };

  /* ---------------------------------------------------------------- 工具 */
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

  function buildUrl() {
    const f = readFilters();
    const p = new URLSearchParams({ page: state.page, page_size: state.pageSize });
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

  /* ------------------------------------------------------- 页面内确认框
   * 不用 window.confirm：浏览器一旦被勾选"阻止此页面再创建更多对话框"，
   * confirm() 会直接返回 false，代码看起来就是"点了没反应"。 */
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
      function onKey(e) {
        if (e.key === 'Escape') finish(false);
      }
      document.addEventListener('keydown', onKey);
      mask.addEventListener('click', (e) => {
        if (e.target === mask) finish(false);
      });
      mask.querySelector('[data-act="cancel"]').onclick = () => finish(false);
      mask.querySelector('[data-act="ok"]').onclick = () => finish(true);
    });
  }

  /* ---------------------------------------------------------------- 数据 */
  async function load() {
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      const page = await api(buildUrl());
      state.items = page.items || [];
      state.total = page.total || 0;
      const visible = new Set(state.items.map((t) => t.id));
      [...state.selected].forEach((id) => { if (!visible.has(id)) state.selected.delete(id); });
      render();
    } catch (err) {
      box.innerHTML = `<div class="empty">加载失败：${esc(err.message)}</div>`;
    }
  }

  /* ---------------------------------------------------------------- 渲染 */
  function rowHtml(t) {
    const m = t.media || {};
    const res = m.width && m.height ? `${m.width}×${m.height}` : '—';
    const fps = m.fps != null ? `${Number(m.fps).toFixed(1)} fps` : '—';
    const frames = m.total_frames != null ? m.total_frames : '—';
    const dur = m.duration_ms != null ? fmtDuration(m.duration_ms) : '—';
    const mode = `${t.requested_mode}${t.actual_mode && t.actual_mode !== t.requested_mode
      ? ' → ' + t.actual_mode : ''}`;
    const running = t.status === 'running' || t.status === 'pending';
    return `<tr data-id="${t.id}">
      <td><input type="checkbox" class="rowchk" data-id="${t.id}"
           ${state.selected.has(t.id) ? 'checked' : ''} /></td>
      <td class="mono">${t.id}</td>
      <td class="name" title="${esc(m.original_name || '')}">${esc(m.original_name || '(未知媒体)')}</td>
      <td class="mono">${fmtBytes(m.size_bytes)}</td>
      <td class="mono">${res}</td>
      <td class="mono">${fps}</td>
      <td class="mono">${frames}</td>
      <td class="mono">${dur}</td>
      <td class="mono">${mode}</td>
      <td>${statusTag(t.status)}</td>
      <td class="mono">${t.frames_processed}</td>
      <td class="mono">${t.elapsed_ms != null ? t.elapsed_ms + ' ms' : '—'}</td>
      <td class="mono">${fmtTime(t.created_at)}</td>
      <td class="ops">${running
        ? `<span class="muted-small">${t.status === 'pending' ? '排队中' : '执行中'}</span>`
        : `<button class="btn sm" data-retry="${t.id}">重试</button>
           <button class="btn sm danger" data-del="${t.id}">删除</button>`}</td>
    </tr>`;
  }

  function render() {
    if (!state.items.length) {
      box.innerHTML = '<div class="empty">没有符合条件的任务。可以先「＋ 上传素材」跑一次检测，或清空筛选条件。</div>';
      syncBulk();
      return;
    }
    const pages = Math.max(1, Math.ceil(state.total / state.pageSize));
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
      <div class="pager">
        <span class="muted-small">共 ${state.total} 条 · 第 ${state.page}/${pages} 页 · 右键表格可"全选此页"</span>
        <span class="spacer"></span>
        <button class="btn sm" id="btnPrev" ${state.page <= 1 ? 'disabled' : ''}>上一页</button>
        <button class="btn sm" id="btnNext" ${state.page >= pages ? 'disabled' : ''}>下一页</button>
      </div>`;
    bind();
    syncBulk();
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
    // 双击行进入详情（点在复选框/按钮上不算）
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

    const prev = $('#btnPrev');
    const next = $('#btnNext');
    if (prev) prev.onclick = () => { state.page -= 1; load(); };
    if (next) next.onclick = () => { state.page += 1; load(); };
  }

  /* ------------------------------------------------------------ 右键菜单 */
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

    // 点别处 / 滚动 / Esc 关闭
    setTimeout(() => document.addEventListener('mousedown', onAnyMouseDown, true), 0);
    const esc = (e) => { if (e.key === 'Escape') { closeCtxMenu(); document.removeEventListener('keydown', esc); } };
    document.addEventListener('keydown', esc);
    window.addEventListener('scroll', closeCtxMenu, { once: true, passive: true });
  }

  box.addEventListener('contextmenu', (e) => {
    if (!$('#tasksBox .grid')) return;           // 空列表不弹
    if (e.target.closest('button')) return;      // 右键按钮不弹
    e.preventDefault();
    openCtxMenu(e.clientX, e.clientY);
  });

  /* ---------------------------------------------------------------- 删除 */
  async function deleteTasks(ids) {
    if (!ids.length) {
      toast('先勾选要删除的任务', true);
      return;
    }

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
    if (!ok) return;   // 取消：不做任何改动

    try {
      if (ids.length === 1) {
        await api(`/detect-tasks/${ids[0]}?delete_media=true`, { method: 'DELETE' });
        toast(`已删除任务 #${ids[0]}（记录与文件已清理，共享媒体除外）`);
      } else {
        const r = await api('/detect-tasks/bulk-delete', {
          method: 'POST',
          body: { ids, delete_media: true },
        });
        const skipped = (r.skipped || []).length;
        if (!r.deleted && !skipped) {
          toast('没有删除任何任务（可能已不存在或已结束）', true);
          await load();
          return;
        }
        toast(skipped
          ? `已删除 ${r.deleted} 条，跳过 ${skipped} 条（${r.skipped[0].reason}）`
          : `已删除 ${r.deleted} 条（记录与文件已清理，共享媒体除外）`, skipped > 0);
      }
      state.selected.clear();
      syncBulk();
      await load();
    } catch (err) {
      toast(`删除失败：${err.message}${err.code ? '（' + err.code + '）' : ''}`, true);
    }
  }

  /* ---------------------------------------------------------------- 重试 */
  async function retryTask(id) {
    try {
      await api(`/detect-tasks/${id}/retry`, { method: 'POST' });
      toast(`任务 #${id} 已重新排队`);
      await load();
    } catch (err) {
      toast(`重试失败：${err.message}${err.code ? '（' + err.code + '）' : ''}`, true);
    }
  }

  /* ---------------------------------------------------------------- 事件 */
  $('#refreshTasks').onclick = load;
  $('#btnSearch').onclick = () => { state.page = 1; load(); };
  $('#btnReset').onclick = () => {
    $('#fStatus').value = '';
    $('#fMode').value = '';
    $('#fQ').value = '';
    $('#fFrom').value = '';
    $('#fTo').value = '';
    state.page = 1;
    load();
  };
  $('#fQ').onkeydown = (e) => { if (e.key === 'Enter') { state.page = 1; load(); } };
  $('#bulkDelete').onclick = () => deleteTasks([...state.selected]);

  await load();
})();
