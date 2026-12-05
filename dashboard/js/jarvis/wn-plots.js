// Jarvis — What I Need: ONE monthly chart, expected flow against actual (cumulative %, month ends) for the
// selected instrument, or for every held instrument of the selected region panel.  Each instrument has one colour:
// actual solid, expected dashed.  Data: wn-model.js monthlyPlot.  The card is not .chart-wrap, so clicks stay on
// the page instead of opening the shared chart modal.
import { mkChart, destroyChart, C } from '../shared/charts.js';
import { esc } from './esc.js?v=3';
import { t } from './copy.js?v=27';
import { fmtDate, fmtNum, isNum } from './format.js?v=3';

const CHART_ID = 'jv-wn-plot';
const PALETTE = [C.run, C.warn, C.mon, C.build, C.danger, C.t3];

export function clearPlots() {
  destroyChart(CHART_ID);
  const box = document.getElementById('jv-wn-plots');
  if (box) box.innerHTML = '';
}

const _ds = (label, data, color, extra = {}) => ({
  label, data, borderColor: color, backgroundColor: 'transparent', borderWidth: 2, tension: 0.2, spanGaps: true,
  pointRadius: 3, pointBackgroundColor: color, ...extra,
});

// title: what is plotted (an instrument or a region); plot: monthlyPlot() result
export function renderPlots(title, plot) {
  clearPlots();
  const box = document.getElementById('jv-wn-plots');
  if (!box) return;
  const head = `<div class="chart-title">${esc(t('wn.plot.title', { what: title }))} `
    + `<span style="font-weight:400;color:var(--t3);font-size:11px">${esc(t('wn.plot.sub'))}</span></div>`;
  if (!plot || !plot.months.length || !plot.lines.length) {
    box.innerHTML = `${head}<p class="jv-muted">${esc(t('wn.plot.no_monthly'))}</p>`;
    return;
  }
  box.innerHTML = `${head}<div class="chart-box" style="height:280px"><canvas id="${CHART_ID}"></canvas></div>`;
  const single = plot.lines.length === 1;
  const sets = [];
  plot.lines.forEach((l, n) => {
    const color = PALETTE[n % PALETTE.length];
    sets.push(_ds(single ? t('wn.plot.actual') : `${l.id} ${t('wn.plot.actual_short')}`, l.actual, color));
    sets.push(_ds(single ? t('wn.plot.expected') : `${l.id} ${t('wn.plot.expected_short')}`, l.expected, color,
      { borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 }));
  });
  const pct = v => `${fmtNum(v, 1)}%`;
  mkChart(CHART_ID, {
    type: 'line',
    data: { labels: plot.months.map(fmtDate), datasets: sets },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { position: 'bottom', labels: { font: { family: C.mono, size: 10 }, boxWidth: 12 } },
        tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${isNum(ctx.raw) ? pct(ctx.raw) : '—'}` } },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: { family: C.mono, size: 9 }, maxRotation: 0, autoSkip: true } },
        y: { grid: { color: 'rgba(0,0,0,.05)' }, ticks: { font: { family: C.mono, size: 10 }, callback: v => pct(v) } },
      },
    },
  });
}
