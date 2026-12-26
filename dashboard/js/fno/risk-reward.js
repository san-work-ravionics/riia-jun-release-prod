// ── Risk-Reward Setup (Feature 61): hand-entered paper trades with SL / target ──
// Page #page-rr-setup (rrs-* ids) and the read-only daily progress ledger on #page-scenarios.
import { api } from './api.js';
import { setEl } from '../shared/utils.js';
import { fmt, fmtPnl, pnlClass } from './utils.js';
import { t } from '../shared/i18n.js';
import { mkChart, destroyChart } from '../shared/charts.js';

const READ = '/api/v1/experience/fno/risk-reward';
const WRITE = '/api/v1/workflow/fno/risk-reward';
const PERIODS = ['day', 'week', 'month'];
const DASH = '—';

let _data = null;        // last overview for the setup page
let _selected = '';      // '' = new trade
let _period = 'day';      // Setup page tab (each period has its own trades)
let _progPeriod = 'day';  // Scenarios card tab
let _setupSeq = 0;
let _progSeq = 0;
let _busy = false;

const $ = id => document.getElementById(id);
const _num = v => (v == null ? DASH : fmt(v));
const _side = side => t(side === 'buy' ? 'rrs.buy' : 'rrs.sell');
const _pnl = v => (v == null ? DASH : `<span class="${pnlClass(v)}" style="color:var(--${pnlClass(v)})">${fmtPnl(v)}</span>`);
const _trade = () => (_data ? _data.trades.find(x => x.trade_id === _selected) : null);

function _points(v) {
  if (v == null) return '';
  const sign = v > 0 ? '+' : v < 0 ? '−' : '';
  return `<span style="color:var(--${pnlClass(v)})">${sign}${fmt(v)}</span>`;
}

const _riskReward = x => (x.risk_reward == null ? '' : `1 : ${x.risk_reward.toFixed(2)}`);

function _message(text, isError = false) {
  const el = $('rrs-msg');
  if (!el) return;
  el.textContent = text;
  el.style.color = isError ? 'var(--neg)' : 'var(--t2)';
}

// ── Summary + ongoing grid ───────────────────────────────────────────────────

// KPI tiles: the chosen period, bull and bear apart.
function _renderSummary() {
  const signed = v => `${v > 0 ? '+' : v < 0 ? '−' : ''}${fmt(Math.abs(v))}`;
  for (const [half, s] of [['bull', _data && _data.bull], ['bear', _data && _data.bear]]) {
    setEl(`rrs-days-${half}`, s ? String(s.days) : DASH);
    setEl(`rrs-count-${half}`, s ? String(s.trades) : DASH);
    _renderSigned(`rrs-points-${half}`, s ? s.points : null, signed);
    _renderSigned(`rrs-pnl-${half}`, s ? s.pnl : null, fmtPnl);
  }
}

function _renderSigned(id, value, format) {
  setEl(id, value == null ? DASH : format(value));
}

function _markTabs(prefix, period) {
  for (const p of PERIODS) $(`${prefix}${p}`)?.classList.toggle('active', p === period);
}

// Bull = buy trades, bear = sell trades; each half has its own grid.
const HALVES = [['bull', 'buy'], ['bear', 'sell']];

const _GREEN = '#1a6b3c';
const _RED = '#9b1c1c';
const _SL = '#92480A';

// Close price, the stop-loss of each trade, and a triangle at every buy (▲) and sell (▼).
function _chartConfig(rows) {
  const closes = new Map((_data ? _data.bars : []).map(b => [b.date, b.close]));
  const labels = [...new Set([...closes.keys(), ...rows.map(r => r.date)])].sort();
  const marks = (action, label, color, rotation) => ({
    label, data: rows.filter(r => r.level != null && r.action === action).map(r => ({ x: r.date, y: r.level })),
    showLine: false, pointStyle: 'triangle', rotation, pointRadius: 7, pointHoverRadius: 9,
    borderColor: color, backgroundColor: color, pointBackgroundColor: color, pointBorderColor: color, order: 0,
  });
  const stops = [...new Set(rows.map(r => r.trade_id))].map(id => ({
    label: t('rrs.stop_loss'), data: rows.filter(r => r.trade_id === id && r.sl != null).map(r => ({ x: r.date, y: r.sl })),
    borderColor: _SL, backgroundColor: _SL, borderWidth: 1.5, borderDash: [5, 3], stepped: true, pointRadius: 0, order: 1,
  }));
  return {
    type: 'line',
    data: { labels, datasets: [
      { label: t('rrs.close'), data: labels.map(d => closes.get(d) ?? null), borderColor: '#8C877A',
        backgroundColor: '#8C877A', borderWidth: 1.5, pointRadius: 0, spanGaps: true, order: 2 },
      ...stops,
      marks('Buy', `▲ ${t('rrs.buy')}`, _GREEN, 0),
      marks('Sell', `▼ ${t('rrs.sell')}`, _RED, 180),
    ] },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { position: 'top', labels: {
        usePointStyle: true, boxWidth: 24,
        // one "Stop-loss" entry however many trades there are
        filter: (item, chart) => chart.datasets.findIndex(d => d.label === item.text) === item.datasetIndex,
      } } },
      scales: { x: { ticks: { maxTicksLimit: 6 } } },
    },
  };
}

function _renderHalves(rows) {
  const sides = new Map((_data ? _data.trades : []).map(x => [x.trade_id, x.side]));
  for (const [half, side] of HALVES) {
    const mine = rows ? rows.filter(r => sides.get(r.trade_id) === side) : null;
    _renderLedger(`rrs-ledger-${half}`, mine);
    if (mine && _data && _data.bars.length) mkChart(`rrs-chart-${half}`, _chartConfig(mine));
    else destroyChart(`rrs-chart-${half}`);
  }
}

// ``visible`` rows show; more scroll under the sticky header.
function _limitRows(bodyId, visible) {
  const extra = $(bodyId)?.children?.[visible];
  const wrap = $(`${bodyId}-wrap`);
  if (wrap) wrap.style.maxHeight = extra ? `${extra.offsetTop}px` : 'none';
}

// ── Text entry ─────────────────────────────────────────────────────────────
// e.g. "buy 23664 31-Dec-2024 sl 23460 target 24147 qty 1". Anything not understood is rejected.

const _MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
const _NUM = '(\\d+(?:\\.\\d+)?)';

export function parseEntry(input) {
  let rest = ` ${input.toLowerCase().replace(/(\d),(?=\d{3})/g, '$1')} `;
  const take = re => {
    const m = rest.match(re);
    if (m) rest = rest.replace(m[0], ' ');
    return m;
  };
  const out = { side: null, level: null, date: null, sl: null, target: null, qty: null };
  const iso = take(/\b(\d{4})-(\d{2})-(\d{2})\b/);
  if (iso) out.date = iso[0];
  else {
    const d = take(new RegExp(`\\b(\\d{1,2})[\\s/-]*(${_MONTHS.join('|')})[a-z]*[\\s/-]*(\\d{4})\\b`));
    if (d) out.date = `${d[3]}-${String(_MONTHS.indexOf(d[2]) + 1).padStart(2, '0')}-${d[1].padStart(2, '0')}`;
  }
  const value = words => {
    const m = take(new RegExp(`\\b(?:${words})\\s*[:=@]?\\s*${_NUM}\\b`));
    return m ? Number(m[1]) : null;
  };
  out.sl = value('stop[\\s-]?loss|stop|sl');
  out.target = value('target|tgt');
  out.qty = value('quantity|qty');
  const act = take(new RegExp(`\\b(buy|sell)\\b(?:\\s*(?:at\\b|@)?\\s*${_NUM}\\b)?`));
  if (act) {
    out.side = act[1];
    out.level = act[2] == null ? null : Number(act[2]);
  }
  out.unknown = rest.replace(/\b(on|at)\b|[,;@]/g, ' ').trim().replace(/\s+/g, ' ');
  return out;
}

// The revision in force on ``day`` (revisions are oldest first).
function _inForce(trade, day) {
  let rev = null;
  for (const r of trade.revisions) {
    if (r.effective_date > day) break;
    rev = r;
  }
  return rev;
}

// Levels / close are locked only by a stored exit; an SL / target exit is derived and can be corrected.
const _locked = trade => !!trade && !trade.is_open && !trade.exit_reason;

function _setButtons() {
  const trade = _trade();
  $('rrs-save').disabled = _busy || _locked(trade) || !_data;
  $('rrs-delete').disabled = _busy;
  $('rrs-delete').style.display = trade ? '' : 'none';
}

// ── Game: the page shows prices up to the game day; Next reveals one more ───

const _dayKey = () => `rrs_game_day_${_period}`;
const _dowKey = () => `rrs_dow_day_${_period}`;
let _auto = false;   // generated trades: the whole period shows unless a replay is running
const _storeKey = () => (_auto ? _dowKey() : _dayKey());

// The saved day, else where the latest trade stands; with no trades, the start date.
async function _gameDay() {
  const full = await api(`${READ}?period=${_period}`);
  _auto = full.auto;
  if (_auto) return localStorage.getItem(_dowKey()) || full.as_of || full.start_date;
  if (!full.trades.length) return full.start_date;
  const latest = full.trades.reduce((a, b) => (b.trade_no > a.trade_no ? b : a));
  const saved = localStorage.getItem(_dayKey());
  if (saved && saved >= latest.entry_date) return saved;
  return latest.exit_date || latest.entry_date;
}

function _renderDay() {
  const bar = _data ? _data.bars[_data.bars.length - 1] : null;
  setEl('rrs-day', bar
    ? `<strong>${bar.date}</strong> · ${t('rrs.open')} ${_num(bar.open)} · ${t('rrs.high')} ${_num(bar.high)} · ${t('rrs.low')} ${_num(bar.low)} · ${t('rrs.close')} ${_num(bar.close)}`
    : DASH);
  const entry = $('rrs-entry');
  if (entry) entry.style.display = _auto ? 'none' : '';
  for (const id of ['rrs-restart', 'rrs-all']) if ($(id)) $(id).style.display = _auto ? '' : 'none';
  const next = $('rrs-next');
  if (next) next.disabled = _busy || !(_data && _data.next_date);
}

// Replay from the first day, or go back to the whole period.
export function rrsRestart() {
  if (_busy || !_data) return undefined;
  localStorage.setItem(_dowKey(), _data.start_date);
  _message('');
  return loadRrSetup();
}

export function rrsShowAll() {
  if (_busy) return undefined;
  localStorage.removeItem(_dowKey());
  _message('');
  return loadRrSetup();
}

export async function rrsNext() {
  if (_busy || !_data || !_data.next_date) return;
  _busy = true;
  _setButtons();
  _renderDay();
  const open = _data.trades.filter(x => x.is_open).map(x => x.trade_id);
  localStorage.setItem(_storeKey(), _data.next_date);
  try {
    await loadRrSetup();
    const closed = (_data ? _data.trades : []).filter(x => !x.is_open && open.includes(x.trade_id));
    _message(closed.map(x => {
      const points = (x.exit_price - x.entry_price) * (x.side === 'buy' ? 1 : -1);
      return `${t('rrs.trade_no')} ${x.trade_no} ${t('rrs.closed')}: ${points > 0 ? '+' : ''}${fmt(points)}. ${_auto ? '' : t('rrs.take_next')}`;
    }).join(' '));
  } finally {
    _busy = false;
    _setButtons();
    _renderDay();
  }
}

export async function loadRrSetup() {
  const seq = ++_setupSeq;
  _markTabs('rrs-tab-', _period);
  let data = null;
  let ledger = null;
  try {
    const day = await _gameDay();
    if (!_auto) localStorage.setItem(_dayKey(), day);
    [data, ledger] = await Promise.all([api(`${READ}?period=${_period}&as_of=${day}`),
      api(`${READ}/progress?period=${_period}&as_of=${day}`)]);
  } catch (e) {
    data = null;
  }
  if (seq !== _setupSeq) return;
  _data = data || null;
  _renderHalves(ledger ? ledger.rows : null);
  _renderSummary();
  if (!_trade()) _selected = '';
  _setButtons();
  _renderDay();
}

export function rrsSetPeriod(period) {
  if (_busy || period === _period) return undefined;
  _period = period;
  _selected = '';
  _data = null;
  _message('');
  return loadRrSetup();
}

// Click a trade row to work on it; click it again to go back to a new trade.
export function rrsSelectTrade(tradeId) {
  _selected = tradeId === _selected ? '' : tradeId;
  const trade = _trade();
  _message(trade ? `${t('rrs.trade_no')} ${trade.trade_no}` : '');
  _setButtons();
}

// ── Writes ───────────────────────────────────────────────────────────────────

async function _write(doneKey, action) {
  if (_busy) return;
  _busy = true;
  _setButtons();
  _message('');
  try {
    await action();
    $('rrs-text').value = '';
    await loadRrSetup();
    _message(t(doneKey));
  } catch (e) {
    _message(e.message, true);
  } finally {
    _busy = false;
    _setButtons();
  }
}

// The open trade that SL / target text without a price belongs to, when only one fits.
function _onlyOpen(e) {
  if (e.level != null || (e.sl == null && e.target == null) || !_data) return null;
  const open = _data.trades.filter(x => x.is_open && (!e.side || x.side === e.side));
  return open.length === 1 ? open[0] : null;
}

// A price with buy / sell is a new trade (on a picked trade the opposite action closes it);
// SL / target alone updates the picked trade, or the only open one.
export function rrsSave() {
  let trade = _trade();
  if (!_data || _locked(trade)) return undefined;
  const e = parseEntry($('rrs-text').value);
  let date = e.date || _data.today;
  const fail = key => _message(t(key), true);
  if (e.unknown) return _message(`${t('rrs.not_understood')} ${e.unknown}`, true);
  trade = trade || _onlyOpen(e);
  if (e.target != null && (trade ? trade.side : e.side) === 'buy') return fail('rrs.auto_target');
  if (!trade) {
    if (e.level == null && (e.sl != null || e.target != null)) return fail('rrs.pick_trade');
    if (!e.side || e.level == null) return fail('rrs.need_action');
    return _write('rrs.saved', async () => {
      const res = await api(`${WRITE}/trades`, 'POST', {
        instrument: _data.instrument,
        period: _period,
        side: e.side,
        entry_date: date,
        entry_price: e.level,
        quantity: e.qty ?? 1,
        levels: { sl: e.sl, target: e.target },
      });
      _selected = res.trade_id;
    });
  }
  if (e.side && e.side !== trade.side) {
    if (e.level == null || e.sl != null || e.target != null) return fail('rrs.need_exit');
    return _write('rrs.closed_msg', () => api(`${WRITE}/trades/${trade.trade_id}/close`, 'POST',
      { exit_date: date, exit_price: e.level }));
  }
  if (e.level != null || e.qty != null || (e.sl == null && e.target == null)) return fail('rrs.need_levels');
  if (!e.date) date = _data.next_date || _data.today;
  const rev = _inForce(trade, date);
  return _write('rrs.saved', () => api(`${WRITE}/trades/${trade.trade_id}/levels`, 'PUT',
    { effective_date: date, sl: e.sl ?? rev?.sl ?? null,
      target: trade.side === 'buy' ? null : (e.target ?? rev?.target ?? null) }));
}

export function rrsDeleteTrade() {
  const trade = _trade();
  if (!trade || !confirm(t('rrs.confirm_delete'))) return undefined;
  return _write('rrs.deleted', async () => {
    await api(`${WRITE}/trades/${trade.trade_id}`, 'DELETE');
    _selected = '';
  });
}

// ── Scenarios page: read-only ledger per period ──────────────────────────────

const _ACTION = { Buy: 'rrs.buy', Sell: 'rrs.sell', Hold: 'rrs.hold' };

export async function loadRrProgress() {
  const seq = ++_progSeq;
  _markTabs('rrs-prog-tab-', _progPeriod);
  let rows = null;
  try {
    const data = await api(`${READ}/progress?period=${_progPeriod}`);
    rows = data.rows;
  } catch (e) {
    rows = null;
  }
  if (seq !== _progSeq) return;
  _renderLedger('rrs-prog-table', rows);
}

// Shared by the Setup page tab and the Scenarios card.
function _renderLedger(id, rows) {
  if (!rows || !rows.length) {
    setEl(id, `<tr><td colspan="9">${rows ? t('rrs.no_trades_any') : DASH}</td></tr>`);
    if (id.startsWith('rrs-ledger')) _limitRows(id, 7);
    return;
  }
  const pick = id.startsWith('rrs-ledger');
  setEl(id, [...rows].reverse().map(r => `<tr${pick ? ` onclick="rrsSelectTrade('${r.trade_id}')" style="cursor:pointer"` : ''}>
    <td>${r.date}</td><td>${r.trade_no}</td><td>${t(_ACTION[r.action])}</td>
    <td>${r.level == null ? '' : fmt(r.level)}</td>
    <td>${_num(r.sl)}</td>
    <td>${_num(r.target)}</td>
    <td>${r.level != null && r.points == null ? '' : _num(r.open)}</td><td>${_riskReward(r)}</td>
    <td>${_points(r.points)}</td>
  </tr>`).join(''));
  if (pick) _limitRows(id, 7);
}

export function rrsSetProgPeriod(period) {
  _progPeriod = period;
  return loadRrProgress();
}
