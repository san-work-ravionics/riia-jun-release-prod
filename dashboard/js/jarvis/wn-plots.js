// Jarvis — What I Need: the row of six small plan-vs-reality plots (Portfolio, Investment, Index, Equity,
// Commodities, Alternate).  The plans of the selected region(s) are added together in EUR (wn-model.js
// combinedSeries).  Ages run from the start age to the retirement age; milestone ages (every 5 years and at
// retirement) are marked.  Clicking a plot selects its investment type (what-i-need.js listens on the row); the
// selected plot has the .sel border, and a selected instrument's line is drawn bold in its type's plot.
// The cards are not .chart-wrap, so a click selects instead of opening the shared chart modal.
import { mkChart, destroyChart, C } from '../shared/charts.js';
import { esc } from './esc.js?v=3';
import { t } from './copy.js?v=23';
import { fmtMoney, isNum } from './format.js?v=3';
import { isMilestone, TYPES } from './wn-model.js?v=4';

const PALETTE = [C.mon, C.warn, C.build, C.t3, C.danger];
const CCY = 'EUR';
const TITLE = { overall: 'wn.plot.overall', invest: 'wn.plot.invest', idx: 'wn.label.idx', eq: 'wn.label.eq', com: 'wn.label.com', alt: 'wn.label.alt' };
let _ids = [];

export function clearPlots() {
  _ids.forEach(destroyChart);
  _ids = [];
  const box = document.getElementById('jv-wn-plots');
  if (box) box.innerHTML = '';
}

const _ds = (label, data, color, extra = {}) => ({
  label, data, borderColor: color, backgroundColor: 'transparent', borderWidth: 2, tension: 0.2, spanGaps: true,
  pointRadius: 0, pointBackgroundColor: color, ...extra,
});

const _milestoneRadius = (ages, now, ret) => ages.map(a => (isMilestone(a, now, ret) ? 3 : 0));

// compact: no legend (the tooltip names each line), few ticks
function _cfg(labels, datasets) {
  const money = v => fmtMoney(v, CCY);
  return {
    type: 'line',
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${isNum(ctx.raw) ? money(ctx.raw) : '—'}` } },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: { family: C.mono, size: 8 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 4 } },
        y: { grid: { color: 'rgba(0,0,0,.05)' }, ticks: { font: { family: C.mono, size: 8 }, maxTicksLimit: 4, callback: v => money(v) } },
      },
    },
  };
}

// actual today as a single marker at the start age
function _actualDataset(ages, now, actualNow) {
  return _ds(t('wn.plot.actual'), ages.map(a => (a === now && isNum(actualNow) ? actualNow : null)), C.build,
    { showLine: false, pointStyle: 'triangle', pointRadius: 6 });
}

function _datasets(type, series, inst) {
  const { now, ret, actualNow } = series;
  if (type === 'overall') {
    const o = series.overall;
    return [
      _ds(t('wn.plot.planned'), o.planned, C.run, { pointRadius: _milestoneRadius(o.ages, now, ret) }),
      _ds(t('wn.plot.savings'), o.savings, C.t4, { borderDash: [5, 4], borderWidth: 1.5 }),
      _actualDataset(o.ages, now, actualNow),
    ];
  }
  if (type === 'invest') {
    const iv = series.invest;
    return [
      _ds(t('wn.plot.value'), iv.value, C.run, { pointRadius: _milestoneRadius(iv.ages, now, ret) }),
      _ds(t('wn.plot.put_in'), iv.putIn, C.t4, { borderDash: [5, 4], borderWidth: 1.5 }),
      _actualDataset(iv.ages, now, actualNow),
    ];
  }
  const b = series.buckets[type];
  const sets = [_ds(t('wn.plot.planned'), b.planned, C.run, { pointRadius: _milestoneRadius(b.ages, now, ret) })];
  b.instruments.forEach((i, n) => {
    const focus = inst && i.id === inst;
    sets.push(_ds(`${i.id} ${t('wn.plot.expected')}`, i.values, PALETTE[n % PALETTE.length], {
      borderWidth: focus ? 3 : 1.2, borderDash: focus ? [] : [3, 3],
      borderColor: inst && !focus ? 'rgba(140,135,122,.35)' : PALETTE[n % PALETTE.length],
    }));
  });
  return sets;
}

const _hasPlan = (type, series) => {
  if (type === 'overall' || type === 'invest') return true;
  const b = series.buckets[type];
  return !!(b && b.ages.length && b.planned.some(v => isNum(v) && v > 0));
};

// series: wn-model.js combinedSeries (EUR) for the selected region(s); sel = { type, inst }
export function renderPlots(series, sel = {}) {
  clearPlots();
  const box = document.getElementById('jv-wn-plots');
  if (!box || !series) return;
  const ages = series.overall.ages;
  box.innerHTML = TYPES.map(type => {
    const body = _hasPlan(type, series)
      ? `<div class="chart-box" style="height:120px"><canvas id="jv-wn-plot-${type}"></canvas></div>`
      : `<p class="jv-muted" style="height:120px;margin:0">${esc(t('wn.plot.not_planned'))}</p>`;
    return `<div class="jv-wn-plot${sel.type === type ? ' sel' : ''}" data-type="${type}" role="button" tabindex="0">
      <div class="chart-title">${esc(t(TITLE[type]))}</div>${body}</div>`;
  }).join('');
  for (const type of TYPES) {
    if (!_hasPlan(type, series)) continue;
    const id = `jv-wn-plot-${type}`;
    _ids.push(id);
    mkChart(id, _cfg(ages, _datasets(type, series, sel.type === type ? sel.inst : null)));
  }
}
