// ── FnO Experiment — summary page: one panel per experiment; a click opens that experiment's page ──────

import { setEl, pageInputs, headline, fetchBacktest, fmtSignedRs, fmtPct, pnlColor, summaryFromEntries } from './experiment-common.js';
import { INTRADAY_PATH } from './experiment.js';
import { GAPS_PATH } from './experiment-gaps.js';
import { BN_INTRADAY_PATH } from './banknifty-experiment.js';
import { BN_GAPS_PATH } from './banknifty-experiment-gaps.js';
import { openExpTab } from './experiment-tabs.js';
import { api } from './api.js';
import { fmt } from './utils.js';

const EXPERIMENTS = [
  { key: 'intraday',    prefix: 'exp',   path: INTRADAY_PATH,    und: 'nifty', tab: 'intraday', label: 'Nifty Intraday' },
  { key: 'gaps',        prefix: 'gap',   path: GAPS_PATH,        und: 'nifty', tab: 'gaps', label: 'Nifty Gaps' },
  { key: 'bn-intraday', prefix: 'bnexp', path: BN_INTRADAY_PATH, und: 'banknifty', tab: 'intraday', label: 'BankNifty Intraday' },
  { key: 'bn-gaps',     prefix: 'bngap', path: BN_GAPS_PATH,     und: 'banknifty', tab: 'gaps', label: 'BankNifty Gaps' },
];

let _source = 'nse';
const _cache = {};

function _stat(label, val, color) {
  return `<div class="exs-stat"><div class="kpi-val"${color ? ` style="color:${color}"` : ''}>${val}</div><div class="kpi-sub">${label}</div></div>`;
}

function _panelBody(ex, data) {
  if (data.error) return `<div style="color:#dc2626;font-size:12px">${data.error}</div>`;
  const { capital, target, sl } = pageInputs(ex.prefix);
  const isGaps = ex.key === 'gaps' || ex.key === 'bn-gaps';

  let s, footer;
  if (_source === 'all' || !data.entries?.length) {
    s = data.summary;
    const h = headline(s, capital);
    const exitNote = isGaps
      ? `${s.exits_at_open} exits at the open · avg ${s.avg_days_held.toFixed(2)} days held`
      : `${s.time_exits} closed at 3 PM`;
    footer = `${s.period} · target ${target}% · SL ${sl}% · ${exitNote} · ${h.realPct}% on real NSE prices`;
  } else {
    const filtered = _source === 'nse'
      ? data.entries.filter(e => e.price_source === 'nse')
      : data.entries.filter(e => e.price_source !== 'nse');
    s = summaryFromEntries(filtered);
    footer = `${data.summary.period} · target ${target}% · SL ${sl}% · ${filtered.length} of ${data.entries.length} trades · ${_source.toUpperCase()} prices`;
  }

  const h = headline(s, capital);
  return `
    <div class="exs-stats">
      ${_stat('total P&L', fmtSignedRs(s.total_pnl), pnlColor(s.total_pnl))}
      ${_stat(`return on ₹${capital.toLocaleString('en-IN')}`, fmtPct(h.ret), pnlColor(h.ret))}
      ${_stat(`${s.wins}W / ${s.losses}L`, `${s.win_rate_pct}%`, s.win_rate_pct >= 50 ? '#16a34a' : '#dc2626')}
      ${_stat('trades', s.total_trades)}
      ${_stat('avg per trade', fmtSignedRs(s.avg_pnl), pnlColor(s.avg_pnl))}
      ${_stat('target / SL hits', `${s.target_hits} / ${s.sl_hits}`)}
    </div>
    <div class="kpi-sub" style="margin-top:10px">${footer}</div>`;
}

function _setActiveTab() {
  document.querySelectorAll('.exs-tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === _source));
}

function _render() {
  EXPERIMENTS.forEach(ex => {
    const data = _cache[ex.key];
    if (data) setEl(`exs-${ex.key}-body`, _panelBody(ex, data));
  });
  _setActiveTab();
}

// Dow Theory panels: one row per period, bull and bear apart.
const DOW = { nifty: 'NIFTY', banknifty: 'BANKNIFTY' };
const PERIODS = [['day', 'Day'], ['week', 'Week'], ['month', 'Month']];

function _points(v) {
  if (v == null) return '—';
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${fmt(Math.abs(v))}`;
}

async function _loadDow(und) {
  const id = `exs-dow-${und}-body`;
  setEl(id, '<div class="kpi-sub">Loading...</div>');
  try {
    const data = await Promise.all(PERIODS.map(([p]) =>
      api(`/api/v1/experience/fno/risk-reward?instrument=${DOW[und]}&period=${p}`)));
    const stats = [['bull', 'Bull'], ['bear', 'Bear']].flatMap(([key, side]) => data.map((d, i) => {
      const x = d[key];
      return _stat(`${PERIODS[i][1]} ${side} · ${x.trades} trades`, _points(x.points),
        x.points == null ? '' : pnlColor(x.points));
    })).join('');
    setEl(id, `<div class="exs-stats">${stats}</div>
      <div class="kpi-sub" style="margin-top:10px">${data[0].start_date} to ${data[0].as_of} · points, before costs</div>`);
  } catch (e) {
    setEl(id, `<div style="color:#dc2626;font-size:12px">${e.message}</div>`);
  }
}

export async function loadExperimentSummary() {
  Object.keys(DOW).forEach(_loadDow);
  EXPERIMENTS.forEach(ex => setEl(`exs-${ex.key}-body`, '<div class="kpi-sub">Loading backtest...</div>'));
  _setActiveTab();
  await Promise.all(EXPERIMENTS.map(async ex => {
    const data = await fetchBacktest(ex.prefix, ex.path);
    _cache[ex.key] = data;
    setEl(`exs-${ex.key}-body`, _panelBody(ex, data));
  }));
}

export function setExsSummarySource(src) {
  _source = src;
  _render();
}

/** Panel click → the experiment's own page (through its sidebar item, so the nav highlight follows). */
export function openExperiment(key) {
  const ex = EXPERIMENTS.find(e => e.key === key);
  openExpTab(ex.und, ex.tab);
}
