'use strict';

const $ = id => document.getElementById(id);
const apiRoot = '/astro';
const state = {sheet: null, activeRole: null, demo: false};
let toastTimer;

const ROLE_LABEL = {
  open: '开口照 A+B', mask_a: 'A 口挡片', mask_b: 'B 口挡片',
  separated_a: '开封分照 A', separated_b: '开封分照 B',
};
const STATE_LABEL = {
  insufficient: '原证不足', rejected: '合不起来 · 拒签',
  ambiguous: '说不准 · 下班', confirmed: '唯一候选 · 可确证',
};
const STATE_TONE = {insufficient: 'muted', rejected: 'bad', ambiguous: 'warn', confirmed: 'good'};

const el = (tag, value, className) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
};
const fmt = (value, digits = 0) => value === null || value === undefined ? '—' : Number(value).toFixed(digits);

async function api(url, method = 'GET', data) {
  const options = {method};
  if (data instanceof FormData) options.body = data;
  else if (data !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请求失败');
  return result;
}
function announce(value, global = false) {
  if (!global) { $('status').textContent = value; return; }
  $('globalStatus').hidden = !value;
  $('globalStatus').textContent = value;
  clearTimeout(toastTimer);
  if (value) toastTimer = setTimeout(() => { $('globalStatus').hidden = true; }, 6000);
}
const safe = operation => async event => {
  try { await operation(event); }
  catch (error) { announce(error.message, true); }
};
const bind = (id, operation) => $(id).addEventListener('click', safe(operation));

async function loadList() {
  const sheets = await api(`${apiRoot}/acceptance/sheets`);
  const parent = $('sheetList');
  parent.replaceChildren();
  if (!sheets.length) {
    parent.append(el('p', '还没有验收单。', 'muted'));
    return;
  }
  for (const item of sheets) {
    const button = el('button', undefined, `entry${state.sheet && item.id === state.sheet.id ? ' selected' : ''}`);
    button.type = 'button';
    button.append(el('span', undefined, 'entry-bullet point'));
    const text = el('span');
    text.append(el('strong', item.name));
    text.append(el('small', `${STATE_LABEL[item.status] || item.status} · ${item.fixture_state === 'opened' ? '已开封' : '原封'}`));
    button.append(text);
    button.addEventListener('click', safe(async () => openSheet(item.id)));
    parent.append(button);
  }
}

async function openSheet(key) {
  state.sheet = await api(`${apiRoot}/acceptance/sheets/${key}`);
  state.demo = !!state.sheet.synthetic;
  const roles = state.sheet.photos.map(photo => photo.role);
  if (!roles.includes(state.activeRole)) state.activeRole = roles[0] || null;
  render();
}

function render() {
  const sheet = state.sheet;
  $('empty').hidden = !!sheet;
  $('desk').hidden = !sheet;
  if (!sheet) { loadList(); return; }
  $('sheetName').textContent = sheet.name;
  $('sheetFacts').textContent =
    `增益 ${sheet.gain} · 修订 ${sheet.revision} · ${sheet.fixture_state === 'opened' ? `已开封（${sheet.opened_at}）` : '夹具原封'} · 画幅 ${sheet.size[0]}×${sheet.size[1]}`;
  renderTabs();
  renderPhoto();
  renderDecision();
  renderEvidence();
  renderVerdict();
  renderActions();
  loadList();
}

function renderTabs() {
  const parent = $('photoTabs');
  parent.replaceChildren();
  for (const photo of state.sheet.photos) {
    const button = el('button', ROLE_LABEL[photo.role], 'tool');
    if (photo.role === state.activeRole) button.classList.add('current');
    button.addEventListener('click', () => { state.activeRole = photo.role; render(); });
    parent.append(button);
  }
}

function renderPhoto() {
  const photo = state.sheet.photos.find(item => item.role === state.activeRole);
  if (!photo) { $('photoView').removeAttribute('src'); $('photoReading').replaceChildren(); return; }
  $('photoView').src = `${apiRoot}/acceptance/sheets/${state.sheet.id}/photos/${photo.role}.png?v=${state.sheet.revision}`;
  $('photoTitle').textContent = photo.label;
  $('photoRole').textContent = `sha256 ${photo.source_sha256.slice(0, 12)}…`;
  const m = photo.measurement;
  const rows = [
    ['扣天空净光 (ADU)', fmt(m.net)], ['天空中位 (ADU)', fmt(m.sky, 1)],
    ['净光不确定度 σ', fmt(m.sky_error, 1)], ['孔径像素', m.source_pixels],
    ['天空像素', m.sky_pixels], ['峰值 (ADU)', fmt(m.peak)],
  ];
  $('photoReading').replaceChildren();
  for (const [label, value] of rows) {
    $('photoReading').append(el('dt', label), el('dd', String(value)));
  }
  const reason = $('photoReason');
  reason.textContent = m.usable ? '本张拍清并通过孔径检查，参加联立。' : `不参加计算：${m.reason}`;
  reason.style.color = m.usable ? 'var(--muted)' : 'var(--ochre)';
}

function renderDecision() {
  const analysis = state.sheet.analysis;
  const badge = $('stateBadge');
  badge.textContent = STATE_LABEL[analysis.status] || analysis.status;
  badge.dataset.tone = STATE_TONE[analysis.status];
  $('decisionHead').textContent = {
    insufficient: '原证不足', rejected: '不予签单', ambiguous: '交下班', confirmed: '可确证',
  }[analysis.status];
  $('decisionText').textContent = analysis.decision;
  const box = $('candidateBox');
  box.hidden = !analysis.candidate;
  if (analysis.candidate) {
    const c = analysis.candidate;
    const rows = [
      ['A 净星光', fmt(c.star_a), `${fmt(c.star_a_range[0])} – ${fmt(c.star_a_range[1])}`],
      ['B 净星光', fmt(c.star_b), `${fmt(c.star_b_range[0])} – ${fmt(c.star_b_range[1])}`],
      ['单次漏光比例 f', c.leak.toFixed(4), `${c.leak_min.toFixed(4)} – ${c.leak_max.toFixed(4)}`],
    ];
    $('candidateRows').replaceChildren();
    for (const row of rows) {
      const tr = el('tr');
      row.forEach((value, index) => tr.append(el(index === 0 ? 'th' : 'td', value)));
      $('candidateRows').append(tr);
    }
  }
}

function renderEvidence() {
  const analysis = state.sheet.analysis;
  $('evidenceRows').replaceChildren();
  for (const item of analysis.evidence) {
    const tr = el('tr');
    tr.append(el('th', ROLE_LABEL[item.role] || item.role));
    tr.append(el('td', fmt(item.net)));
    tr.append(el('td', item.predicted === null ? '—' : fmt(item.predicted)));
    tr.append(el('td', item.residual_sigma === null ? '—' : item.residual_sigma.toFixed(2)));
    $('evidenceRows').append(tr);
  }
  const present = new Set(analysis.evidence.map(item => item.role));
  const missing = [];
  if (!present.has('mask_a')) missing.push('A 口挡片照');
  if (!present.has('mask_b')) missing.push('B 口挡片照');
  $('missingNote').textContent = missing.length ? `漏拍留缺：${missing.join('、')}。漏拍口不补假片。` : '开口照与 A、B 两口挡片照均在拍。';
}

function renderVerdict() {
  const verdict = state.sheet.verdict;
  const card = $('verdictCard');
  card.hidden = !verdict;
  if (!verdict) return;
  $('verdictBadge').textContent = verdict.passed ? '两颗对上同一候选' : '核验未过';
  $('verdictRows').replaceChildren();
  for (const row of verdict.stars) {
    const tr = el('tr');
    tr.append(el('th', `针孔 ${row.star}`));
    tr.append(el('td', row.net === null ? '缺' : fmt(row.net)));
    tr.append(el('td', row.candidate_value === undefined ? '—' : fmt(row.candidate_value)));
    tr.append(el('td', row.matched ? '是' : `否${row.reason ? '：' + row.reason : ''}`));
    $('verdictRows').append(tr);
  }
  $('verdictText').textContent = verdict.passed
    ? '两颗回片值都与同一个原候选一致，开封核验确证。'
    : (verdict.reason || '等待另一颗分照回片。');
}

function renderActions() {
  const sheet = state.sheet;
  const present = new Set(sheet.photos.map(photo => photo.role));
  const head = $('sheetActions');
  head.replaceChildren();
  const body = $('uploadActions');
  body.replaceChildren();

  if (sheet.fixture_state === 'sealed') {
    for (const role of ['mask_a', 'mask_b']) {
      if (!present.has(role)) {
        const button = el('button', `补${ROLE_LABEL[role]}`);
        button.addEventListener('click', () => openPhotoDialog(role));
        body.append(button);
      }
    }
    const openButton = el('button', '本班实际开封并另拍分照', 'secondary');
    openButton.addEventListener('click', safe(async () => {
      if (!confirm('登记后夹具状态不可逆：原封照全部保留，此后只能收开封分照，不能再补挡片照。确认实际已开封？')) return;
      state.sheet = await api(`${apiRoot}/acceptance/sheets/${sheet.id}/open-fixture`, 'POST', {revision: sheet.revision});
      announce('已登记实际开封，请按工卡另拍两针孔完全分开的独立分照。');
      render();
    }));
    head.append(openButton);
  } else {
    for (const role of ['separated_a', 'separated_b']) {
      if (!present.has(role)) {
        const button = el('button', state.demo ? `补拍${ROLE_LABEL[role]}（合成）` : `收${ROLE_LABEL[role]}`);
        button.addEventListener('click', () => state.demo ? demoSeparated(role) : openPhotoDialog(role));
        body.append(button);
      }
    }
    head.append(el('span', '夹具已开封 · 只收独立分照', 'muted'));
  }
  const exportLink = document.createElement('a');
  exportLink.className = 'secondary';
  exportLink.href = `${apiRoot}/acceptance/sheets/${sheet.id}/export.json`;
  exportLink.download = '';
  exportLink.textContent = '下载验收单 JSON';
  head.append(exportLink);
}

async function demoSeparated(role) {
  const starKey = role.endsWith('a') ? 'a' : 'b';
  state.sheet = await api(`${apiRoot}/acceptance/sheets/${state.sheet.id}/demo-separated/${starKey}`,
    'POST', {revision: state.sheet.revision});
  state.activeRole = role;
  announce('合成分照已按工卡入单并重新核验。');
  render();
}

function openPhotoDialog(role) {
  const form = $('photoForm');
  form.reset();
  form.role.value = role;
  $('photoDialogTitle').textContent = `加入${ROLE_LABEL[role]}`;
  $('photoMessage').textContent = '';
  form.gain.value = state.sheet.gain;
  toggleCenterRow();
  $('photoDialog').showModal();
}

function toggleCenterRow() {
  const separated = $('photoForm').role.value.startsWith('separated_');
  $('centerRow').hidden = !separated;
  $('photoForm').x.required = separated;
  $('photoForm').y.required = separated;
}

async function submitPhoto(event) {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  try {
    const sheet = await api(`${apiRoot}/acceptance/sheets/${state.sheet.id}/photos`, 'POST', data);
    state.sheet = sheet;
    state.activeRole = form.role.value;
    $('photoDialog').close();
    announce('原证已入单，已用同一孔径工具重新扣天空并联立。');
    render();
  } catch (error) {
    $('photoMessage').textContent = error.message;
  }
}

async function submitSheet(event) {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  try {
    const sheet = await api(`${apiRoot}/acceptance/sheets`, 'POST', data);
    state.sheet = sheet;
    state.activeRole = 'open';
    state.demo = false;
    $('sheetDialog').close();
    announce('验收单已建立，开口照完成扣天空；请按工卡补挡片照。');
    render();
  } catch (error) {
    $('sheetMessage').textContent = error.message;
  }
}

async function startDemo() {
  state.sheet = await api(`${apiRoot}/acceptance/demo`, 'POST');
  state.demo = true;
  state.activeRole = 'open';
  announce('合成教具已入单：开口照 + A、B 两口挡片照，可直接看联合判定，或演练开封流程。');
  render();
}

function init() {
  bind('startDemo', startDemo);
  bind('emptyDemo', startDemo);
  bind('newSheet', () => { $('sheetForm').reset(); $('sheetMessage').textContent = ''; $('sheetDialog').showModal(); });
  $('sheetForm').addEventListener('submit', safe(submitSheet));
  $('photoForm').addEventListener('submit', safe(submitPhoto));
  $('photoForm').role.addEventListener('change', toggleCenterRow);
  document.querySelectorAll('.close-dialog').forEach(button =>
    button.addEventListener('click', () => button.closest('dialog').close()));
  loadList();
}
document.addEventListener('DOMContentLoaded', init);
