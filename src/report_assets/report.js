/* Case Lab report runtime. Every number on the page is computed from DOC; nothing is baked in. */
(() => {
  'use strict';

  const DOC = JSON.parse(document.getElementById('doc').textContent);
  const A = DOC.analysis || {};
  const META = A.meta || {};
  const M = DOC.measure || null;
  const P = DOC.params || {};
  const SEGS = DOC.segments || [];
  const FRAMES = DOC.frames || {};
  const STRIP = DOC.filmstrip || [];
  const REVISED = (DOC.revisions || []).filter((r) => r.status !== 'failed' && r.status !== 'queued');
  const DUR = DOC.stats.duration || (M && M.probe.duration) || (SEGS.length ? SEGS[SEGS.length - 1].end : 0) || 1;

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ESC[c]);
  const list = (v) => (Array.isArray(v) ? v.filter((x) => x !== '' && x != null) : v ? [v] : []);
  const fmt = (t) => {
    t = Math.max(0, Number(t) || 0);
    const m = Math.floor(t / 60);
    return `${String(m).padStart(2, '0')}:${(t - m * 60).toFixed(2).padStart(5, '0')}`;
  };
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const FN_LABEL = { hook: '钩子', setup: '铺垫', build: '递进', twist: '转折', payoff: '兑现', ending: '收尾' };
  const fnOf = (s) => (FN_LABEL[s.narrative_function] ? s.narrative_function : 'setup');
  const PORTRAIT = M ? M.probe.height > M.probe.width : /^(9:16|3:4|4:5|2:3)$/.test(String(META.aspect_ratio || ''));
  const AR = M && M.probe.width ? `${M.probe.width}/${M.probe.height}` : PORTRAIT ? '9/16' : '16/9';
  document.documentElement.style.setProperty('--ar', AR);

  /* ---------------- small renderers ---------------- */
  const chips = (arr, cls = '') => list(arr).map((x) => `<span class="chip ${cls}">${esc(x)}</span>`).join('');
  const ul = (arr) => {
    const items = list(arr);
    return items.length ? `<ul>${items.map((x) => `<li>${val(x)}</li>`).join('')}</ul>` : '<p class="dim">—</p>';
  };
  function val(v) {
    if (v == null || v === '') return '<span class="dim">—</span>';
    if (Array.isArray(v)) return v.map(val).join('、');
    if (typeof v === 'object') {
      return Object.entries(v).map(([k, x]) => `<b>${esc(k)}</b>：${val(x)}`).join('；');
    }
    if (typeof v === 'boolean') return v ? '是' : '否';
    return esc(v);
  }
  const kv = (pairs) => {
    const rows = pairs.filter(([, v]) => list(v).length || (typeof v === 'string' && v));
    if (!rows.length) return '<p class="dim">—</p>';
    return `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${val(v)}</dd>`).join('')}</dl>`;
  };
  const card = (title, body, extra = '', tag = '') =>
    `<div class="panel card ${extra}"><h4>${esc(title)}${tag ? `<span class="tag">${esc(tag)}</span>` : ''}</h4>${body}</div>`;
  const head = (idx, title, sub = '') =>
    `<div class="block-head"><h2><span class="idx">${idx}</span>${esc(title)}</h2>${sub ? `<p class="sub">${esc(sub)}</p>` : ''}</div>`;
  const fnBadge = (s) => `<span class="fn" data-fn="${fnOf(s)}">${esc(FN_LABEL[fnOf(s)])}</span>`;
  const attDots = (n) => {
    n = clamp(Math.round(Number(n) || 0), 0, 5);
    return `<span class="att" title="注意力 ${n}/5">${[1, 2, 3, 4, 5].map((i) => `<i class="${i <= n ? 'on' : ''}"></i>`).join('')}</span>`;
  };
  const toast = (msg) => {
    const el = $('#toast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.hidden = true; }, 1600);
  };

  function verdictOf(s) {
    if (s.motion == null) return null;
    const claim = s.camera_claim;
    if (claim === 'moving' && s.motion < P.static_max_motion && s.seconds >= 0.8)
      return { cls: 'bad', text: '声称运镜 · 实测几乎不动' };
    if (claim === 'static' && s.motion > P.busy_min_motion && s.seconds >= 0.8)
      return { cls: 'hint', text: '声称固定 · 实测偏动' };
    if (claim === 'moving') return { cls: 'ok', text: '运镜 · 实测吻合' };
    if (claim === 'static') return { cls: 'ok', text: '固定 · 实测吻合' };
    return null;
  }
  const MOTION_MAX = (() => {
    if (!M) return 20;
    const v = [...M.motion.values].sort((a, b) => a - b);
    return Math.max(15, v[Math.floor(v.length * 0.98)] || 0);
  })();

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast('已复制到剪贴板');
  }

  /* ---------------- hero ---------------- */
  function renderHero() {
    const S = DOC.stats;
    const sum = A.summary || {};
    const vm = A.viral_mechanics || {};
    const probe = M ? M.probe : null;
    const metaChips = [
      probe ? `<span class="chip"><b>${probe.width}×${probe.height}</b></span>` : META.resolution ? `<span class="chip"><b>${esc(META.resolution)}</b></span>` : '',
      `<span class="chip"><b>${esc(probe ? probe.aspect : META.aspect_ratio || '?')}</b></span>`,
      probe ? `<span class="chip">${probe.fps} fps</span>` : '',
      META.primary_format ? `<span class="chip accent">${esc(META.primary_format)}</span>` : '',
      META.pace ? `<span class="chip">节奏 ${esc(META.pace)}</span>` : '',
      probe ? `<span class="chip">${probe.has_audio ? '有声 · ' + esc(probe.audio_codec) : '无声'}</span>` : '',
      DOC.video.name ? `<span class="chip dim" title="${esc(DOC.video.src)}">${esc(DOC.video.name)}${DOC.video.proxy ? ' · 720p 代理播放' : ''}</span>` : '',
      REVISED.length ? `<button type="button" class="chip rv-chip" data-rv-hist title="查看修改历史">已修改 ${REVISED.length} 轮 · 最近 ${esc(REVISED[REVISED.length - 1].id)}</button>` : '',
      DOC.analysis_revised ? `<span class="chip rv-mark">分析 ${esc(DOC.analysis_revised)} 已修改</span>` : '',
    ].join('');
    const stat = (k, v, unit = '', h = '') =>
      `<div class="stat"><div class="k">${esc(k)}</div><div class="v">${v ?? '—'}${v != null && unit ? `<small>${unit}</small>` : ''}</div>${h ? `<div class="h">${esc(h)}</div>` : ''}</div>`;
    const sync = S.sync_rate != null ? Math.round(S.sync_rate * 100) : null;
    const stats = M
      ? [
          stat('片长', S.duration.toFixed(2), 's'),
          stat('实测镜头', S.shots, '镜', `分析节拍 ${S.beats}`),
          stat('平均镜长', S.avg_shot, 's', `${S.min_shot}s – ${S.max_shot}s`),
          stat('每分钟切', S.cuts_per_min, '次'),
          stat('画面运动', S.motion_avg, '', '帧间差均值'),
          stat('音画卡点', sync, sync != null ? '%' : '', `起音点 ${S.onsets} 个 · 估算`),
        ].join('')
      : [stat('片长', S.duration ? S.duration.toFixed(2) : null, 's'), stat('估计镜头', S.shots, '镜'), stat('分析节拍', S.beats, '段')].join('');
    $('#sec-hero').innerHTML = `
      <div>
        <div class="hero-kicker">${esc(DOC.case_id)} · 视频案例拆解</div>
        <h1>${esc(DOC.title)}<button type="button" class="btn ghost rv-entry rv-inline" data-rv="analysis" title="对分析部分提修改意见">提修改</button></h1>
        ${sum.one_sentence ? `<p class="quote">${esc(sum.one_sentence)}</p>` : ''}
        <div class="meta-row">${metaChips}</div>
      </div>
      <div class="hero-side">
        <div class="stat-grid">${stats}</div>
        <div class="hero-note"><b>钩子</b>　${esc(vm.hook_type || '—')}${(A.rhythm_structure || {}).hook_window ? `<br><b>钩子窗口</b>　${esc(A.rhythm_structure.hook_window)}` : ''}${sum.core_appeal ? `<br><b>核心吸引力</b>　${esc(sum.core_appeal)}` : ''}</div>
        ${!M ? `<div class="hero-note dim">${DOC.measure_error ? '实测失败：' + esc(DOC.measure_error) : '未关联原视频：实测轨道与对账已跳过。用 <code>--video</code> 指定后重新生成。'}</div>` : ''}
      </div>`;
  }

  /* ---------------- player ---------------- */
  const video = $('#player');
  const wrap = $('#playerWrap');
  let curIdx = -1;
  let loopOn = false;
  let rafId = 0;

  function initPlayer() {
    $('#sec-monitor .monitor').classList.toggle('portrait', PORTRAIT);
    $('#tcTotal').textContent = fmt(DUR);
    if (DOC.video.src) {
      video.src = DOC.video.src;
    } else {
      wrap.classList.add('empty');
    }
    video.addEventListener('error', () => wrap.classList.add('empty'));
    video.addEventListener('loadedmetadata', () => {
      wrap.classList.remove('empty');
      if (Math.abs(video.duration - DUR) > 0.6) toast(`视频时长 ${video.duration.toFixed(2)}s 与报告 ${DUR.toFixed(2)}s 不一致`);
    });
    $('#pickVideo').addEventListener('change', (e) => {
      const f = e.target.files[0];
      if (f) { video.src = URL.createObjectURL(f); }
    });
    video.addEventListener('play', () => { $('#btnPlay').textContent = '❚❚'; tick(); });
    video.addEventListener('pause', () => { $('#btnPlay').textContent = '▶'; cancelAnimationFrame(rafId); sync(); });
    video.addEventListener('seeked', sync);
    video.addEventListener('timeupdate', () => { if (video.paused) sync(); });
    $('#btnPlay').addEventListener('click', togglePlay);
    $('#rate').addEventListener('change', (e) => { video.playbackRate = Number(e.target.value); });
    $('#btnLoop').addEventListener('click', toggleLoop);
    $('#btnPip').addEventListener('click', togglePip);
  }
  function togglePlay() {
    if (wrap.classList.contains('empty')) return toast('先选择本地视频');
    video.paused ? video.play() : video.pause();
  }
  function toggleLoop() {
    loopOn = !loopOn;
    $('#btnLoop').classList.toggle('on', loopOn);
    toast(loopOn ? '循环当前节拍' : '已关闭循环');
    drawOverlay();
  }
  async function togglePip() {
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture();
      else await video.requestPictureInPicture();
    } catch { toast('当前浏览器不支持画中画'); }
  }
  function tick() {
    sync();
    if (!video.paused) rafId = requestAnimationFrame(tick);
  }
  function seek(t, play = false) {
    t = clamp(t, 0, DUR);
    if (!wrap.classList.contains('empty')) {
      video.currentTime = t;
      if (play) video.play();
    }
    syncAt(t);
  }
  function beatAt(t) {
    let lo = 0, hi = SEGS.length - 1, ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (SEGS[mid].start <= t + 1e-3) { ans = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return ans;
  }
  function sync() { syncAt(video.currentTime || 0); }
  function syncAt(t) {
    if (loopOn && curIdx >= 0 && !video.paused) {
      const s = SEGS[curIdx];
      if (t >= s.end - 0.03 || t < s.start - 0.1) { video.currentTime = s.start; t = s.start; }
    }
    $('#tcNow').textContent = fmt(t);
    const idx = beatAt(t);
    if (idx !== curIdx) setBeat(idx);
    if (curIdx >= 0) {
      const s = SEGS[curIdx];
      const bar = $('#inspProg');
      if (bar) bar.style.width = `${clamp((t - s.start) / Math.max(0.01, s.seconds) * 100, 0, 100)}%`;
    }
    playheadT = t;
    drawOverlay();
  }
  function setBeat(idx) {
    curIdx = idx;
    renderInspector();
    $$('.beat-row').forEach((r) => r.classList.toggle('on', r.dataset.idx === String(idx)));
    $$('#tracksCanvas .beat').forEach((r) => r.classList.toggle('on', r.dataset.idx === String(idx)));
  }
  function stepBeat(d) {
    if (!SEGS.length) return;
    const i = clamp((curIdx < 0 ? 0 : curIdx) + d, 0, SEGS.length - 1);
    seek(SEGS[i].start + 0.001);
  }

  /* ---------------- inspector ---------------- */
  function renderInspector() {
    const el = $('#inspector');
    el.classList.add('panel');
    const s = SEGS[curIdx];
    if (!s) {
      el.innerHTML = `<p class="dim">${SEGS.length ? '播放或点击轨道查看节拍' : 'analysis.json 没有 timeline'}</p>`;
      return;
    }
    const v = verdictOf(s);
    el.innerHTML = `
      <div class="insp-top">
        <div><div class="insp-id">${esc(s.id)}</div><div class="insp-time">${fmt(s.start)} → ${fmt(s.end)} · ${s.seconds.toFixed(2)}s</div></div>
        <div style="text-align:right">${fnBadge(s)}<div style="margin-top:6px">${attDots(s.attention_level)}</div></div>
      </div>
      <div class="insp-progress"><i id="inspProg"></i></div>
      <p class="insp-event">${esc(s.visual_event)}</p>
      <dl class="insp-dl">
        ${s.subject_action ? `<dt>动作</dt><dd>${esc(s.subject_action)}</dd>` : ''}
        ${s.camera_action ? `<dt>运镜</dt><dd>${esc(s.camera_action)}${v ? ` <span class="verdict ${v.cls}">${v.text}</span>` : ''}</dd>` : ''}
        ${s.motion != null ? `<dt>实测</dt><dd class="num">运动 ${s.motion} · 响度 ${s.loudness ?? '—'} dB${s.cuts_inside ? ` · 内含 ${s.cuts_inside} 个切点` : ''}</dd>` : ''}
        ${s.audio_event ? `<dt>声音</dt><dd>${esc(s.audio_event)}</dd>` : ''}
        ${s.lighting_description ? `<dt>光线</dt><dd>${esc(s.lighting_description)}</dd>` : ''}
        ${s.transition_detail ? `<dt>转场</dt><dd>${esc(s.transition_detail)}</dd>` : ''}
      </dl>
      <div class="insp-nav">
        <button class="btn" data-step="-1">← 上一拍</button>
        <button class="btn" data-replay>⟲ 重播此拍</button>
        <button class="btn" data-step="1">下一拍 →</button>
      </div>`;
    el.querySelectorAll('[data-step]').forEach((b) => b.addEventListener('click', () => stepBeat(Number(b.dataset.step))));
    el.querySelector('[data-replay]').addEventListener('click', () => seek(s.start + 0.001, true));
  }

  /* ---------------- tracks ---------------- */
  const canvas = $('#tracksCanvas');
  let geo = null;
  let playheadT = 0;
  let hoverT = null;

  function lanes() {
    const L = [{ key: 'axis', h: 18 }];
    if (list(A.rhythm_structure?.peak_moments).length) L.push({ key: 'peaks', h: 16, label: '峰值' });
    if (M) L.push({ key: 'shots', h: 22, label: '实测镜头' });
    L.push({ key: 'beats', h: 26, label: '分析节拍' });
    L.push({ key: 'att', h: 38, label: '注意力' });
    if (M && M.motion.values.length) L.push({ key: 'motion', h: 42, label: '画面运动' });
    if (M && M.audio.values.length) L.push({ key: 'audio', h: 42, label: '音频响度' });
    if (M && M.brightness.values.length) L.push({ key: 'bright', h: 24, label: '亮度' });
    return L;
  }

  function renderTracks() {
    const legend = [
      M ? '<span><i style="background:var(--ink-2)"></i>场景检测切点</span><span><i style="background:var(--good)"></i>卡在起音点上的切点</span>' : '',
      ...Object.keys(FN_LABEL).filter((k) => SEGS.some((s) => fnOf(s) === k)).map((k) => `<span><i style="background:var(--fn-${k})"></i>${FN_LABEL[k]}</span>`),
      M ? '<span><i style="background:var(--track-motion)"></i>运动</span><span><i style="background:var(--track-audio)"></i>响度 / 起音</span>' : '',
    ].join('');
    $('#tracksLegend').innerHTML = legend;
    $('#tracks').classList.add('panel');
    drawTracks();
    new ResizeObserver(() => drawTracks()).observe(canvas);

    let dragging = false;
    const tAt = (e) => {
      const r = canvas.getBoundingClientRect();
      return clamp(((e.clientX - r.left) - geo.x0) / (geo.x1 - geo.x0) * DUR, 0, DUR);
    };
    canvas.addEventListener('pointerdown', (e) => {
      const peak = e.target.closest('[data-peak]');
      if (peak) return seek(Number(peak.dataset.peak));
      dragging = true;
      canvas.setPointerCapture(e.pointerId);
      seek(tAt(e));
    });
    canvas.addEventListener('pointermove', (e) => {
      hoverT = tAt(e);
      if (dragging) seek(hoverT);
      showTip(e, hoverT);
      drawOverlay();
    });
    canvas.addEventListener('pointerup', () => { dragging = false; });
    canvas.addEventListener('pointerleave', () => { hoverT = null; $('#scrubTip').hidden = true; drawOverlay(); });
  }

  function areaPath(values, hz, x, yOf, base) {
    if (!values.length) return '';
    const n = values.length;
    const px = Math.max(1, Math.floor(geo.x1 - geo.x0));
    const step = Math.max(1, Math.floor(n / px));
    let d = `M${x(0).toFixed(1)},${base}`;
    for (let i = 0; i < n; i += step) {
      let v = values[i];
      for (let j = i + 1; j < Math.min(n, i + step); j++) v = Math.max(v, values[j]);
      d += `L${x(i / hz).toFixed(1)},${yOf(v).toFixed(1)}`;
    }
    d += `L${x((n - 1) / hz).toFixed(1)},${base}Z`;
    return d;
  }
  function linePath(values, hz, x, yOf) {
    const n = values.length;
    const step = Math.max(1, Math.floor(n / Math.max(1, geo.x1 - geo.x0)));
    let d = '';
    for (let i = 0; i < n; i += step) d += `${d ? 'L' : 'M'}${x(i / hz).toFixed(1)},${yOf(values[i]).toFixed(1)}`;
    return d;
  }

  function drawTracks() {
    const W = canvas.clientWidth || 800;
    const LS = lanes();
    const gap = 6;
    const x0 = 72, x1 = W - 6;
    const x = (t) => x0 + (t / DUR) * (x1 - x0);
    let y = 0;
    LS.forEach((l) => { l.y = y; y += l.h + gap; });
    const H = y;
    geo = { W, H, x0, x1, x, lanes: LS };
    const out = [];
    const lane = (k) => LS.find((l) => l.key === k);

    // ticks
    const ax = lane('axis');
    const rough = DUR / 6;
    const steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
    const st = steps.find((s) => s >= rough) || 600;
    const ticks = [];
    for (let t = 0; t < DUR - st * 0.4; t += st) ticks.push(t);
    ticks.push(DUR);
    ticks.forEach((t, i) => {
      const last = i === ticks.length - 1;
      out.push(`<line class="grid" x1="${x(t)}" x2="${x(t)}" y1="${ax.h - 4}" y2="${H}"/>`);
      out.push(`<text class="axis" x="${x(t) + (last ? -3 : 3)}" y="${ax.h - 7}" text-anchor="${last ? 'end' : 'start'}">${last ? fmt(t) : fmt(t).replace(/\.\d+$/, '')}</text>`);
    });
    LS.forEach((l) => {
      if (!l.label) return;
      out.push(`<rect class="lane" x="${x0}" y="${l.y}" width="${x1 - x0}" height="${l.h}" rx="3"/>`);
      out.push(`<text class="lbl" x="0" y="${l.y + l.h / 2 + 4}">${l.label}</text>`);
    });

    const pk = lane('peaks');
    if (pk) {
      list(A.rhythm_structure.peak_moments).forEach((p) => {
        const t = Number(p.time) || 0, cx = x(t), cy = pk.y + pk.h / 2;
        out.push(`<path class="peak" data-peak="${t}" d="M${cx},${cy - 6}L${cx + 6},${cy}L${cx},${cy + 6}L${cx - 6},${cy}Z"><title>${esc(fmt(t))} ${esc(p.reason)}</title></path>`);
      });
    }

    const sh = lane('shots');
    if (sh) {
      const hits = new Set((M.sync.hits || []).map(String));
      M.shots.forEach((s, i) => {
        out.push(`<rect class="shot ${i % 2 ? 'alt' : ''}" x="${x(s.start)}" y="${sh.y}" width="${Math.max(1, x(s.end) - x(s.start))}" height="${sh.h}" rx="2"><title>${s.id} ${fmt(s.start)}–${fmt(s.end)} · ${s.seconds}s · 运动 ${s.motion ?? '—'}</title></rect>`);
        if (i > 0) out.push(`<line class="cut ${hits.has(String(s.start)) ? 'sync' : ''}" x1="${x(s.start)}" x2="${x(s.start)}" y1="${sh.y - 2}" y2="${sh.y + sh.h + 2}"/>`);
      });
    }

    const bt = lane('beats');
    SEGS.forEach((s, i) => {
      const w = Math.max(1, x(s.end) - x(s.start));
      out.push(`<rect class="beat ${i === curIdx ? 'on' : ''}" data-idx="${i}" x="${x(s.start) + 0.5}" y="${bt.y}" width="${w - 1}" height="${bt.h}" rx="3" fill="var(--fn-${fnOf(s)})"><title>${esc(s.id)} ${esc(FN_LABEL[fnOf(s)])} · ${esc(s.visual_event)}</title></rect>`);
      if (w > 28) out.push(`<text class="beat-t" x="${x(s.start) + 5}" y="${bt.y + bt.h / 2 + 4}">${esc(s.id)}</text>`);
    });

    const at = lane('att');
    if (SEGS.length) {
      const yOf = (v) => at.y + at.h - 3 - (clamp(Number(v) || 0, 0, 5) / 5) * (at.h - 6);
      let d = `M${x(SEGS[0].start)},${at.y + at.h}`;
      SEGS.forEach((s) => { d += `L${x(s.start)},${yOf(s.attention_level)}L${x(s.end)},${yOf(s.attention_level)}`; });
      d += `L${x(SEGS[SEGS.length - 1].end)},${at.y + at.h}Z`;
      out.push(`<path class="curve-att" d="${d}"/>`);
    }

    const mo = lane('motion');
    if (mo) {
      const yOf = (v) => mo.y + mo.h - (clamp(v, 0, MOTION_MAX) / MOTION_MAX) * (mo.h - 3);
      out.push(`<path class="curve-motion" d="${areaPath(M.motion.values, M.motion.hz, x, yOf, mo.y + mo.h)}"/>`);
      const sy = yOf(P.static_max_motion);
      out.push(`<line class="grid" x1="${x0}" x2="${x1}" y1="${sy}" y2="${sy}" stroke-dasharray="2 3"><title>静止阈值 ${P.static_max_motion}</title></line>`);
    }

    const au = lane('audio');
    if (au) {
      const yOf = (v) => au.y + au.h - (clamp((v + 60) / 60, 0, 1)) * (au.h - 3);
      out.push(`<path class="curve-audio" d="${areaPath(M.audio.values, M.audio.hz, x, yOf, au.y + au.h)}"/>`);
      (M.onsets || []).forEach((t) => out.push(`<line class="onset" x1="${x(t)}" x2="${x(t)}" y1="${au.y}" y2="${au.y + 6}"/>`));
    }

    const br = lane('bright');
    if (br) {
      const yOf = (v) => br.y + br.h - (clamp(v, 0, 255) / 255) * (br.h - 2);
      out.push(`<path class="curve-bright" d="${linePath(M.brightness.values, M.brightness.hz, x, yOf)}"/>`);
    }

    canvas.innerHTML = `<svg viewBox="0 0 ${W} ${H}" height="${H}">${out.join('')}<g id="overlay"></g></svg>`;
    drawOverlay();
  }

  function drawOverlay() {
    const g = $('#overlay');
    if (!g || !geo) return;
    const { x, H } = geo;
    let s = '';
    if (loopOn && SEGS[curIdx]) {
      const b = SEGS[curIdx];
      s += `<rect class="loop" x="${x(b.start)}" y="14" width="${x(b.end) - x(b.start)}" height="${H - 14}"/>`;
    }
    if (hoverT != null) s += `<line class="hoverline" x1="${x(hoverT)}" x2="${x(hoverT)}" y1="0" y2="${H}"/>`;
    s += `<line class="playhead" x1="${x(playheadT)}" x2="${x(playheadT)}" y1="0" y2="${H}"/>`;
    s += `<circle cx="${x(playheadT)}" cy="3" r="4" fill="var(--accent)"/>`;
    g.innerHTML = s;
  }

  function nearestStrip(t) {
    if (!STRIP.length) return null;
    let best = STRIP[0];
    for (const f of STRIP) if (Math.abs(f.t - t) < Math.abs(best.t - t)) best = f;
    return best;
  }
  function showTip(e, t) {
    const tip = $('#scrubTip');
    const f = nearestStrip(t);
    const idx = beatAt(t);
    const s = SEGS[idx];
    const at = (track) => (track && track.values.length ? track.values[clamp(Math.round(t * track.hz), 0, track.values.length - 1)] : null);
    tip.innerHTML = `
      ${f ? `<img src="${f.src}" alt="">` : ''}
      <div class="tt">${fmt(t)}${s ? ` · ${esc(s.id)}` : ''}</div>
      ${s ? `<div class="row"><span>${esc(FN_LABEL[fnOf(s)])}</span><b>注意力 ${esc(s.attention_level ?? '—')}</b></div>` : ''}
      ${M ? `<div class="row"><span>运动</span><b>${at(M.motion) ?? '—'}</b></div><div class="row"><span>响度</span><b>${at(M.audio) ?? '—'} dB</b></div>` : ''}`;
    tip.hidden = false;
    const r = $('#tracks').getBoundingClientRect();
    const left = clamp(e.clientX - r.left + 14, 8, r.width - 200);
    tip.style.left = `${left}px`;
    tip.style.top = `${Math.max(8, e.clientY - r.top - tip.offsetHeight - 12)}px`;
  }

  /* ---------------- beats table ---------------- */
  let view = 'list';
  let fnFilter = 'all';
  let query = '';
  let lbItems = [];
  let lbIdx = 0;

  function renderBeatFilters() {
    const counts = {};
    SEGS.forEach((s) => { counts[fnOf(s)] = (counts[fnOf(s)] || 0) + 1; });
    const btn = (k, label, n) => `<button data-fn="${k}" class="${fnFilter === k ? 'on' : ''}">${esc(label)}<span class="n">${n}</span></button>`;
    $('#fnFilter').innerHTML = btn('all', '全部', SEGS.length)
      + Object.keys(FN_LABEL).filter((k) => counts[k]).map((k) => btn(k, FN_LABEL[k], counts[k])).join('');
    $$('#fnFilter button').forEach((b) => b.addEventListener('click', () => { fnFilter = b.dataset.fn; renderBeatFilters(); renderBeats(); }));
  }
  const hl = (text) => {
    const e = esc(text);
    if (!query) return e;
    const q = esc(query).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return e.replace(new RegExp(q, 'gi'), (m) => `<mark>${m}</mark>`);
  };
  function renderBeats() {
    const box = $('#beats');
    box.className = `beats ${view}`;
    const q = query.toLowerCase();
    const rows = SEGS.map((s, i) => ({ s, i })).filter(({ s }) => {
      if (fnFilter !== 'all' && fnOf(s) !== fnFilter) return false;
      if (!q) return true;
      return [s.id, s.visual_event, s.subject_action, s.camera_action, s.audio_event, s.subject_description, s.environment_description]
        .some((v) => String(v || '').toLowerCase().includes(q));
    });
    lbItems = [];
    if (!rows.length) { box.innerHTML = '<div class="empty-note">没有匹配的节拍</div>'; return; }
    box.innerHTML = rows.map(({ s, i }) => {
      const fr = FRAMES[s.id] || {};
      const thumb = (tag, label) => {
        if (!fr[tag]) return tag === 'a' ? '<div class="none">无帧</div>' : '';
        lbItems.push({ src: fr[tag], cap: `${s.id}${tag} · ${label} · ${s.visual_event || ''}` });
        return `<figure data-lb="${lbItems.length - 1}"><img loading="lazy" src="${fr[tag]}" alt=""><figcaption>${s.id}${tag}</figcaption></figure>`;
      };
      const v = verdictOf(s);
      const pct = s.motion != null ? clamp(s.motion / MOTION_MAX * 100, 2, 100) : 0;
      return `
      <article class="beat-row ${i === curIdx ? 'on' : ''}" data-idx="${i}" id="${esc(s.id)}">
        <div class="thumbs ${PORTRAIT ? 'portrait' : ''}">${thumb('a', '起')}${thumb('b', '收')}</div>
        <div class="beat-meta">
          <span class="bid">${esc(s.id)}</span>
          <span class="bt">${fmt(s.start)}<br>${s.seconds.toFixed(2)}s</span>
          <span>${fnBadge(s)}</span>
          ${attDots(s.attention_level)}
        </div>
        <div class="beat-main">
          <p class="ev">${hl(s.visual_event)}</p>
          <p class="act">${hl(s.subject_action)}</p>
        </div>
        <div class="beat-col cam">
          <h5>运镜</h5>
          ${s.motion != null ? `<div class="motion-meter"><span class="bar"><i style="width:${pct}%"></i></span><span class="num">${s.motion}</span>${v ? `<span class="verdict ${v.cls}">${v.text}</span>` : ''}</div>` : ''}
          <p>${hl(s.camera_action)}</p>
        </div>
        <div class="beat-col">
          <h5>声音</h5><p>${hl(s.audio_event || '—')}</p>
          ${s.transition_type ? `<h5>转场</h5><p>${esc(s.transition_type)}</p>` : ''}
        </div>
      </article>`;
    }).join('');
    $$('.beat-row', box).forEach((r) => r.addEventListener('click', (e) => {
      const fig = e.target.closest('[data-lb]');
      if (fig) return openLb(Number(fig.dataset.lb));
      seek(SEGS[Number(r.dataset.idx)].start + 0.001);
      $('#sec-monitor').scrollIntoView({ block: 'start' });
    }));
  }
  function initBeats() {
    renderBeatFilters();
    renderBeats();
    $('#search').addEventListener('input', (e) => { query = e.target.value.trim(); renderBeats(); });
    $$('#viewToggle button').forEach((b) => b.addEventListener('click', () => {
      view = b.dataset.view;
      $$('#viewToggle button').forEach((x) => x.classList.toggle('on', x === b));
      renderBeats();
    }));
  }

  /* ---------------- lightbox ---------------- */
  function openLb(i) {
    if (!lbItems.length) return;
    lbIdx = (i + lbItems.length) % lbItems.length;
    $('#lbImg').src = lbItems[lbIdx].src;
    $('#lbCap').textContent = lbItems[lbIdx].cap;
    $('#lightbox').hidden = false;
  }
  const closeLb = () => { $('#lightbox').hidden = true; };
  $('#lbClose').addEventListener('click', closeLb);
  $('#lbPrev').addEventListener('click', () => openLb(lbIdx - 1));
  $('#lbNext').addEventListener('click', () => openLb(lbIdx + 1));
  $('#lightbox').addEventListener('click', (e) => { if (e.target.id === 'lightbox') closeLb(); });

  /* ---------------- analysis sections ---------------- */
  function renderWhy() {
    const E = A.emotion_and_psychology || {};
    const V = A.viral_mechanics || {};
    const S = A.summary || {};
    $('#sec-why').innerHTML = head('03', '为什么抓人', '模型判断 · 机制层') + `
      <div class="grid c3">
        ${card('核心吸引力', `<p class="big">${esc(S.core_appeal || '—')}</p>${S.likely_intent ? `<p class="dim">意图：${esc(S.likely_intent)}</p>` : ''}`, 'feature', 'appeal')}
        ${card('情绪', kv([['主导情绪', E.dominant_emotion], ['情绪曲线', E.emotion_curve]]), '', 'emotion')}
        ${card('钩子', kv([['类型', V.hook_type], ['窗口', A.rhythm_structure?.hook_window]]), '', 'hook')}
      </div>
      <div class="grid c4" style="margin-top:14px">
        ${card('观众为什么停下', ul(E.viewer_pull_factors), '', 'pull')}
        ${card('为什么看完', ul(V.retention_drivers), '', 'retention')}
        ${card('为什么转发', ul(V.shareability_drivers), '', 'share')}
        ${card('为什么复看', ul(V.repeat_watch_drivers), '', 'repeat')}
      </div>
      ${list(E.why_it_feels_premium).length ? `<div class="grid" style="margin-top:14px">${card('高级感从哪来', ul(E.why_it_feels_premium), '', 'premium')}</div>` : ''}`;
  }

  function renderVisual() {
    const VL = A.visual_language || {};
    const pal = M && M.palette && M.palette.length
      ? `<div class="palette">${M.palette.map((c) => `<div style="background:${esc(c.hex)};flex:${c.pct}" title="${esc(c.hex)} · ${Math.round(c.pct * 100)}%"><span>${esc(c.hex)}</span></div>`).join('')}</div>`
      : '<p class="dim">无实测色板（需要原视频）</p>';
    const chars = list(A.characters_detected);
    const CHAR_KEYS = {
      brief_description: '简述', distinguishing_features: '辨识特征', state_changes: '状态变化',
      appearance_count: '出场次数', first_seen_at: '首次出现', last_seen_at: '最后出现', role: '角色',
      gender: '性别', age_range: '年龄', outfit: '服装', hairstyle: '发型', makeup: '妆容',
    };
    const charKv = (c) => kv(Object.entries(c).filter(([k]) => !['name', 'id'].includes(k))
      .map(([k, v]) => [CHAR_KEYS[k] || k, /seen_at$/.test(k) && typeof v === 'number' ? `${v}s` : v]));
    $('#sec-visual').innerHTML = head('04', '视觉语言') + `
      <div class="grid c2">
        ${card('色板', `${pal}<p style="margin-top:12px" class="dim">实测（像素聚类）↑　　模型描述 ↓</p><div class="tagset">${chips(VL.palette)}</div>`, '', 'palette')}
        ${card('风格关键词', `<div class="tagset">${chips(VL.style_keywords, 'accent')}</div>${VL.global_style_direction ? `<p style="margin-top:12px">${esc(VL.global_style_direction)}</p>` : ''}`, '', 'style')}
      </div>
      <div class="grid c2" style="margin-top:14px">
        ${card('质感与成像', kv([['真实度', VL.realism_level], ['制作观感', VL.production_look], ['设备感', VL.camera_equipment_feel], ['皮肤', VL.skin_texture], ['质感特效', VL.texture_fx]]), '', 'look')}
        ${card('光线与环境', kv([['光线', VL.lighting], ['环境', VL.environment_traits], ['主体设计', VL.subject_design_traits]]), '', 'light')}
      </div>
      ${chars.length ? `<div class="grid c${Math.min(3, chars.length)}" style="margin-top:14px">${chars.map((c, i) => card(c.name || c.id || `角色 ${i + 1}`, typeof c === 'object' ? charKv(c) : `<p>${esc(c)}</p>`, '', 'character')).join('')}</div>` : ''}`;
  }

  function renderCamera() {
    const C = A.camera_language || {};
    const R = A.rhythm_structure || {};
    const AV = A.audio_visual_sync || {};
    const S = DOC.stats;
    const peaks = list(R.peak_moments);
    const sync = S.sync_rate != null ? Math.round(S.sync_rate * 100) : null;
    $('#sec-camera').innerHTML = head('05', '镜头 · 节奏 · 音画') + `
      <div class="grid c3">
        ${card('镜头语言', kv([['主导运镜', C.dominant_movement], ['景别', C.shot_types], ['运动模式', C.movement_patterns], ['构图', C.framing_traits], ['连续性', C.continuity_strategy || C.movement_continuity]]), '', 'camera')}
        ${card('节奏结构', kv([['模式', R.pattern], ['强度曲线', R.intensity_curve]]) + (peaks.length ? `<h4 style="margin-top:14px">峰值时刻</h4><div class="peaks">${peaks.map((p) => `<div class="peak-item" data-seek="${Number(p.time) || 0}"><span class="tc">${fmt(p.time)}</span><span>${esc(p.reason)}</span></div>`).join('')}</div>` : ''), '', 'rhythm')}
        ${card('音画关系', (M ? `<div style="display:flex;gap:22px;align-items:flex-end;margin-bottom:12px"><div><div class="big-num">${sync ?? '—'}<small>${sync != null ? '%' : ''}</small></div><div class="dim" style="font-size:12px">切点落在起音点 ±${P.sync_tolerance}s</div></div><div><div class="big-num" style="font-size:28px">${S.onsets}</div><div class="dim" style="font-size:12px">起音点（估算）</div></div></div>` : '') + kv([['音乐类型', AV.music_genre], ['节拍对画面', AV.beat_impact_on_visuals], ['人物律动', AV.character_rhythm_sync], ['推荐 BGM', AV.recommended_bgm_reference || AV.recommended_bgm_style], ['BPM', AV.recommended_bpm], ['卡点方案', AV.music_sync_plan]]), '', 'a/v')}
      </div>`;
    $$('#sec-camera [data-seek]').forEach((el) => el.addEventListener('click', () => { seek(Number(el.dataset.seek)); $('#sec-monitor').scrollIntoView(); }));
  }

  function renderTransfer() {
    const T = A.transferable_pattern || {};
    $('#sec-transfer').innerHTML = head('06', '可迁移骨架', '换角色、换题材之后仍然成立的结构') + `
      ${T.abstract_pattern ? `<div class="panel card feature" style="margin-bottom:14px"><h4>抽象骨架<span class="tag">pattern</span></h4><p class="big">${esc(T.abstract_pattern)}</p></div>` : ''}
      <div class="grid c3">
        ${card('必须保留', ul(T.must_keep), 'transfer-col col-keep', 'keep')}
        ${card('可以替换', ul(T.replaceable), 'transfer-col col-swap', 'swap')}
        ${card('不要照抄', ul(T.do_not_copy_literally), 'transfer-col col-no', 'avoid')}
      </div>`;
  }

  function renderSeedance() {
    const S = A.seedance_translation || {};
    const N = A.next_step_assets || {};
    const variants = list(N.variants);
    $('#sec-seedance').innerHTML = head('07', 'Seedance 转译') + `
      <div class="grid c2">
        ${card('推荐生成方式', `<p><span class="chip accent">${esc(S.recommended_mode || '—')}</span>${S.shot_plan_needed != null ? ` <span class="chip">${S.shot_plan_needed ? '需要分镜计划' : '无需分镜计划'}</span>` : ''}</p><p>${esc(S.why || '')}</p><h4 style="margin-top:12px">参考素材</h4>${ul(S.reference_asset_suggestion)}`, '', 'mode')}
        ${card('翻车风险', ul(S.risk_points), 'transfer-col col-no', 'risk')}
      </div>
      ${S.seedance_ready_prompt_template ? `<div class="panel prompt-block" style="margin-top:14px"><div class="prompt-head"><h4>提示词模板（分析阶段）</h4><span class="count">${String(S.seedance_ready_prompt_template).length} 字</span><button class="btn" data-copy-tpl>复制</button></div><pre class="prompt-body">${esc(S.seedance_ready_prompt_template)}</pre></div>` : ''}
      ${variants.length ? `<div class="grid c${Math.min(3, variants.length)}" style="margin-top:14px">${variants.map((v) => card(v.name || '变体', `<p>${esc(v.direction || '')}</p>${kv([['改变', v.what_changes], ['保留', v.what_stays]])}`, '', 'variant')).join('')}</div>` : ''}`;
    const b = $('[data-copy-tpl]');
    if (b) b.addEventListener('click', () => copyText(S.seedance_ready_prompt_template));
  }

  let promptTab = 0;
  const rvLetter = (title) => (/版本\s*([A-Z])/.exec(title || '') || [])[1] || '';
  const rvKind = (title) => (/参考图|人物|角色|首帧|形象/.test(title || '') ? 'image' : /视频|Seedance|I2V|即梦/i.test(title || '') ? 'video' : '');
  const rvBlockTarget = (v, b) => {
    const L = rvLetter(v.title);
    const k = rvKind(b.title);
    return L ? (k ? `${L}.${k}` : L) : 'all';
  };
  function renderPrompts() {
    const PR = DOC.prompts;
    const sec = $('#sec-prompts');
    if (!PR || !PR.versions || !PR.versions.length) {
      sec.innerHTML = head('08', '生成 Prompt') + '<div class="empty-note">这个 case 还没有 prompts.md</div>';
      return;
    }
    const TS = /\[?\d+(?:\.\d+)?\s*[-–~至到]\s*\d+(?:\.\d+)?\s*(?:秒|s|S)\]?/g;
    const fmtBody = (t) => esc(t)
      .replace(/^(\s*)(Shot\s*\d+\s*[|｜:：]|[^\s：:\n\d][^\s：:\n]{0,9}：)/gm, '$1<span class="lead">$2</span>')
      .replace(TS, (m) => `<mark title="违反「禁止时间戳」契约">${m}</mark>`);
    const v = PR.versions[promptTab] || PR.versions[0];
    const vLetter = rvLetter(v.title);
    const full = v.blocks.filter((b) => !b.partial);
    const legacyNote = PR.legacy ? `
      <div class="panel prompt-legacy">这个 case 早于 A/B/C 版本规范，Prompt 从旧文件（${esc(PR.source)}）原样整理：每张卡片都是可直接粘贴的完整文本；
        变体页已自动带上共用的人物参考图 Prompt。标「局部片段」的卡片只是替换段，需要和完整版合并后再用。</div>` : '';
    const directions = PR.directions && PR.directions.length ? `
      <div class="panel prompt-directions"><h4>变体方向 · 只有思路，没有完整 Prompt</h4>
        <ul>${PR.directions.map((d) => `<li><b>${esc(d.title)}</b>${d.text ? ` — ${esc(d.text)}` : ''}</li>`).join('')}</ul>
        <p class="dim">需要的话用 shot_prompt_generator.py 重新生成 prompts.md，会产出完整的 A/B/C 版本。</p></div>` : '';
    sec.innerHTML = head('08', '生成 Prompt', `来自 ${PR.source} · 每段可单独复制粘贴`) + legacyNote + `
      ${PR.intro ? `<div class="panel prompt-intro">${esc(PR.intro)}</div>` : ''}
      <div class="tabs">${PR.versions.map((x, i) => `<button data-tab="${i}" class="${i === promptTab ? 'on' : ''}${x.partial ? ' partial' : ''}"><span class="k">${i + 1}</span>${esc(x.title)}${x.blocks.some((b) => b.revised) ? '<i class="rv-dot" title="有修改"></i>' : ''}</button>`).join('')}</div>
      <div class="prompt-tabbar">
        <span class="dim">${v.source ? `出自 ${esc(v.source)} · ` : ''}${v.updated_at ? `最近更新 ${esc(v.updated_at)} · ` : ''}${v.blocks.length} 段${v.blocks.length - full.length ? `（含 ${v.blocks.length - full.length} 段局部片段）` : ''}</span>
        <button class="btn ghost rv-entry" data-rv="${esc(vLetter || 'all')}">提修改 · ${vLetter ? `${esc(vLetter)} 版` : '全部'}</button>
        ${full.length > 1 ? '<button class="btn ghost" data-copy-all>复制本版全部</button>' : ''}
      </div>
      <div class="prompt-blocks">${v.blocks.map((b, i) => `
        <div class="panel prompt-block${b.partial ? ' partial' : ''}${b.revised ? ' revised' : ''}" data-block="${i}"${b.revised ? ` data-revised="${esc(b.revised)}"` : ''}>
          <div class="prompt-head"><h4>${esc(b.title || '正文')}</h4>${b.partial ? '<span class="badge-partial" title="只替换完整版中的一部分，不能单独使用">局部片段 · 需与完整版合并</span>' : ''}${b.revised ? `<button type="button" class="rv-mark" data-rv-hist="${esc(b.revised)}" title="查看这一轮的修改说明与差异">${esc(b.revised)} 已修改</button>` : ''}<span class="count">${b.updated_at ? `更新于 ${esc(b.updated_at)} · ` : ''}${b.body.length} 字</span>
            <button class="btn ghost rv-entry" data-rv="${esc(rvBlockTarget(v, b))}">提修改</button><button class="btn ghost" data-expand="${i}">展开</button><button class="btn primary" data-copy="${i}">复制</button></div>
          <pre class="prompt-body">${fmtBody(b.body)}</pre>
        </div>`).join('')}</div>${directions}`;
    $$('[data-tab]', sec).forEach((b) => b.addEventListener('click', () => { promptTab = Number(b.dataset.tab); renderPrompts(); }));
    $$('[data-copy]', sec).forEach((b) => b.addEventListener('click', () => copyText(v.blocks[Number(b.dataset.copy)].body)));
    $('[data-copy-all]', sec)?.addEventListener('click', () => copyText(full.map((b) => `【${b.title}】\n${b.body}`).join('\n\n')));
    $$('[data-expand]', sec).forEach((b) => b.addEventListener('click', () => {
      const blk = b.closest('.prompt-block');
      blk.classList.toggle('expanded');
      b.textContent = blk.classList.contains('expanded') ? '收起' : '展开';
    }));
  }

  function renderChecks() {
    const C = DOC.checks || [];
    const n = (s) => C.filter((c) => c.status === s).length;
    const ICON = { pass: '✓', warn: '!', fail: '×', skip: '–' };
    const idxOf = (id) => SEGS.findIndex((s) => s.id === id);
    $('#sec-checks').innerHTML = head('09', '质量对账', '模型声称 vs 代码实测 · 跳过不等于通过') + `
      <div class="panel checks">${C.map((c) => `
        <div class="check ${c.status}">
          <span class="ico">${ICON[c.status]}</span>
          <span class="nm">${esc(c.name)}</span>
          <span class="dt">${esc(c.detail)}${c.refs.length ? `<span class="refs">${c.refs.map((r) => `<button data-ref="${esc(r)}">${esc(r)}</button>`).join('')}</span>` : ''}</span>
        </div>`).join('')}</div>
      <p class="dim" style="font-size:12px;margin-top:10px">阈值：场景切点 ${M ? M.params.scene_threshold : P.scene_threshold} · 静止 &lt; ${P.static_max_motion} · 偏动 &gt; ${P.busy_min_motion} · 起音 +${P.onset_rise_db} dB · 卡点容差 ±${P.sync_tolerance}s。起音点与卡点率是基于响度曲线的估算。</p>`;
    $$('#sec-checks [data-ref]').forEach((b) => b.addEventListener('click', () => {
      const i = idxOf(b.dataset.ref);
      if (i >= 0) { seek(SEGS[i].start + 0.001); $(`#${CSS.escape(b.dataset.ref)}`)?.scrollIntoView({ block: 'center' }); }
    }));
    const pill = $('#checkPill');
    pill.innerHTML = `<b class="ok">${n('pass')}</b> 通过${n('warn') ? ` · <b class="w">${n('warn')}</b> 提示` : ''}${n('fail') ? ` · <b class="f">${n('fail')}</b> 未过` : ''}${n('skip') ? ` · ${n('skip')} 跳过` : ''}`;
    pill.addEventListener('click', () => $('#sec-checks').scrollIntoView());
  }

  function renderFoot() {
    $('#foot').innerHTML = `
      <span>生成于 ${esc(DOC.generated_at)} · ${esc(DOC.case_id)}</span>
      <span>切点、时长、运动、响度、色板由 ffmpeg 实测；节拍、机制与判断来自 analysis.json</span>`;
  }

  /* ---------------- toc / theme / export / keys ---------------- */
  function initToc() {
    const items = [['sec-hero', '概览'], ['sec-monitor', '监看台'], ['sec-beats', '节拍'], ['sec-why', '机制'], ['sec-visual', '视觉'],
      ['sec-camera', '节奏'], ['sec-transfer', '迁移'], ['sec-seedance', 'Seedance'], ['sec-prompts', 'Prompt'], ['sec-checks', '对账']];
    $('#toc').innerHTML = items.map(([id, l]) => `<a href="#${id}" data-id="${id}">${l}</a>`).join('');
    const io = new IntersectionObserver((ents) => {
      ents.forEach((e) => {
        if (e.isIntersecting) $$('#toc a').forEach((a) => a.classList.toggle('on', a.dataset.id === e.target.id));
      });
    }, { rootMargin: '-40% 0px -55% 0px' });
    items.forEach(([id]) => { const el = document.getElementById(id); if (el) io.observe(el); });
  }
  function initTheme() {
    const saved = localStorage.getItem('vca-theme');
    if (saved) document.documentElement.dataset.theme = saved;
    $('#btnTheme').addEventListener('click', toggleTheme);
  }
  function toggleTheme() {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    localStorage.setItem('vca-theme', next);
  }
  function initExport() {
    $('#btnExport').addEventListener('click', () => {
      const { frames, filmstrip, ...rest } = DOC;
      const blob = new Blob([JSON.stringify(rest, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${DOC.case_id}_report.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    });
  }
  function initKeys() {
    $('#btnKeys').addEventListener('click', () => { $('#keys').hidden = false; });
    $('#keys').addEventListener('click', () => { $('#keys').hidden = true; });
    document.addEventListener('keydown', (e) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName);
      if (e.key === 'Escape') {
        closeLb(); $('#keys').hidden = true;
        closeRevise();
        if (typing) document.activeElement.blur();
        return;
      }
      if (typing || e.target.closest?.('#rv, #rvDiff')) return;
      if (!$('#lightbox').hidden) {
        if (e.key === 'ArrowLeft') openLb(lbIdx - 1);
        if (e.key === 'ArrowRight') openLb(lbIdx + 1);
        return;
      }
      const fps = (M && M.probe.fps) || 30;
      const k = e.key;
      const now = video.currentTime || playheadT;
      if (k === ' ') { e.preventDefault(); togglePlay(); }
      else if (k === 'ArrowLeft') { e.preventDefault(); stepBeat(-1); }
      else if (k === 'ArrowRight') { e.preventDefault(); stepBeat(1); }
      else if (k === 'j' || k === 'J') seek(now - 1);
      else if (k === 'l' || k === 'L') seek(now + 1);
      else if (k === ',') { video.pause(); seek(now - 1 / fps); }
      else if (k === '.') { video.pause(); seek(now + 1 / fps); }
      else if (k === 'r' || k === 'R') toggleLoop();
      else if (k === 'p' || k === 'P') togglePip();
      else if (k === 't' || k === 'T') toggleTheme();
      else if (k === '/') { e.preventDefault(); $('#search').focus(); }
      else if (k === '?') $('#keys').hidden = false;
      else if (/^[1-9]$/.test(k) && DOC.prompts && DOC.prompts.versions[Number(k) - 1]) { promptTab = Number(k) - 1; renderPrompts(); }
    });
  }

  /* ---------------- boot ---------------- */
  /* ---------------- revise: feedback → automatic second pass (only when served by src/server.py) ---------------- */
  const RV = { on: false, tab: 'new', sel: new Set(), files: [], job: null, revs: null, timer: 0, ticker: 0, opener: null, seq: 0, busy: false, showDetail: false };
  const RV_CASE = encodeURIComponent(DOC.case_id);
  const RV_KEY = `vca-rv:${DOC.case_id}`;
  const RV_MAX = { image: 20 * 1024 * 1024, video: 300 * 1024 * 1024 };
  const RV_TEXT_MAX = 4000;
  const RV_STATUS = { queued: '排队中', running: '修改中', analyzing: '处理中', agent_running: '修改中', done: '完成', failed: '失败' };
  const RV_STAGE = { pending: '等待', running: '进行中', done: '完成', failed: '失败', skipped: '跳过' };
  const RV_CLI = { agy: 'Gemini', gemini: 'Gemini', codex: 'Codex', claude: 'Claude' };
  const RV_KIND_LABEL = { image: '人物图', video: '视频' };
  const rvFileKind = (name) => (/\.(jpe?g|png|webp)$/i.test(name) ? 'image' : /\.(mp4|mov|webm)$/i.test(name) ? 'video' : '');
  const rvLabel = (t) => (t === 'all' ? '全部' : t === 'analysis' ? '分析'
    : String(t).replace(/^([A-Z])(?:\.(image|video))?$/, (_, L, k) => (k ? `${L} · ${RV_KIND_LABEL[k]}` : `${L} 版`)));
  const rvDone = (j) => j && (j.status === 'done' || j.status === 'failed');
  const rvMs = (v) => (typeof v === 'number' ? v * (v < 1e12 ? 1000 : 1) : Date.parse(v || ''));
  const rvClock = (ms) => {
    if (!(ms >= 0)) return '';
    const s = Math.floor(ms / 1000);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  };
  const rvWhen = (v) => {
    const d = new Date(rvMs(v));
    if (Number.isNaN(d.getTime())) return esc(String(v || ''));
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const rvBytes = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
  const rvSnap = (s) => (typeof s === 'string' && /^[\w\-/]+\/$/.test(s) && !s.includes('..') && !s.startsWith('/') ? s : '');
  const rvAsset = (p) => (typeof p === 'string' && /^[\w\-./]+$/.test(p) && !p.includes('..') && !p.startsWith('/') ? p : '');
  const rvErr = (e) => (!e ? '' : typeof e === 'string' ? e : e.reason || e.message || JSON.stringify(e));

  async function rvApi(path, opts = {}) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), opts.timeout || 10000);
    try {
      const r = await fetch(path, { cache: 'no-store', ...opts, signal: ctl.signal });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw Object.assign(new Error(body.error || `服务返回 ${r.status}`), { status: r.status });
      return body;
    } catch (err) {
      if (err.name === 'AbortError') throw new Error('本地服务响应超时');
      if (err instanceof TypeError) throw new Error('连不上本地服务');
      throw err;
    } finally {
      clearTimeout(t);
    }
  }

  function rvCatalog() {
    const rows = [{ label: '整体', items: [['all', '全部'], ['analysis', '分析']] }];
    ((DOC.prompts && DOC.prompts.versions) || []).forEach((v) => {
      const L = rvLetter(v.title);
      if (!L || rows.some((r) => r.key === L)) return;
      const kinds = new Set(v.blocks.map((b) => rvKind(b.title)));
      rows.push({ key: L, label: `${L} 版`, title: v.title, items: [[L, '整版'], ...['image', 'video'].filter((k) => kinds.has(k)).map((k) => [`${L}.${k}`, RV_KIND_LABEL[k]])] });
    });
    return rows;
  }
  const RV_TARGETS = new Set(rvCatalog().flatMap((r) => r.items.map(([t]) => t)));

  function rvToggle(t) {
    const s = RV.sel;
    if (s.has(t)) { s.delete(t); return; }
    if (t === 'all') s.clear(); else s.delete('all');
    if (/^[A-Z]$/.test(t)) [...s].forEach((x) => { if (x.startsWith(`${t}.`)) s.delete(x); });
    if (/^[A-Z]\./.test(t)) s.delete(t[0]);
    s.add(t);
  }

  function rvSaveDraft() {
    const ta = $('#rvText');
    sessionStorage.setItem(`${RV_KEY}:draft`, JSON.stringify({ text: ta ? ta.value : '', sel: [...RV.sel] }));
  }

  function rvShell() {
    $('#rv').innerHTML = `
      <div class="rv-head">
        <div class="rv-titles"><span class="rv-kicker">${esc(DOC.case_id)} · 二次优化</span><h3 id="rvTitle">修改意见</h3></div>
        <button type="button" class="btn ghost icon" data-rv-close title="关闭 (Esc)" aria-label="关闭">×</button>
      </div>
      <div class="seg rv-tabs" role="tablist">
        <button type="button" role="tab" data-rv-tab="new">提交意见</button>
        <button type="button" role="tab" data-rv-tab="hist">修改历史<span class="n" id="rvHistN"></span></button>
      </div>
      <div class="rv-pane" id="rvNew" role="tabpanel">
        <div id="rvJob"></div>
        <form class="rv-form" id="rvForm" novalidate>
          <fieldset class="rv-field"><legend>改哪里 <small>可多选；不选 = 全部</small></legend><div id="rvTargets"></div></fieldset>
          <label class="rv-field"><span class="rv-legend">修改诉求 <small id="rvCount">0 / ${RV_TEXT_MAX}</small></span>
            <textarea id="rvText" rows="6" maxlength="${RV_TEXT_MAX}" placeholder="例：B 版人物图脸太网红，换成更素一点的邻家感；视频里水花要从左侧来"></textarea></label>
          <div class="rv-field"><span class="rv-legend">问题素材 <small>Seedance 生成的图 / 视频 · jpg png webp ≤20MB · mp4 mov webm ≤300MB</small></span>
            <label class="rv-drop" id="rvDrop" tabindex="0"><input type="file" id="rvPick" accept=".jpg,.jpeg,.png,.webp,.mp4,.mov,.webm,image/jpeg,image/png,image/webp,video/mp4,video/quicktime,video/webm" multiple hidden>
              <b>拖入文件</b>或<u>点击选择</u>，可粘贴截图</label>
            <ul class="rv-files" id="rvFiles"></ul></div>
          <div class="rv-submit"><span class="rv-msg" id="rvMsg" role="status"></span>
            <button type="submit" class="btn primary" id="rvSend">提交修改 <kbd>⌘↵</kbd></button></div>
        </form>
      </div>
      <div class="rv-pane" id="rvHist" role="tabpanel" hidden></div>`;
    let draft = {};
    try { draft = JSON.parse(sessionStorage.getItem(`${RV_KEY}:draft`) || '{}'); } catch { draft = {}; }
    const ta = $('#rvText');
    ta.value = draft.text || '';
    (draft.sel || []).filter((t) => RV_TARGETS.has(t)).forEach((t) => RV.sel.add(t));
    rvCountText();
    ta.addEventListener('input', () => { rvCountText(); rvSaveDraft(); });
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); rvSubmit(); }
    });
    ta.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) { e.preventDefault(); rvAddFiles(files); }
    });
    $('#rvForm').addEventListener('submit', (e) => { e.preventDefault(); rvSubmit(); });
    $('#rvPick').addEventListener('change', (e) => { rvAddFiles([...e.target.files]); e.target.value = ''; });
    const drop = $('#rvDrop');
    drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); $('#rvPick').click(); } });
    ['dragenter', 'dragover'].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
    ['dragleave', 'drop'].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove('over')));
    drop.addEventListener('drop', (e) => { e.preventDefault(); rvAddFiles([...(e.dataTransfer?.files || [])]); });
    $('#rv').addEventListener('click', rvClick);
    rvRenderTargets();
    rvRenderFiles();
  }

  function rvCountText() {
    const n = $('#rvText').value.length;
    const el = $('#rvCount');
    el.textContent = `${n} / ${RV_TEXT_MAX}`;
    el.classList.toggle('over', n > RV_TEXT_MAX * 0.95);
  }

  function rvRenderTargets() {
    $('#rvTargets').innerHTML = rvCatalog().map((row) => `
      <div class="rv-trow"><span class="rv-tl"${row.title ? ` title="${esc(row.title)}"` : ''}>${esc(row.label)}</span>
        <span class="chips">${row.items.map(([t, l]) => `<button type="button" data-rv-target="${esc(t)}" class="${RV.sel.has(t) ? 'on' : ''}" aria-pressed="${RV.sel.has(t)}">${esc(l)}</button>`).join('')}</span></div>`).join('');
  }

  function rvRenderFiles() {
    $('#rvFiles').innerHTML = RV.files.map((f) => {
      const pct = Math.round((f.progress || 0) * 100);
      const state = f.error ? `<span class="rv-ferr">${esc(f.error)}</span>` : f.path ? '<span class="rv-fok">已上传</span>' : `<span class="rv-fpct">${pct}%</span>`;
      const thumb = f.kind === 'image' ? `<img src="${esc(f.url)}" alt="">` : `<video src="${esc(f.url)}" muted preload="metadata"></video><i class="rv-play">▶</i>`;
      return `<li class="rv-file${f.error ? ' err' : f.path ? ' ok' : ' up'}" data-fid="${f.id}">
        <span class="rv-thumb">${thumb}</span>
        <span class="rv-fname"><b title="${esc(f.name)}">${esc(f.name)}</b><small>${esc(f.kind === 'image' ? '图片' : '视频')} · ${rvBytes(f.size)} · ${state}</small>
          ${f.path || f.error ? '' : `<span class="rv-bar"><i style="width:${pct}%"></i></span>`}</span>
        <button type="button" class="btn ghost icon" data-rv-unfile="${f.id}" aria-label="移除 ${esc(f.name)}" title="移除">×</button></li>`;
    }).join('');
  }

  function rvAddFiles(files) {
    files.forEach((file) => {
      const kind = rvFileKind(file.name || '') || (/^image\/(jpeg|png|webp)$/.test(file.type) ? 'image' : '');
      const name = file.name || `截图-${Date.now()}.png`;
      if (!kind) return rvSay(`不支持 ${name}：只接受 jpg / png / webp 图片与 mp4 / mov / webm 视频`, 'err');
      if (file.size > RV_MAX[kind]) return rvSay(`${name} 超过 ${kind === 'image' ? '20MB' : '300MB'} 上限`, 'err');
      const item = { id: ++RV.seq, file, name, kind, size: file.size, url: URL.createObjectURL(file), progress: 0, path: '', error: '', xhr: null };
      RV.files.push(item);
      rvUpload(item);
    });
    rvRenderFiles();
  }

  function rvUpload(item) {
    const x = new XMLHttpRequest();
    item.xhr = x;
    x.open('POST', `/api/cases/${RV_CASE}/feedback-files`);
    x.setRequestHeader('X-Filename', encodeURIComponent(item.name));
    x.setRequestHeader('Content-Type', item.file.type || 'application/octet-stream');
    x.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      item.progress = e.loaded / e.total;
      const li = $(`#rvFiles [data-fid="${item.id}"]`);
      if (li) {
        li.querySelector('.rv-bar i').style.width = `${Math.round(item.progress * 100)}%`;
        li.querySelector('.rv-fpct').textContent = `${Math.round(item.progress * 100)}%`;
      }
    };
    x.onload = () => {
      let body = {};
      try { body = JSON.parse(x.responseText || '{}'); } catch { body = {}; }
      if (x.status >= 200 && x.status < 300 && rvAsset(body.file)) item.path = body.file;
      else item.error = body.error || `上传失败（${x.status}）`;
      item.xhr = null;
      rvRenderFiles();
    };
    x.onerror = () => { item.error = '连不上本地服务'; item.xhr = null; rvRenderFiles(); };
    x.send(item.file);
  }

  function rvRemoveFile(id) {
    const i = RV.files.findIndex((f) => f.id === id);
    if (i < 0) return;
    const [f] = RV.files.splice(i, 1);
    if (f.xhr) f.xhr.abort();
    URL.revokeObjectURL(f.url);
    rvRenderFiles();
  }

  const rvSay = (msg, cls = '') => { const el = $('#rvMsg'); if (el) { el.textContent = msg; el.className = `rv-msg ${cls}`; } };

  function rvSyncForm() {
    const active = RV.job && !rvDone(RV.job);
    $('#rvSend').disabled = RV.busy || active;
    $('#rvForm').classList.toggle('locked', Boolean(active));
    const msg = $('#rvMsg');
    if (active) rvSay('这一轮还在修改中，完成后可以继续提下一轮');
    else if (msg.dataset.lock) rvSay('');
    msg.dataset.lock = active ? '1' : '';
  }

  async function rvRetry(btn) {
    btn.disabled = true;
    try {
      await rvApi(`/api/jobs/${encodeURIComponent(RV.job.id)}/retry`, { method: 'POST' });
      RV.job = { ...RV.job, status: 'queued', error: null, stages: (RV.job.stages || []).map((s) => ({ ...s, status: 'pending', note: '' })) };
      RV.showDetail = false;
      rvRenderJob();
      rvLoadRevs();
      rvPoll();
    } catch (err) {
      btn.disabled = false;
      toast(err.status === 409 ? '已有修改任务在跑，等它完成后再重试' : `重试失败：${err.message}`);
    }
  }

  async function rvSubmit() {
    if (RV.busy || (RV.job && !rvDone(RV.job))) return;
    const ta = $('#rvText');
    const text = ta.value.trim();
    if (!text) { rvSay('先写下要怎么改', 'err'); ta.focus(); return; }
    if (text.length > RV_TEXT_MAX) { rvSay(`意见最多 ${RV_TEXT_MAX} 字`, 'err'); return; }
    if (RV.files.some((f) => !f.path && !f.error)) { rvSay('附件还在上传，稍等片刻再提交', 'err'); return; }
    const body = { text, targets: RV.sel.size ? [...RV.sel] : ['all'], files: RV.files.filter((f) => f.path).map((f) => f.path) };
    RV.busy = true;
    rvSyncForm();
    rvSay('提交中…');
    try {
      const r = await rvApi(`/api/cases/${RV_CASE}/revisions`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      RV.job = r.job;
      sessionStorage.setItem(`${RV_KEY}:job`, JSON.stringify({ job: r.job.id, rev: r.revision && r.revision.id }));
      ta.value = '';
      RV.files.forEach((f) => URL.revokeObjectURL(f.url));
      RV.files = [];
      RV.sel.clear();
      sessionStorage.removeItem(`${RV_KEY}:draft`);
      rvCountText();
      rvRenderTargets();
      rvRenderFiles();
      rvSay('');
      rvRenderJob();
      rvLoadRevs();
      rvPoll();
    } catch (err) {
      rvSay(err.status === 409 ? '已有修改任务在跑，等它完成后再提交' : `提交失败：${err.message}`, 'err');
    } finally {
      RV.busy = false;
      rvSyncForm();
    }
  }

  async function rvPoll() {
    clearTimeout(RV.timer);
    if (!RV.job || rvDone(RV.job)) return;
    try {
      const j = await rvApi(`/api/jobs/${encodeURIComponent(RV.job.id)}`);
      RV.job = j.job || j;
      RV.offline = false;
    } catch (err) {
      if (err.status === 404) { RV.job = null; sessionStorage.removeItem(`${RV_KEY}:job`); rvRenderJob(); return; }
      RV.offline = err.message;
    }
    rvRenderJob();
    if (RV.job && RV.job.status === 'done') return rvFinished();
    if (RV.job && RV.job.status === 'failed') { rvLoadRevs(); return; }
    RV.timer = setTimeout(rvPoll, RV.offline ? 5000 : 1500);
  }

  function rvFinished() {
    const rev = RV.job.revision_id || '';
    sessionStorage.setItem(`${RV_KEY}:focus`, rev);
    sessionStorage.removeItem(`${RV_KEY}:job`);
    toast(`${rev} 已生成新版本`);
    if ($('#rvText').value.trim() || RV.files.length) return;
    setTimeout(() => location.reload(), 1600);
  }

  function rvStageCli(j) {
    const st = (j.stages || []).find((s) => s.key === 'revise') || {};
    const att = (st.attempts || []).filter((a) => a.status === 'running').pop() || (st.attempts || []).slice(-1)[0];
    if (att && att.cli) return RV_CLI[att.cli] || att.cli;
    const m = /Gemini|Codex|Claude/i.exec(st.note || '');
    return m ? m[0][0].toUpperCase() + m[0].slice(1).toLowerCase() : RV_CLI[j.agent_cli] || '';
  }

  function rvJobHtml(j) {
    const stages = (j.stages || []).filter((s) => s && s.key);
    const run = !rvDone(j);
    const t0 = rvMs(j.started_at) || Math.min(...stages.map((s) => rvMs(s.started_at)).filter((x) => x > 0), Infinity);
    const t1 = run ? 0 : Math.max(...stages.map((s) => rvMs(s.ended_at)).filter((x) => x > 0), rvMs(j.updated_at) || 0);
    const start = Number.isFinite(t0) ? t0 : rvMs(j.created_at);
    const cur = stages.find((s) => s.status === 'running');
    const cli = rvStageCli(j);
    const last = (j.log || []).slice(-1)[0];
    const err = j.error || {};
    const failed = stages.find((s) => s.status === 'failed');
    const attempts = ((stages.find((s) => s.key === 'revise') || {}).attempts || []);
    const steps = `<ol class="rv-steps">${stages.map((s, i) => {
      const st = RV_STAGE[s.status] ? s.status : 'pending';
      const a = rvMs(s.started_at);
      const b = rvMs(s.ended_at);
      const tm = st === 'running' && a ? `<span data-t0="${a}">${rvClock(Date.now() - a)}</span>` : b && a ? rvClock(b - a) : '';
      return `<li class="${st}"><i>${st === 'done' ? '✓' : st === 'failed' ? '!' : i + 1}</i><b>${esc(s.label || s.key)}</b><small>${[tm, st !== 'pending' && s.note ? esc(s.note) : ''].filter(Boolean).join(' · ') || RV_STAGE[st]}</small></li>`;
    }).join('')}</ol>`;
    const doing = j.status === 'queued' ? '排队中，等待前面的任务完成' : j.step || (cur && (cur.label || cur.key)) || '处理中';
    const now = run ? `<div class="rv-now">${cli && !doing.includes(cli) ? `<span class="rv-cli">${esc(cli)}</span>` : ''}<b>${esc(doing)}</b>
      ${start ? `<span class="dim">· 已 <span data-t0="${start}">${rvClock(Date.now() - start)}</span></span>` : ''}</div>
      ${last ? `<code class="rv-log" title="${esc(last)}">${esc(last)}</code>` : ''}
      ${RV.offline ? `<p class="rv-msg err">${esc(RV.offline)}，稍后自动重试</p>` : ''}` : '';
    const fail = j.status === 'failed' ? `<div class="rv-err" role="alert">
      <b>${esc(err.reason || rvErr(j.error) || '修改失败')}</b>${failed ? `<span class="dim rv-where">在「${esc(failed.label || failed.key)}」阶段失败</span>` : ''}
      ${err.hint ? `<p>${esc(err.hint)}</p>` : ''}
      ${attempts.length ? `<ul class="rv-atts">${attempts.map((a) => `<li class="${esc(a.status)}"><b>${esc(RV_CLI[a.cli] || a.cli)}</b><span>${esc(a.status === 'ok' ? '成功' : a.status === 'failed' ? '失败' : a.status === 'skipped' ? '跳过' : '进行中')}</span><em title="${esc(a.reason || '')}">${esc(a.reason || '')}</em></li>`).join('')}</ul>` : ''}
      ${err.detail && RV.showDetail ? `<pre class="rv-pre">${esc(err.detail)}</pre>` : ''}
      <div class="rv-btns"><button type="button" class="btn primary" data-rv-retry>重试 ${esc(j.revision_id || '')}</button>${err.detail ? `<button type="button" class="btn ghost" data-rv-detail>${RV.showDetail ? '收起详情' : '详细信息'}</button>` : ''}<button type="button" class="btn ghost" data-rv-dismiss>关闭</button></div>
      <p class="dim rv-note">失败时文件已从快照还原；重试会从修改前的状态重新执行这一轮。</p></div>` : '';
    const ok = j.status === 'done' ? `<div class="rv-ok"><b>已生成新版本 ${esc(j.revision_id || '')}</b><span class="dim">${$('#rvText') && ($('#rvText').value.trim() || RV.files.length) ? '你有未提交的草稿，刷新前请先提交或清空' : '正在刷新报告…'}</span>
      <button type="button" class="btn primary" data-rv-reload>立即刷新</button></div>` : '';
    return `<div class="rv-job ${esc(j.status)}${run ? ' run' : ''}">
      <div class="rv-job-top"><span class="rv-n">${esc(j.revision_id || 'r?')}</span><b>修改意见</b><span class="rv-pill ${esc(j.status)}">${esc(RV_STATUS[j.status] || j.status)}</span>
        <span class="rv-total" title="总耗时">${run && start ? `<span data-t0="${start}">${rvClock(Date.now() - start)}</span>` : esc(rvClock(t1 - start))}</span></div>
      ${steps}${now}${fail}${ok}</div>`;
  }

  function rvRenderJob() {
    const box = $('#rvJob');
    if (!box) return;
    box.innerHTML = RV.job ? rvJobHtml(RV.job) : '';
    $('#btnRevise').classList.toggle('run', Boolean(RV.job && !rvDone(RV.job)));
    rvSyncForm();
  }

  async function rvLoadRevs() {
    try {
      RV.revs = ((await rvApi(`/api/cases/${RV_CASE}/revisions`)).revisions || []).slice().sort((a, b) => (b.n || 0) - (a.n || 0));
      RV.revErr = '';
    } catch (err) {
      RV.revErr = err.message;
    }
    rvRenderHist();
    return RV.revs;
  }

  function rvChecks(c) {
    if (!c) return '';
    if (typeof c === 'string') return esc(c);
    const n = Array.isArray(c)
      ? c.reduce((m, x) => { m[x.status] = (m[x.status] || 0) + 1; return m; }, {})
      : c;
    const parts = [['pass', '通过', 'ok'], ['warn', '提示', 'w'], ['fail', '未过', 'f'], ['skip', '跳过', '']]
      .filter(([k]) => n[k]).map(([k, l, cls]) => `<b class="${cls}">${Number(n[k])}</b> ${l}`);
    return parts.join(' · ');
  }

  function rvRevHtml(r) {
    const files = (r.files || []).map(rvAsset).filter(Boolean);
    const restore = r.kind === 'restore';
    const snap = rvSnap(r.snapshot);
    const checks = rvChecks(r.checks);
    const err = rvErr(r.error);
    return `<article class="rv-rev ${esc(r.status)}" id="rv-${esc(r.id)}" data-rev="${esc(r.id)}">
      <header><span class="rv-n">${esc(r.id)}</span><span class="rv-kind${restore ? ' restore' : ''}">${restore ? '恢复' : '修改意见'}</span>
        <time>${rvWhen(r.created_at)}</time><span class="spacer"></span>
        ${r.cli ? `<span class="rv-cli">${esc(RV_CLI[r.cli] || r.cli)}</span>` : ''}<span class="rv-pill ${esc(r.status)}">${esc(RV_STATUS[r.status] || r.status)}</span></header>
      ${(r.targets || []).length ? `<div class="rv-tg">${r.targets.map((t) => `<span class="chip">${esc(rvLabel(t))}</span>`).join('')}</div>` : ''}
      ${r.text ? `<p class="rv-text">${esc(r.text)}</p>` : ''}
      ${files.length ? `<div class="rv-att">${files.map((f) => (rvFileKind(f) === 'image'
        ? `<a href="${esc(f)}" target="_blank" rel="noopener" title="${esc(f.split('/').pop())}"><img src="${esc(f)}" alt="" loading="lazy"></a>`
        : `<a class="vid" href="${esc(f)}" target="_blank" rel="noopener" title="${esc(f.split('/').pop())}">▶ ${esc(f.split('/').pop())}</a>`)).join('')}</div>` : ''}
      ${r.summary ? `<div class="rv-sum"><h5>修改说明</h5><p>${esc(r.summary)}</p></div>` : ''}
      ${checks ? `<div class="rv-chk"><span class="dim">对账</span> ${checks}</div>` : ''}
      ${err ? `<p class="rv-errline">${esc(err)}</p>` : ''}
      ${snap && r.status === 'done' ? `<div class="rv-btns"><button type="button" class="btn" data-rv-diff="${esc(r.id)}">查看差异</button>
        <button type="button" class="btn ghost" data-rv-restore="${esc(r.id)}">${restore ? '撤销这次恢复' : `恢复到 ${esc(r.id)} 之前`}</button></div>` : ''}
    </article>`;
  }

  function rvRenderHist() {
    const box = $('#rvHist');
    if (!box) return;
    const revs = RV.revs || [];
    $('#rvHistN').textContent = revs.length ? revs.length : '';
    box.innerHTML = RV.revErr && !RV.revs ? `<p class="rv-msg err">读取修改历史失败：${esc(RV.revErr)}</p>`
      : !RV.revs ? '<p class="dim">读取中…</p>'
        : !revs.length ? '<div class="rv-empty"><b>还没有修改记录</b><p>提交第一条意见后，每一轮都会先存快照，可以随时查看差异或恢复。</p></div>'
          : revs.map(rvRevHtml).join('');
  }

  function rvTab(tab) {
    RV.tab = tab;
    $$('#rv [data-rv-tab]').forEach((b) => { b.classList.toggle('on', b.dataset.rvTab === tab); b.setAttribute('aria-selected', String(b.dataset.rvTab === tab)); });
    $('#rvNew').hidden = tab !== 'new';
    $('#rvHist').hidden = tab !== 'hist';
    if (tab === 'hist') rvLoadRevs();
  }

  function openRevise(target, opener, tab = 'new') {
    if (!RV.on) return;
    if (target && RV_TARGETS.has(target)) {
      if (target === 'all') RV.sel.clear();
      else if (!RV.sel.has(target)) rvToggle(target);
      rvRenderTargets();
      rvSaveDraft();
    }
    RV.opener = opener || document.activeElement;
    const el = $('#rv');
    el.hidden = false;
    document.body.classList.add('rv-open');
    requestAnimationFrame(() => el.classList.add('in'));
    rvTab(tab);
    if (tab === 'new') setTimeout(() => $('#rvText').focus(), 60);
    clearInterval(RV.ticker);
    RV.ticker = setInterval(() => $$('#rv [data-t0]').forEach((x) => { x.textContent = rvClock(Date.now() - Number(x.dataset.t0)); }), 1000);
  }

  function closeRevise() {
    if (!$('#rvDiff').hidden) { $('#rvDiff').hidden = true; $('#rvDiff').innerHTML = ''; return; }
    const el = $('#rv');
    if (el.hidden) return;
    el.classList.remove('in');
    el.hidden = true;
    document.body.classList.remove('rv-open');
    clearInterval(RV.ticker);
    if (RV.opener && document.contains(RV.opener)) RV.opener.focus();
  }

  async function rvRestore(id, btn) {
    const r = (RV.revs || []).find((x) => x.id === id);
    if (!r) return;
    const what = r.kind === 'restore' ? `撤销 ${id} 这次恢复，回到恢复前的版本？` : `把 prompts.md 和 analysis.json 恢复到 ${id} 修改之前的版本？`;
    if (!window.confirm(`${what}\n当前版本会先存成快照，之后仍可在历史里再恢复回来。`)) return;
    btn.disabled = true;
    btn.textContent = '恢复中…';
    try {
      const res = await rvApi(`/api/cases/${RV_CASE}/revisions/${encodeURIComponent(id)}/restore`, { method: 'POST', timeout: 120000 });
      sessionStorage.setItem(`${RV_KEY}:focus`, (res.revision && res.revision.id) || '');
      toast(r.kind === 'restore' ? `已撤销 ${id} 的恢复，正在刷新…` : `已恢复到 ${id} 之前，正在刷新…`);
      setTimeout(() => location.reload(), 900);
    } catch (err) {
      btn.disabled = false;
      btn.textContent = `恢复到 ${id} 之前`;
      toast(err.status === 409 ? '有修改任务在跑，完成后再恢复' : `恢复失败：${err.message}`);
    }
  }

  function rvClick(e) {
    const t = e.target.closest('button, [data-rv-close]');
    if (!t) return;
    const d = t.dataset;
    if ('rvClose' in d) closeRevise();
    else if (d.rvTab) rvTab(d.rvTab);
    else if (d.rvTarget) { rvToggle(d.rvTarget); rvRenderTargets(); rvSaveDraft(); $(`#rvTargets [data-rv-target="${CSS.escape(d.rvTarget)}"]`)?.focus(); }
    else if (d.rvUnfile) rvRemoveFile(Number(d.rvUnfile));
    else if ('rvRetry' in d) rvRetry(t);
    else if ('rvDetail' in d) { RV.showDetail = !RV.showDetail; rvRenderJob(); }
    else if ('rvDismiss' in d) { RV.job = null; sessionStorage.removeItem(`${RV_KEY}:job`); rvRenderJob(); rvSay(''); }
    else if ('rvReload' in d) location.reload();
    else if (d.rvDiff) rvShowDiff(d.rvDiff);
    else if (d.rvRestore) rvRestore(d.rvRestore, t);
  }

  /* ----- diff: snapshot (before rN) vs the next snapshot or the current files ----- */
  function rvParsePrompts(text) {
    const out = { intro: [], blocks: [] };
    let ver = '';
    let cur = null;
    String(text || '').split('\n').forEach((line) => {
      if (/^# /.test(line) && !ver) { out.title = line.slice(2).trim(); return; }
      if (/^## /.test(line)) { ver = line.slice(3).trim(); cur = null; out.blocks.push({ ver, title: '', head: true, body: [ver] }); return; }
      if (/^### /.test(line) && ver) { cur = { ver, title: line.slice(4).trim(), body: [] }; out.blocks.push(cur); return; }
      if (/^\s*```/.test(line)) return;
      if (!ver) out.intro.push(line);
      else if (cur) cur.body.push(line);
    });
    const blocks = out.blocks.map((b) => ({ ...b, body: b.body.join('\n').trim(), key: `${rvLetter(b.ver) || b.ver}|${b.head ? '#' : b.title}` }));
    const intro = out.intro.join('\n').trim();
    return [...(out.title || intro ? [{ key: '|intro', ver: '', title: '标题与说明', body: [out.title ? `# ${out.title}` : '', intro].filter(Boolean).join('\n') }] : []), ...blocks];
  }

  function rvFlatten(obj, prefix = '', out = []) {
    if (obj && typeof obj === 'object') {
      const entries = Array.isArray(obj) ? obj.map((v, i) => [i, v]) : Object.entries(obj);
      if (!entries.length) out.push(`${prefix}: ${Array.isArray(obj) ? '[]' : '{}'}`);
      entries.forEach(([k, v]) => rvFlatten(v, prefix ? (Array.isArray(obj) ? `${prefix}[${k}]` : `${prefix}.${k}`) : String(k), out));
    } else out.push(`${prefix}: ${typeof obj === 'string' ? obj : JSON.stringify(obj)}`);
    return out;
  }

  function rvLcs(a, b) {
    const n = a.length;
    const m = b.length;
    if (n * m > 4e6) return [...a.map((x) => ['del', x]), ...b.map((x) => ['ins', x])];
    const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i -= 1) for (let j = m - 1; j >= 0; j -= 1) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    const ops = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (a[i] === b[j]) { ops.push(['eq', a[i]]); i += 1; j += 1; } else if (dp[i + 1][j] >= dp[i][j + 1]) { ops.push(['del', a[i]]); i += 1; } else { ops.push(['ins', b[j]]); j += 1; }
    }
    while (i < n) ops.push(['del', a[i++]]);
    while (j < m) ops.push(['ins', b[j++]]);
    return ops;
  }

  function rvInline(a, b) {
    const ca = Array.from(a);
    const cb = Array.from(b);
    if (ca.length * cb.length > 360000) return { del: `<del>${esc(a)}</del>`, ins: `<ins>${esc(b)}</ins>`, d: ca.length, i: cb.length };
    const ops = rvLcs(ca, cb);
    const wrap = (keep, tag) => {
      let html = '';
      let run = '';
      let mode = '';
      const flush = () => { if (run) html += mode === 'eq' ? esc(run) : `<${tag}>${esc(run)}</${tag}>`; run = ''; };
      ops.forEach(([op, ch]) => {
        if (op !== 'eq' && op !== keep) return;
        if (op !== mode) { flush(); mode = op; }
        run += ch;
      });
      flush();
      return html;
    };
    return { del: wrap('del', 'del'), ins: wrap('ins', 'ins'), d: ops.filter((o) => o[0] === 'del').length, i: ops.filter((o) => o[0] === 'ins').length };
  }

  function rvDiffRows(before, after) {
    const ops = rvLcs(before.split('\n'), after.split('\n'));
    const rows = [];
    let added = 0;
    let removed = 0;
    for (let k = 0; k < ops.length;) {
      if (ops[k][0] === 'eq') { rows.push({ t: 'eq', html: esc(ops[k][1]) }); k += 1; continue; }
      const dels = [];
      const inss = [];
      while (k < ops.length && ops[k][0] !== 'eq') { (ops[k][0] === 'del' ? dels : inss).push(ops[k][1]); k += 1; }
      const pairs = Math.min(dels.length, inss.length);
      const dRows = [];
      const iRows = [];
      dels.forEach((line, x) => {
        if (x < pairs) {
          const r = rvInline(line, inss[x]);
          dRows.push({ t: 'del', html: r.del });
          iRows.push({ t: 'ins', html: r.ins });
          removed += r.d;
          added += r.i;
        } else { dRows.push({ t: 'del', html: `<del>${esc(line)}</del>` }); removed += Array.from(line).length; }
      });
      inss.slice(pairs).forEach((line) => { iRows.push({ t: 'ins', html: `<ins>${esc(line)}</ins>` }); added += Array.from(line).length; });
      rows.push(...dRows, ...iRows);
    }
    const keep = rows.map((r, x) => r.t !== 'eq' || rows.slice(Math.max(0, x - 1), x + 2).some((y) => y.t !== 'eq'));
    const html = [];
    let gap = 0;
    rows.forEach((r, x) => {
      if (!keep[x]) { gap += 1; return; }
      if (gap) { html.push(`<div class="dl gap">⋯ ${gap} 行未变</div>`); gap = 0; }
      html.push(`<div class="dl ${r.t}"><span class="g">${r.t === 'del' ? '−' : r.t === 'ins' ? '+' : ''}</span><span class="tx">${r.html || '&nbsp;'}</span></div>`);
    });
    if (gap) html.push(`<div class="dl gap">⋯ ${gap} 行未变</div>`);
    return { html: html.join(''), added, removed };
  }

  async function rvFetchText(url) {
    try {
      const r = await fetch(url, { cache: 'no-store' });
      return r.ok ? await r.text() : '';
    } catch {
      return '';
    }
  }

  async function rvShowDiff(id) {
    const revs = (RV.revs || []).slice().sort((a, b) => (a.n || 0) - (b.n || 0));
    const i = revs.findIndex((r) => r.id === id);
    const r = revs[i];
    const before = r && rvSnap(r.snapshot);
    if (!before) return;
    const next = revs.slice(i + 1).find((x) => rvSnap(x.snapshot));
    const after = next ? rvSnap(next.snapshot) : '';
    const box = $('#rvDiff');
    const sub = `${esc(id)} 修改前 → ${next ? `${esc(id)} 修改后（${esc(next.id)} 之前）` : '当前版本'}`;
    box.innerHTML = `<div class="rv-diff-card"><div class="rv-diff-head"><div><span class="rv-kicker">差异 · ${esc(r.kind === 'restore' ? '恢复' : '修改意见')}</span><h3 id="rvDiffTitle">${sub}</h3></div>
      <button type="button" class="btn ghost icon" data-rv-close title="关闭 (Esc)" aria-label="关闭">×</button></div><div class="rv-diff-body"><p class="dim">对比中…</p></div></div>`;
    box.hidden = false;
    box.querySelector('[data-rv-close]').focus();
    const [pA, pB, aA, aB] = await Promise.all([
      rvFetchText(`${before}prompts.md`), rvFetchText(`${after}prompts.md`),
      rvFetchText(`${before}analysis.json`), rvFetchText(`${after}analysis.json`),
    ]);
    if (box.hidden) return;
    const secs = [];
    const ba = rvParsePrompts(pA);
    const bb = rvParsePrompts(pB);
    const keys = [...new Set([...ba.map((b) => b.key), ...bb.map((b) => b.key)])];
    keys.forEach((key) => {
      const x = ba.find((b) => b.key === key);
      const y = bb.find((b) => b.key === key);
      const oldBody = x ? x.body : '';
      const newBody = y ? y.body : '';
      if (oldBody === newBody) return;
      const ref = y || x;
      const L = rvLetter(ref.ver);
      const title = ref.head ? `${L ? `${L} 版` : esc(ref.ver)} · 版本标题` : ref.ver ? `${L ? `${L} 版` : ref.ver} · ${ref.title || '正文'}` : ref.title;
      secs.push({ title, tag: !x ? '新增' : !y ? '删除' : '', ...rvDiffRows(oldBody, newBody) });
    });
    const parse = (t) => { try { return t ? rvFlatten(JSON.parse(t)).join('\n') : ''; } catch { return t; } };
    const ja = parse(aA);
    const jb = parse(aB);
    if (ja !== jb) secs.push({ title: '分析 · analysis.json', tag: '按字段', ...rvDiffRows(ja, jb) });
    const tot = secs.reduce((s, x) => [s[0] + x.added, s[1] + x.removed], [0, 0]);
    box.querySelector('.rv-diff-body').innerHTML = !pA && !aA ? '<p class="rv-msg err">读取快照失败：快照文件不存在或服务不可用</p>'
      : !secs.length ? '<div class="rv-empty"><b>两版完全一致</b><p>prompts.md 与 analysis.json 都没有变化。</p></div>'
        : `<p class="rv-diff-sum">${secs.length} 个小节有变化 · <ins>+${tot[0]}</ins> <del>−${tot[1]}</del> 字</p>${secs.map((s) => `
          <section class="rv-dsec"><h4>${esc(s.title)}${s.tag ? `<span class="tag">${esc(s.tag)}</span>` : ''}<span class="count"><ins>+${s.added}</ins> <del>−${s.removed}</del></span></h4>
            <div class="rv-dbody">${s.html}</div></section>`).join('')}`;
  }

  function rvFocusRevised() {
    const fromHash = (/^#rv=(r\d+)$/.exec(location.hash) || [])[1];
    const rev = fromHash || sessionStorage.getItem(`${RV_KEY}:focus`);
    if (rev == null) return;
    sessionStorage.removeItem(`${RV_KEY}:focus`);
    if (fromHash) history.replaceState(null, '', location.pathname + location.search);
    const versions = (DOC.prompts && DOC.prompts.versions) || [];
    const vi = versions.findIndex((v) => v.blocks.some((b) => b.revised === rev));
    if (vi >= 0) {
      promptTab = vi;
      renderPrompts();
      const blocks = $$(`#sec-prompts .prompt-block[data-revised="${CSS.escape(rev)}"]`);
      blocks.forEach((b) => b.classList.add('rv-flash'));
      setTimeout(() => blocks[0]?.scrollIntoView({ block: 'center' }), 120);
    } else if (DOC.analysis_revised === rev) {
      $('#sec-hero').scrollIntoView({ block: 'start' });
    }
    if (rev) toast(`${rev} 已应用 · 在「修改历史」里可以查看差异`);
  }

  function initRevise() {
    document.addEventListener('click', (e) => {
      const entry = e.target.closest('[data-rv]');
      if (entry && RV.on) { e.preventDefault(); openRevise(entry.dataset.rv, entry); return; }
      const hist = e.target.closest('[data-rv-hist]');
      if (hist && RV.on) {
        openRevise('', hist, 'hist');
        const id = hist.dataset.rvHist;
        if (id) rvLoadRevs().then(() => { const el = document.getElementById(`rv-${id}`); if (el) { el.classList.add('rv-flash'); el.scrollIntoView({ block: 'nearest' }); } });
      }
    });
    $('#rvDiff').addEventListener('click', (e) => { if (e.target.id === 'rvDiff' || e.target.closest('[data-rv-close]')) closeRevise(); });
    rvFocusRevised();
    if (!/^https?:$/.test(location.protocol)) return;
    rvApi('/api/health', { timeout: 2500 }).then((h) => {
      if (!h.ok) return;
      RV.on = true;
      document.body.classList.add('rv-on');
      rvShell();
      const fromHash = () => {
        if (location.hash !== '#revise') return;
        history.replaceState(null, '', location.pathname + location.search);
        openRevise('all');
      };
      window.addEventListener('hashchange', fromHash);
      fromHash();
      rvLoadRevs().then((revs) => {
        let saved = {};
        try { saved = JSON.parse(sessionStorage.getItem(`${RV_KEY}:job`) || '{}'); } catch { saved = {}; }
        const live = (revs || []).find((r) => (r.status === 'queued' || r.status === 'running') && r.job_id);
        const jobId = (live && live.job_id) || saved.job;
        if (!jobId) return;
        RV.job = { id: jobId, status: 'queued', revision_id: (live && live.id) || saved.rev, stages: [] };
        rvRenderJob();
        rvPoll();
      });
    }).catch(() => {});
  }

  renderHero();
  initPlayer();
  renderTracks();
  initBeats();
  renderWhy();
  renderVisual();
  renderCamera();
  renderTransfer();
  renderSeedance();
  renderPrompts();
  renderChecks();
  renderFoot();
  initToc();
  initTheme();
  initExport();
  initKeys();
  setBeat(SEGS.length ? 0 : -1);
  if (location.hash) {
    const i = SEGS.findIndex((s) => `#${s.id}` === location.hash);
    if (i >= 0) seek(SEGS[i].start + 0.001);
  }
  initRevise();
})();
