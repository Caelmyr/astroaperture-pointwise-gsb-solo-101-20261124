'use strict';

/* 五针孔焦调台前端：标定导入 → W/f 分析 → 锁平面保存 → 回片联合验片 → 重开查看。 */

const $ = id => document.getElementById(id);
const apiRoot = '/astro/focus';
const ns = 'http://www.w3.org/2000/svg';

const state = {
  orders: [],
  current: null,        // 已保存订单完整记录
  session: null,        // 标定草稿分析会话
  selectedReturn: null, // 正在查看的回片完整记录
  diag: null,           // 诊断上下文
  diagMethod: 'growth',
  toastTimer: null,
  busy: false,
};

const STATUS_TEXT = {
  'sign-both': '可签 · 中心＋四角',
  'sign-detail': '可签 · 仅中心',
  'sign-widefield': '可签 · 仅四角',
  hold: '待证 · 不可签',
  confirmed: '确认兑现',
  pending: '待证',
  rejected: '退片',
  'no-order': '无承诺',
};

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined && value !== null) node.textContent = value;
  if (className) node.className = className;
  return node;
}
function svgEl(tag, props) {
  const node = document.createElementNS(ns, tag);
  Object.entries(props || {}).forEach(([k, v]) => node.setAttribute(k, v));
  return node;
}
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}
function fmt(value, digits = 3) {
  return value === null || value === undefined || !Number.isFinite(Number(value))
    ? '—' : Number(value).toFixed(digits);
}
function fmtTime(iso) {
  try { return new Date(iso).toLocaleString('zh-CN', {hour12: false}); }
  catch { return iso || ''; }
}
function toast(message, global = true) {
  const box = $('globalStatus');
  box.hidden = !message;
  box.textContent = message || '';
  clearTimeout(state.toastTimer);
  if (message) state.toastTimer = setTimeout(() => { box.hidden = true; }, 6000);
}
async function api(url, method = 'GET', data) {
  const options = {method};
  if (data instanceof FormData) options.body = data;
  else if (data !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(url, options);
  let result = null;
  try { result = await response.json(); } catch { /* 非 JSON */ }
  if (!response.ok) throw new Error(result?.error || `请求失败（${response.status}）`);
  return result;
}
function safe(operation, areaId) {
  return async event => {
    try { await operation(event); }
    catch (error) {
      if (areaId) { const box = $(areaId); if (box) box.textContent = error.message; }
      toast(error.message);
    }
  };
}
function setBusy(button, busy, label) {
  if (!button) return;
  button.disabled = busy;
  if (label !== undefined) button.dataset.label = label;
  if (busy) {
    if (!button.dataset.original) button.dataset.original = button.textContent;
    button.textContent = '处理中…';
  } else if (button.dataset.original) {
    button.textContent = button.dataset.original;
  }
}

/* ------------------------------------------------------------ 工卡叠加 */

function cardOverlay(svg, options = {}) {
  svg.setAttribute('viewBox', '0 0 80 80');
  svg.replaceChildren();
  for (const card of CARD_LAYOUT) {
    const group = svgEl('g', {});
    group.append(svgEl('circle', {cx: card.x, cy: card.y, r: 6, class: 'geo ring'}));
    group.append(svgEl('circle', {cx: card.x, cy: card.y, r: 4, class: 'geo ring'}));
    group.append(svgEl('circle', {cx: card.x, cy: card.y, r: 2,
      class: 'geo ap' + (card.key === 'center' ? ' center-star' : '')}));
    for (const [dx, dy] of [[0, -1], [0, 1], [-1, 0], [1, 0]]) {
      group.append(svgEl('circle', {cx: card.x + dx, cy: card.y + dy, r: 0.85, class: 'probe'}));
    }
    const anchor = card.x >= 64 ? 'end' : 'start';
    const lx = card.x >= 64 ? card.x - 7 : card.x + 7;
    const ly = card.y <= 16 ? card.y + 11 : card.y - 4;
    const text = svgEl('text', {x: lx, y: ly, 'text-anchor': anchor, class: 'lbl'}, card.short);
    group.append(text);
    if (options.highlight && options.highlight.includes(card.key)) {
      group.append(svgEl('circle', {cx: card.x, cy: card.y, r: 7.5,
        fill: 'none', stroke: '#f3a7ad', 'stroke-width': 0.8, 'stroke-dasharray': '2 1.5'}));
    }
    svg.append(group);
  }
}
const CARD_LAYOUT = [
  {key: 'center', short: '中心', x: 40, y: 40},
  {key: 'q_tl', short: '左上', x: 16, y: 16},
  {key: 'q_tr', short: '右上', x: 64, y: 16},
  {key: 'q_bl', short: '左下', x: 16, y: 64},
  {key: 'q_br', short: '右下', x: 64, y: 64},
];
const CARD_NAME = Object.fromEntries(CARD_LAYOUT.map(c => [c.key, c.short]));

function renderStage(container, src, options = {}) {
  container.replaceChildren();
  container.classList.add('has-image');
  const canvas = el('div', undefined, 'card-canvas');
  const img = el('img');
  img.alt = options.alt || '80×80 工卡原片预览';
  img.src = src;
  const svg = svgEl('svg', {role: 'img', 'aria-label': '工卡五点与孔径叠加'});
  cardOverlay(svg, options);
  canvas.append(img, svg);
  container.append(canvas);
}

/* ------------------------------------------------------------ 订单列表 */

async function loadOrders(selectId) {
  state.orders = await api(`${apiRoot}/orders`);
  renderOrderList();
  if (selectId) await openOrder(selectId);
}
function renderOrderList() {
  const list = $('orderList');
  list.replaceChildren();
  if (!state.orders.length) {
    list.append(el('p', '暂无焦调观测单', 'muted'));
    return;
  }
  for (const order of state.orders) {
    const button = el('button', undefined, 'order-entry' + (state.current?.id === order.id ? ' selected' : ''));
    button.type = 'button';
    const bullet = el('span', undefined, 'entry-bullet');
    const main = el('span', undefined, 'oe-main');
    main.append(el('span', order.name, 'oe-name'));
    const meta = el('small', `${fmtTime(order.created)} · ${order.return_count} 张回片`);
    main.append(meta);
    const chip = el('span', STATUS_TEXT[order.status] || order.status_label || order.status,
      `chip ${order.status}`);
    main.append(chip);
    if (order.latest_verdict) {
      const v = el('small', `最近回验：${STATUS_TEXT[order.latest_verdict.verdict] || order.latest_verdict.verdict}`);
      main.append(v);
    }
    button.append(bullet, main);
    button.addEventListener('click', safe(() => openOrder(order.id)));
    list.append(button);
  }
}

function showView(name) {
  $('emptyView').hidden = name !== 'empty';
  $('newView').hidden = name !== 'new';
  $('orderView').hidden = name !== 'order';
}

/* ------------------------------------------------------------ 新建标定 */

function showNew() {
  state.session = null;
  $('importForm').reset();
  $('stageA').replaceChildren(el('span', '选择 16 位原片后在此显示工卡叠加', 'stage-hint'));
  $('stageB').replaceChildren(el('span', '选择 16 位原片后在此显示工卡叠加', 'stage-hint'));
  $('draftAnalysis').replaceChildren();
  $('importMessage').textContent = '';
  $('importMessage').className = 'form-msg';
  showView('new');
  window.scrollTo({top: 0, behavior: 'smooth'});
}

function bindLocalPreview(input, stageId) {
  input.addEventListener('change', () => {
    const file = input.files?.[0];
    const stage = $(stageId);
    if (!file) return;
    const url = URL.createObjectURL(file);
    renderStage(stage, url, {alt: file.name});
  });
}

$('importForm').addEventListener('submit', safe(async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const files = form.elements.frame_a.files[0];
  const filesB = form.elements.frame_b.files[0];
  if (!files || !filesB) { $('importMessage').textContent = '请分别选择轴位 0 与轴位 4 的两张原片。'; return; }
  const button = $('analyzeBtn');
  setBusy(button, true);
  $('importMessage').textContent = '正在读取 16 位原值并计算五颗 W…';
  $('importMessage').className = 'form-msg';
  try {
    const data = new FormData();
    data.set('name', form.elements.name.value || '');
    data.set('axis_a', form.elements.axis_a.value || '0');
    data.set('axis_b', form.elements.axis_b.value || '4');
    data.append('frame_a', files);
    data.append('frame_b', filesB);
    const session = await api(`${apiRoot}/sessions`, 'POST', data);
    state.session = session;
    $('importMessage').textContent = '标定计算完成，请核对 W 与最佳轴位，然后保存本次观测。';
    $('importMessage').className = 'form-msg ok';
    renderDraft(session);
    $('draftAnalysis').scrollIntoView({behavior: 'smooth', block: 'start'});
  } finally {
    setBusy(button, false);
  }
}, 'importMessage'));

/* ------------------------------------------------------------ 标定分析渲染 */

function verdictBanner(decision, id) {
  const box = el('div', undefined, `verdict-banner ${decision.status}`);
  if (id) box.id = id;
  const title = el('div', undefined, 'vb-title');
  title.append(el('span', decision.headline));
  title.append(el('span', decision.status_label, `chip ${decision.status}`));
  box.append(title);
  box.append(el('div', decision.explanation, 'vb-body'));
  return box;
}

function renderDraft(session) {
  const host = $('draftAnalysis');
  host.replaceChildren();
  const analysis = session.analysis;
  const decision = analysis.decision;
  const hold = decision.status === 'hold';

  host.append(verdictBanner(decision, 'decisionBanner'));

  // 采用设置 + 复核
  const settingsCard = el('section', undefined, 'card');
  settingsCard.style.marginTop = '16px';
  settingsCard.append(el('h2', hold ? '平面设置：证据不足，本次无可锁定设置'
    : '实际采用的平面设置（正式只锁这一张平探测面）'));
  const row = el('div', undefined, 'settings-row');
  const inputs = {};
  for (const [key, label, min, max, step] of [
    ['z', 'z · 轴位基准（0–4）', 0, 4, 0.01],
    ['u', 'u · x 斜率（−1–1）', -1, 1, 0.01],
    ['v', 'v · y 斜率（−1–1）', -1, 1, 0.01],
  ]) {
    const lab = el('label', label);
    const input = el('input');
    input.type = 'number'; input.step = String(step); input.min = String(min); input.max = String(max);
    input.value = decision.settings ? decision.settings[key] : (key === 'z' ? 2 : 0);
    input.dataset.key = key;
    if (hold) input.disabled = true;
    inputs[key] = input;
    lab.append(input);
    row.append(lab);
  }
  const checkBtn = el('button', '按此设置复核', 'tool');
  checkBtn.type = 'button';
  checkBtn.disabled = hold;
  const saveBtn = el('button', hold ? '保存本次标定记录（证据不足·暂不可签）'
    : '保存本次观测（留两张原片＋标定＋设置）', 'primary');
  saveBtn.type = 'button';
  const resetBtn = el('button', '恢复推荐值', 'tool');
  resetBtn.type = 'button';
  resetBtn.disabled = hold;
  row.append(checkBtn, resetBtn, saveBtn);
  settingsCard.append(row);
  const checkResult = el('div', undefined, 'settings-result');
  settingsCard.append(checkResult);

  const collectSettings = () => ({
    z: Number(inputs.z.value), u: Number(inputs.u.value), v: Number(inputs.v.value),
  });
  const renderCheck = result => {
    checkResult.replaceChildren();
    const line = el('div', undefined, result.lockable
      ? 'cell-ok' : 'cell-bad');
    line.textContent = result.lockable
      ? `复核通过：该设置对承诺范围全部允许 f 的稳健最差偏差 ${fmt(result.worst_distance, 3)} 刻 ≤ 0.5。`
      : `复核不通过：稳健最差偏差 ${fmt(result.worst_distance, 3)} 刻 > 0.5，不能据此锁定本单承诺范围。`;
    checkResult.append(line);
    const mini = el('table', undefined, 'data');
    mini.innerHTML = '<thead><tr><th>星点</th><th>该平面轴位</th><th>最差离焦(刻)</th><th>清楚</th></tr></thead>';
    const tb = el('tbody');
    for (const [key, info] of Object.entries(result.per_star || {})) {
      const tr = el('tr');
      tr.append(el('td', CARD_NAME[key] || key));
      tr.append(el('td', fmt(info.axis, 3)));
      tr.append(el('td', fmt(info.worst_distance, 3)));
      tr.append(el('td', info.clear ? '是' : '否', info.clear ? 'cell-ok' : 'cell-bad'));
      tb.append(tr);
    }
    mini.append(tb);
    checkResult.append(mini);
  };

  checkBtn.addEventListener('click', safe(async () => {
    checkResult.textContent = '复核中…';
    const result = await api(`${apiRoot}/sessions/${session.id}/plane`, 'POST',
      {settings: collectSettings()});
    renderCheck(result);
  }));
  resetBtn.addEventListener('click', () => {
    if (decision.settings) {
      inputs.z.value = decision.settings.z; inputs.u.value = decision.settings.u; inputs.v.value = decision.settings.v;
    }
    checkResult.replaceChildren();
  });
  saveBtn.addEventListener('click', safe(async () => {
    const settings = hold ? null : collectSettings();
    if (settings && ![settings.z, settings.u, settings.v].every(Number.isFinite)) {
      toast('请填入有效的 z、u、v。'); return;
    }
    setBusy(saveBtn, true);
    try {
      const order = await api(`${apiRoot}/sessions/${session.id}/save`, 'POST',
        {name: $('importForm').elements.name.value || session.name, settings});
      toast(hold ? '标定记录已保存；证据补齐前不会生成可签单。' : '本次焦调观测已保存，刷新后可从左侧列表选回。');
      await loadOrders(order.id);
    } finally { setBusy(saveBtn, false); }
  }));
  settingsCard.append(checkResult);
  host.append(settingsCard);

  // 范围核算
  host.append(renderScopeCard(decision));

  // W 明细表
  const wCard = el('section', undefined, 'card');
  wCard.append(el('h2', '五颗星的焦宽 W 与最佳轴位（两照实读收束）'));
  wCard.append(renderWTable(analysis.stars, {draft: true}));
  wCard.append(el('p', '点击星点行查看四点净光与天空明细；读数无效的星点不计有证。', 'muted'));
  host.append(wCard);

  // 缺读提示
  if (decision.missing_stars?.length) {
    const miss = el('section', undefined, 'verdict-banner hold');
    miss.append(el('div', undefined, 'vb-title', '需要补读的星点'));
    const body = el('div', undefined, 'vb-body');
    for (const m of decision.missing_stars) body.append(el('div', `· ${m.name}：${m.issues.join('；')}`));
    miss.append(body);
    host.append(miss);
  }
}

function renderScopeCard(decision) {
  const card = el('section', undefined, 'card');
  card.append(el('h2', '三个交付范围的稳健锁定核算（对全部仍允许 f）'));
  const table = el('table', undefined, 'data');
  table.innerHTML = '<thead><tr><th>交付范围</th><th>可锁定</th><th>最优稳健最差偏差(刻)</th><th>推荐 z/u/v</th></tr></thead>';
  const tb = el('tbody');
  const rows = [
    ['detail', '中心细节照', decision.evaluation.detail],
    ['widefield', '四角宽场（整组）', decision.evaluation.widefield],
    ['both', '中心＋四角同时', decision.evaluation.both],
  ];
  for (const [, label, ev] of rows) {
    const tr = el('tr');
    tr.append(el('td', label));
    tr.append(el('td', ev.lockable ? '是' : '否', ev.lockable ? 'cell-ok' : 'cell-bad'));
    tr.append(el('td', ev.t_star === null || ev.t_star === undefined ? '—' : fmt(ev.t_star, 3),
      ev.lockable ? 'cell-ok' : 'cell-bad'));
    tr.append(el('td', ev.adopted ? `${fmt(ev.adopted.z, 2)} / ${fmt(ev.adopted.u, 2)} / ${fmt(ev.adopted.v, 2)}` : '—'));
    tb.append(tr);
  }
  table.append(tb);
  card.append(table);
  const note = el('p', '“最优稳健最差偏差”是在 z∈[0,4]、u,v∈[−1,1] 内，对每颗星标定允许的全部 f 取最差离焦后再最小化；≤0.5 才保证该范围真正清楚。', 'muted');
  card.append(note);
  return card;
}

function renderWTable(stars, options = {}) {
  const wrap = el('div');
  const table = el('table', undefined, 'data w-table');
  table.id = options.tableId || 'wTable';
  table.innerHTML = `<thead><tr>
    <th>针孔（归一坐标）</th><th>W @轴位0</th><th>W @轴位4</th>
    <th>允许最佳轴位 f（刻）</th><th>f 点估</th><th>共同标定</th></tr></thead>`;
  const tb = el('tbody');
  for (const star of stars) {
    const ra = star.readings.a;
    const rb = star.readings.b;
    const tr = el('tr', undefined, 'star-row');
    tr.dataset.key = star.key;
    const nameTd = el('td');
    nameTd.append(el('span', star.name));
    nameTd.append(el('span', `(${star.x},${star.y}) · 归一(${star.nx},${star.ny})`, 'subtext'));
    tr.append(nameTd);
    tr.append(wCell(ra));
    tr.append(wCell(rb));
    const fTd = el('td');
    if (star.f_allowed.length) {
      fTd.textContent = star.f_allowed.map(iv => `[${fmt(iv[0], 3)}, ${fmt(iv[1], 3)}]`).join(' ∪ ');
      fTd.className = 'cell-ok';
    } else {
      fTd.textContent = '无共同区间';
      fTd.className = 'cell-bad';
    }
    tr.append(fTd);
    tr.append(el('td', star.f_estimate === null ? '—' : fmt(star.f_estimate, 3)));
    const okTd = el('td');
    okTd.append(el('span', star.calibration_ok ? '成立' : '不成立',
      star.calibration_ok ? 'cell-ok' : 'cell-bad'));
    if (!star.calibration_ok) okTd.append(el('span', star.issues.join('；'), 'subtext'));
    tr.append(okTd);
    tr.addEventListener('click', () => showStarDetail(star, options));
    tb.append(tr);
  }
  table.append(tb);
  wrap.append(table);
  const detailHost = el('div', undefined, 'star-detail-host');
  detailHost.id = options.detailId || 'starDetail';
  wrap.append(detailHost);
  return wrap;
}

function wCell(reading) {
  const td = el('td');
  if (reading && reading.valid) {
    td.append(el('span', fmt(reading.w, 5), 'cell-ok'));
    td.append(el('span', `天空 ${fmt(reading.sky, 0)} · D ${fmt(reading.denominator, 0)}`, 'subtext'));
  } else {
    td.append(el('span', '缺读', 'cell-bad'));
    td.append(el('span', reading?.reason || '未读取', 'subtext'));
  }
  return td;
}

function showStarDetail(star, options) {
  const host = $(options.detailId || 'starDetail');
  host.replaceChildren();
  const card = el('section', undefined, 'card');
  card.style.marginTop = '10px';
  card.append(el('h2', `${star.name} · 四点法明细（16 位原值）`));
  for (const slot of ['a', 'b']) {
    const r = star.readings[slot];
    const block = el('div');
    block.style.margin = '8px 0';
    block.append(el('div', `轴位 ${star.axes[slot]} 刻 · ${r.valid ? `W = ${fmt(r.w, 6)}` : '无效'}`,
      r.valid ? 'cell-ok' : 'cell-bad'));
    const grid = el('div', undefined, 'probe-grid');
    const rows = [
      ['天空中位数', r.sky === null ? '—' : fmt(r.sky, 2)],
      ['孔径净光 D（r=2）', r.denominator === null ? '—' : fmt(r.denominator, 1)],
      ['四点净光 N4', r.numerator === null ? '—' : fmt(r.numerator, 1)],
      ['孔径像素', `${r.aperture_pixels}`],
      ['天空像素', `${r.sky_pixels}`],
      ['峰值 ADU', `${r.peak}`],
      ['饱和像素', `${r.saturated}`],
    ];
    for (const [k, v] of rows) {
      const item = el('div', undefined, 'probe-item');
      item.append(el('b', k)); item.append(el('span', v));
      grid.append(item);
    }
    block.append(grid);
    const probeTable = el('table', undefined, 'data');
    probeTable.innerHTML = '<thead><tr><th>探针</th><th>坐标</th><th>原值</th><th>扣天净光</th></tr></thead>';
    const ptb = el('tbody');
    for (const p of r.probes || []) {
      const tr = el('tr');
      tr.append(el('td', p.direction));
      tr.append(el('td', `(${p.x},${p.y})`));
      tr.append(el('td', p.value === null ? '越界' : `${p.value}`));
      tr.append(el('td', p.net === null ? '—' : fmt(p.net, 2)));
      ptb.append(tr);
    }
    probeTable.append(ptb);
    block.append(probeTable);
    if (r.reason) block.append(el('p', `读数状态：${r.reason}`, 'cell-bad'));
    if (options.orderId) {
      const diagRow = el('div', undefined, 'tool-row');
      const diagBtn = el('button', `查看标定照 ${slot.toUpperCase()} 的增长曲线/像素切线`, 'tool');
      diagBtn.type = 'button';
      diagBtn.addEventListener('click', () => openDiagnostics({
        kind: 'frame', oid: options.orderId, slot, key: star.key,
        title: `${star.name} · 标定照 ${slot.toUpperCase()}（轴位 ${star.axes[slot]} 刻）`,
      }));
      diagRow.append(diagBtn);
      block.append(diagRow);
    }
    card.append(block);
  }
  host.append(card);
  host.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

/* ------------------------------------------------------------ 已保存订单 */

async function openOrder(id) {
  const order = await api(`${apiRoot}/orders/${id}`);
  state.current = order;
  state.selectedReturn = null;
  renderOrderView(order);
  renderOrderList();
  showView('order');
  history.replaceState(null, '', `/focus?order=${order.id}`);
  window.scrollTo({top: 0});
  // 重开时自动展示最近一次回片的实读与状态
  const latest = order.returns?.[order.returns.length - 1];
  if (latest) {
    try { await showReturn(order.id, latest.id); }
    catch (error) { toast('回片记录读取失败：' + error.message); }
  }
}

function renderOrderView(order) {
  const host = $('orderView');
  host.replaceChildren();
  const decision = order.decision;

  const head = el('div', undefined, 'panel-head');
  const titleBox = el('div');
  const h1 = el('h1', order.name);
  titleBox.append(h1);
  const meta = el('p', `${fmtTime(order.created)} · ${order.size.a?.[0] || 80}×${order.size.a?.[1] || 80} px · 16 位线性灰度 · ` +
    (order.synthetic ? '合成练习数据' : '导入原片') + ` · 轴位 ${order.axes.a}/${order.axes.b} 刻`);
  titleBox.append(meta);
  const actions = el('div', undefined, 'tool-row');
  const jsonLink = el('a', '下载观测 JSON', 'tool');
  jsonLink.href = `${apiRoot}/orders/${order.id}/export.json`;
  const newBtn = el('button', '新建焦调单', 'tool');
  newBtn.type = 'button';
  newBtn.addEventListener('click', showNew);
  actions.append(jsonLink, newBtn);
  head.append(titleBox, actions);
  host.append(head);

  host.append(verdictBanner(decision, 'decisionBanner'));

  // 设置与范围核算
  const topGrid = el('div', undefined, 'grid-2');
  const setCard = el('section', undefined, 'card');
  setCard.append(el('h2', '实际采用的设置（已随单留档）'));
  if (order.adopted) {
    const dl = el('div', undefined, 'settings-row');
    for (const [k, label] of [['z', 'z 基准'], ['u', 'u 斜率'], ['v', 'v 斜率']]) {
      const lab = el('label', `${label}（刻/归一）`);
      const val = el('div', undefined, 'probe-item');
      val.style.minWidth = '120px';
      val.append(el('span', fmt(order.adopted[k], 4)));
      lab.append(val);
      dl.append(lab);
    }
    setCard.append(dl);
    setCard.append(el('p', `锁定依据：${order.choice_basis || '后端稳健求解'}；平面公式 axis(x,y)=z+u·x+v·y。回验时该预设不作为证据。`, 'muted'));
  } else {
    setCard.append(el('p', '本单为待证状态，没有可采用的锁定设置。', 'cell-bad'));
  }
  setCard.append(renderScopeCard(decision));
  topGrid.append(setCard);

  const calCard = el('section', undefined, 'card');
  calCard.append(el('h2', '标定实读 W 与 f 允许轴位'));
  calCard.append(renderWTable(order.analysis.stars, {tableId: 'orderWTable', detailId: 'orderStarDetail', orderId: order.id}));
  topGrid.append(calCard);
  host.append(topGrid);

  // 两张标定原片
  const framesCard = el('section', undefined, 'card');
  framesCard.append(el('h2', '两张标定原片（点击星点行可看诊断；图上为工卡 r=2 孔径与 4/6 天空环）'));
  const fg = el('div', undefined, 'grid-2');
  for (const slot of ['a', 'b']) {
    const slotCard = el('div', undefined);
    slotCard.append(el('h3', `标定照 ${slot.toUpperCase()} · 实际轴位 ${order.axes[slot]} 刻`,
      'muted' ? '' : ''));
    const stage = el('div', undefined, 'card-stage');
    renderStage(stage, `${apiRoot}/orders/${order.id}/frames/${slot}/preview.png?saturated=1`,
      {alt: `标定照 ${slot}`});
    slotCard.append(stage);
    const links = el('div', undefined, 'tool-row');
    const src = el('a', `下载 16 位原片 ${slot.toUpperCase()}`, 'tool');
    src.href = `${apiRoot}/orders/${order.id}/frames/${slot}/source.png`;
    links.append(src);
    slotCard.append(links);
    fg.append(slotCard);
  }
  framesCard.append(fg);
  host.append(framesCard);

  // 回片验片区
  host.append(renderReturnSection(order));
}

function renderReturnSection(order) {
  const card = el('section', undefined, 'card');
  card.id = 'returnSection';
  card.append(el('h2', '回片联合验片（另拍 16 位回片，从本观测选验）'));
  card.append(el('p', '只用回片五颗焦宽与原标定，枚举能说明同一平探测面的全部解释；原标定轴位与本单预设都不作回验证据，几颗各自合格也不拼成一份实装。', 'muted'));

  const form = el('form');
  form.id = 'returnForm';
  const formRow = el('div', undefined, 'settings-row');
  const nameLab = el('label', '回片名称');
  const nameInput = el('input');
  nameInput.type = 'text'; nameInput.name = 'name'; nameInput.placeholder = '例如：装机后回片';
  nameInput.style.width = '220px';
  nameLab.append(nameInput);
  const fileLab = el('label', '16 位回片 PNG/TIFF');
  const fileInput = el('input');
  fileInput.type = 'file'; fileInput.name = 'image';
  fileInput.accept = '.png,.tif,.tiff,image/png,image/tiff';
  fileLab.append(fileInput);
  const submit = el('button', '导入回片并验片', 'primary');
  submit.type = 'submit';
  formRow.append(nameLab, fileLab, submit);
  const msg = el('p', undefined, 'form-msg');
  msg.id = 'returnMessage';
  form.append(formRow, msg);
  form.addEventListener('submit', safe(async event => {
    event.preventDefault();
    if (!fileInput.files[0]) { msg.textContent = '请选择回片原片。'; return; }
    setBusy(submit, true);
    msg.textContent = '正在读取回片并枚举全部相容平面…';
    msg.className = 'form-msg';
    try {
      const data = new FormData();
      data.set('name', nameInput.value || '回片');
      data.append('image', fileInput.files[0]);
      const record = await api(`${apiRoot}/orders/${order.id}/returns`, 'POST', data);
      toast('回片验片完成：' + record.verification.verdict_label);
      const refreshed = await api(`${apiRoot}/orders/${order.id}`);
      state.current = refreshed;
      renderOrderView(refreshed);
      renderOrderList();
      await showReturn(refreshed.id, record.id);
    } finally { setBusy(submit, false); }
  }, 'returnMessage'));
  card.append(form);

  // 回片历史列表
  const listWrap = el('div');
  listWrap.style.marginTop = '14px';
  listWrap.append(el('h2', `本次观测的回片（${order.returns.length}）`));
  const list = el('div', undefined, 'return-list');
  if (!order.returns.length) list.append(el('p', '暂无回片；装好教具后导入一张另拍的 16 位回片。', 'muted'));
  for (const ret of [...order.returns].reverse()) {
    const entry = el('button', undefined, 'return-entry' + (state.selectedReturn?.id === ret.id ? ' selected' : ''));
    entry.type = 'button';
    const main = el('span', undefined, 're-main');
    main.append(el('span', ret.name, 're-name'));
    main.append(el('small', `${fmtTime(ret.created)} · ${ret.verdict_label || STATUS_TEXT[ret.verdict]}`));
    entry.append(main, el('span', STATUS_TEXT[ret.verdict] || ret.verdict, `chip ${ret.verdict}`));
    entry.addEventListener('click', safe(() => showReturn(order.id, ret.id)));
    list.append(entry);
  }
  listWrap.append(list);
  card.append(listWrap);

  const detailHost = el('div');
  detailHost.id = 'returnDetail';
  card.append(detailHost);

  if (state.selectedReturn) {
    // 由 openOrder 后显式调用；此处不自动加载
  }
  return card;
}

async function showReturn(oid, rid) {
  const record = await api(`${apiRoot}/orders/${oid}/returns/${rid}`);
  state.selectedReturn = record;
  const host = $('returnDetail');
  if (!host) return;
  host.replaceChildren();
  const v = record.verification;

  const banner = el('div', undefined, `verdict-banner ${v.verdict}`);
  banner.id = 'verdictBanner';
  const title = el('div', undefined, 'vb-title');
  title.append(el('span', v.headline || v.verdict_label));
  title.append(el('span', v.verdict_label || '', `chip ${v.verdict}`));
  banner.append(title);
  const body = el('div', undefined, 'vb-body');
  for (const reason of v.reasons || []) body.append(el('div', '· ' + reason));
  banner.append(body);
  if (v.stars_to_supplement?.length) {
    const tags = el('div', undefined, 'supplement-tags');
    for (const key of v.stars_to_supplement) {
      tags.append(el('span', '需补：' + (CARD_NAME[key] || key), 'supplement-tag'));
    }
    banner.append(tags);
  }
  host.append(banner);

  const grid = el('div', undefined, 'stage-wrap');
  const stageCard = el('section', undefined, 'card');
  stageCard.append(el('h2', `回片原片 · ${record.name}`));
  const stage = el('div', undefined, 'card-stage');
  const highlight = v.stars_to_supplement || [];
  renderStage(stage, `${apiRoot}/orders/${oid}/returns/${rid}/preview.png?saturated=1`,
    {alt: record.name, highlight});
  stageCard.append(stage);
  const links = el('div', undefined, 'tool-row');
  const src = el('a', '下载回片 16 位原片', 'tool');
  src.href = `${apiRoot}/orders/${oid}/returns/${rid}/source.png`;
  links.append(src);
  stageCard.append(links);
  grid.append(stageCard);

  const readCard = el('section', undefined, 'card');
  readCard.append(el('h2', '回片五颗实读 W'));
  readCard.append(renderReturnWTable(record));
  grid.append(readCard);
  host.append(grid);

  // 相容解释
  const exCard = el('section', undefined, 'card');
  exCard.style.marginTop = '16px';
  exCard.append(el('h2', `能说明同一实装平面的全部解释（${v.explanations?.length || 0} 个代表；` +
    `LP 组合 ${v.feasible_combo_count ?? 0} 组，网格相容 ${v.grid?.compatible ?? 0}/${v.grid?.total ?? 0}）`));
  if (v.preset_settings) {
    exCard.append(el('p', `原单预设 z=${fmt(v.preset_settings.z, 3)}、u=${fmt(v.preset_settings.u, 3)}、v=${fmt(v.preset_settings.v, 3)} 仅作留档，未参与本次枚举。`, 'muted'));
  }
  if (!v.explanations?.length) {
    exCard.append(el('p', '没有相容平面解释。', 'cell-bad'));
  }
  for (const [i, ex] of (v.explanations || []).slice(0, 12).entries()) {
    const det = el('details', undefined, 'explain-item');
    const sum = el('summary', undefined, 'explain-summary');
    const theta = ex.theta || {};
    sum.append(el('span', `解释 ${i + 1}（${ex.source === 'grid' ? '网格' : '分支LP'}）`, 'oe-name'));
    sum.append(el('span', ` z=${fmt(theta.z, 3)} u=${fmt(theta.u, 3)} v=${fmt(theta.v, 3)}`, 'muted'));
    sum.append(el('span', STATUS_TEXT[ex.status] || ex.status, `chip ${ex.status}`));
    det.append(sum);
    const t = el('table', undefined, 'data explain-table');
    t.innerHTML = '<thead><tr><th>星点</th><th>该平面轴位</th><th>离焦 d 区间(刻)</th><th>f 区间</th><th>符号</th></tr></thead>';
    const tb = el('tbody');
    for (const st of ex.stars || []) {
      const tr = el('tr');
      tr.append(el('td', CARD_NAME[st.key] || st.key));
      tr.append(el('td', fmt(st.axis, 3)));
      tr.append(el('td', st.d_range ? `[${fmt(st.d_range[0], 3)}, ${fmt(st.d_range[1], 3)}]` : '—'));
      tr.append(el('td', st.f_range ? `[${fmt(st.f_range[0], 2)}, ${fmt(st.f_range[1], 2)}]` : '—'));
      tr.append(el('td', st.sign || '—'));
      tb.append(tr);
    }
    t.append(tb);
    det.append(t);
    exCard.append(det);
  }
  host.append(exCard);
}

function renderReturnWTable(record) {
  const v = record.verification;
  const stars = (state.current?.analysis?.stars || []);
  const byKey = Object.fromEntries(stars.map(s => [s.key, s]));
  const table = el('table', undefined, 'data');
  table.innerHTML = '<thead><tr><th>针孔</th><th>回片 W</th><th>天空/净光</th><th>读数</th><th>诊断</th></tr></thead>';
  const tb = el('tbody');
  for (const card of CARD_LAYOUT) {
    const r = v.readings?.[card.key];
    const tr = el('tr');
    tr.append(el('td', card.short));
    if (r?.valid) {
      tr.append(el('td', fmt(r.w, 5), 'cell-ok'));
      tr.append(el('td', `sky ${fmt(r.sky, 0)} / D ${fmt(r.denominator, 0)}`, 'subtext'));
      tr.append(el('td', '有效', 'cell-ok'));
    } else {
      tr.append(el('td', '—'));
      tr.append(el('td', r?.reason || '缺读', 'subtext'));
      tr.append(el('td', '无效', 'cell-bad'));
    }
    const diagTd = el('td');
    const btn = el('button', '切线/曲线', 'tool');
    btn.type = 'button';
    btn.addEventListener('click', () => openDiagnostics(
      {kind: 'return', oid: state.current.id, rid: record.id, key: card.key,
       title: `回片 ${record.name} · ${card.short}针孔`}));
    diagTd.append(btn);
    tr.append(diagTd);
    tb.append(tr);
  }
  table.append(tb);
  return table;
}

/* ------------------------------------------------------------ 诊断图 */

function openDiagnostics(context) {
  state.diag = context;
  state.diagMethod = 'growth';
  $('diagTitle').textContent = context.title;
  for (const [id, method] of [['growthTab', 'growth'], ['profileTab', 'profile']]) {
    $(id).classList.toggle('current', method === 'growth');
    $(id).setAttribute('aria-pressed', String(method === 'growth'));
  }
  $('diagDialog').showModal();
  updateDiagnosticChart();
}

async function updateDiagnosticChart() {
  const ctx = state.diag;
  const chart = $('diagChart');
  chart.replaceChildren();
  chart.setAttribute('hidden', '');
  $('diagHint').textContent = '读取中…';
  let url;
  if (ctx.kind === 'frame') {
    url = `${apiRoot}/orders/${ctx.oid}/frames/${ctx.slot}/stars/${ctx.key}/diagnostics`;
  } else {
    url = `${apiRoot}/orders/${ctx.oid}/returns/${ctx.rid}/stars/${ctx.key}/diagnostics`;
  }
  const data = await api(url);
  if (state.diag !== ctx) return;
  if (state.diagMethod === 'growth') {
    $('diagHint').textContent = `${ctx.title} · 孔径增大时的净光 ADU（r=2 工卡孔径）`;
    const points = data.growth.map(r => ({x: r.radius, y: r.net})).filter(p => Number.isFinite(p.y));
    drawChart(chart, [{color: '#a9dfc2', points}], '孔径半径 / px');
  } else {
    const card = CARD_LAYOUT.find(c => c.key === ctx.key);
    $('diagHint').textContent = `${ctx.title} · 水平切线（青）与竖直切线（蓝），单位 ADU`;
    const lines = [data.shape.horizontal, data.shape.vertical].map((line, index) => ({
      color: index ? '#84b9fb' : '#a9dfc2',
      points: line.values.map((y, x) => ({
        x: x + line.start - Math.round(index ? card.y : card.x), y,
      })),
    }));
    drawChart(chart, lines, '距格心 / px');
  }
}

function drawChart(chart, series, xLabel) {
  const points = series.flatMap(line => line.points).filter(p => Number.isFinite(p.y));
  chart.toggleAttribute('hidden', !points.length);
  if (!points.length) return;
  const bounds = Object.fromEntries(['x', 'y'].map(axis => {
    const values = points.map(p => p[axis]);
    return [axis, [Math.min(...values), Math.max(...values)]];
  }));
  const scaleX = x => 52 + 495 * (x - bounds.x[0]) / (bounds.x[1] - bounds.x[0] || 1);
  const scaleY = y => 108 - 78 * (y - bounds.y[0]) / (bounds.y[1] - bounds.y[0] || 1);
  chart.append(svgEl('path', {d: 'M52 14V108H550', stroke: '#596a7d', fill: 'none'}));
  for (const line of series) {
    const projected = line.points.map(p => `${scaleX(p.x)},${scaleY(p.y)}`).join(' ');
    chart.append(svgEl('polyline', {points: projected, stroke: line.color, 'stroke-width': 2, fill: 'none'}));
  }
  const annotate = (x, y, value, anchor = 'start') =>
    chart.append(svgEl('text', {x, y, 'text-anchor': anchor, fill: '#adb9c9', 'font-size': 11}, value));
  annotate(46, 20, fmt(bounds.y[1], 0), 'end');
  annotate(46, 108, fmt(bounds.y[0], 0), 'end');
  annotate(52, 124, fmt(bounds.x[0], 0));
  annotate(550, 124, fmt(bounds.x[1], 0), 'end');
  annotate(301, 124, xLabel, 'middle');
}

$('growthTab').addEventListener('click', () => { state.diagMethod = 'growth'; updateDiagnosticChart().catch(e => toast(e.message)); });
$('profileTab').addEventListener('click', () => { state.diagMethod = 'profile'; updateDiagnosticChart().catch(e => toast(e.message)); });
document.querySelectorAll('.close-dialog').forEach(btn =>
  btn.addEventListener('click', () => btn.closest('dialog').close()));
$('diagDialog').addEventListener('click', event => {
  if (event.target === $('diagDialog')) $('diagDialog').close();
});

/* ------------------------------------------------------------ 顶部动作 */

$('newBtn').addEventListener('click', showNew);
$('emptyNew').addEventListener('click', showNew);
$('cancelNew').addEventListener('click', () => { showView(state.current ? 'order' : 'empty'); if (state.current) renderOrderView(state.current); });
$('demoBtn').addEventListener('click', safe(async () => {
  const btn = $('demoBtn');
  setBusy(btn, true);
  try {
    const order = await api(`${apiRoot}/demo`, 'POST');
    toast('已载入五针孔练习卡（标准成功场景），可直接导入回片演练验片。');
    await loadOrders(order.id);
  } finally { setBusy(btn, false); }
}));
$('emptyDemo').addEventListener('click', safe(async () => {
  const order = await api(`${apiRoot}/demo`, 'POST');
  await loadOrders(order.id);
}));

/* ------------------------------------------------------------ 启动 */

(async function init() {
  bindLocalPreview($('importForm').elements.frame_a, 'stageA');
  bindLocalPreview($('importForm').elements.frame_b, 'stageB');
  const params = new URLSearchParams(location.search);
  const selected = params.get('order');
  try {
    await loadOrders(selected || undefined);
  } catch (error) {
    toast('无法加载焦调观测列表：' + error.message);
  }
  if (!selected && !state.current) showView('empty');
})();
