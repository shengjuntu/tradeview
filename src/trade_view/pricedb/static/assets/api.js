// 统一价格库 · 前端公共方法
const API = '/pricedb/api';
function requestHeaders() {
  const key = sessionStorage.getItem('tradeview_api_key');
  return key ? {'X-API-Key': key} : {};
}

async function jget(path, params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') qs.set(k, v);
  });
  const r = await fetch(`${API}${path}${qs.toString() ? '?' + qs : ''}`, {headers: requestHeaders()});
  if (!r.ok) throw new Error(`${path} ${r.status}: ${(await r.text()).slice(0, 300)}`);
  return r.json();
}

async function jpost(path, params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') qs.set(k, v);
  });
  const r = await fetch(`${API}${path}${qs.toString() ? '?' + qs : ''}`, { method: 'POST', headers: requestHeaders() });
  const body = await r.text();
  if (!r.ok) throw new Error(`${path} ${r.status}: ${body.slice(0, 300)}`);
  return JSON.parse(body);
}

const fmt = (x, d = 2) => (x === null || x === undefined || Number.isNaN(x))
  ? '—' : Number(x).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
const pct = (x, d = 1) => (x === null || x === undefined || Number.isNaN(x))
  ? '—' : `${x > 0 ? '+' : ''}${Number(x).toFixed(d)}%`;
const cls = (x) => (x === null || x === undefined) ? '' : (x >= 0 ? 'up' : 'down');
const FREQ_LABEL = { D: '日频', M: '月频', A: '年频', Q: '季频' };
const ALIGN_LABEL = { raw: '原始', m: '按月', q: '按季', a: '按年' };
const TRANSFORM_LABEL = { none: '原值', index: '归一(=100)', yoy: '同比%', mom: '环比%' };

function navActive(href) {
  document.querySelectorAll('nav a').forEach(a => {
    if (a.getAttribute('href') === '/pricedb' + href) a.classList.add('active');
  });
}

// series_id 'ak.fut:CU.close' → 展示用短标签
function shortLabel(s) {
  const [src, rest] = (s.id || '').split(':');
  const [code, field] = (rest || '').split('.');
  return `${code}${field && field !== 'monthly' && field !== 'annual' ? '.' + field : ''}`;
}
