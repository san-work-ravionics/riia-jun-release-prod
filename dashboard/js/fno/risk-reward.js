// ── Risk-Reward Setup (Feature 61): hand-entered paper trades with SL / target ──
// Page #page-rr-setup (rrs-* ids) and the read-only daily progress ledger on #page-scenarios.
import { api } from './api.js';
import { setEl } from '../shared/utils.js';
import { fmt, fmtPnl, pnlClass } from './utils.js';
import { t } from '../shared/i18n.js';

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
const _numOrNull = id => ($(id).value === '' ? null : Number($(id).value));
const _side = side => t(side === 'buy' ? 'rrs.buy' : 'rrs.sell');
const _pnl = v => (v == null ? DASH : `<span class="${pnlClass(v)}" style="color:var(--${pnlClass(v)})">${fmtPnl(v)}</span>`);
const _trade = () => (_data ? _data.trades.find(x => x.trade_id === _selected) : null);

function _points(v) {
  if (v == null) return '';
  const sign = v > 0 ? '+' : v < 0 ? '−' : '';
  return `<span style="color:var(--${pnlClass(v)})">${sign}${fmt(v)}</span>`;
}

const _riskReward = x => (x.risk_reward == null ? '' : `1 : ${x.risk_reward.toFixed(2)}`);

function _setValue(id, value) {
  const el = $(id);
  if (el) el.value = value == null ? '' : value;
}

function _option(value, label, selected) {
  return `<option value="${value}"${value === selected ? ' selected' : ''}>${label}</option>`;
}

function _tradeLabel(x) {
  const closed = x.is_open ? '' : ` (${t('rrs.closed')})`;
  return `#${x.trade_no} · ${x.entry_date} · ${_side(x.side)} ${_num(x.quantity)} @ ${_num(x.entry_price)}${closed}`;
}

function _message(text, isError = false) {
  const el = $('rrs-msg');
  if (!el) return;
  el.textContent = text;
  el.style.color = isError ? 'var(--neg)' : 'var(--t2)';
}

// ── Summary + ongoing grid ───────────────────────────────────────────────────

const _count = v => (v == null ? DASH : String(v));

// KPI tiles = all periods.
function _renderSummary() {
  const s = _data ? _data.total : null;
  setEl('rrs-open', s ? String(s.open_trades) : DASH);
  setEl('rrs-close', _data ? _num(_data.last_close) : DASH);
  setEl('rrs-asof', (_data && _data.as_of) || DASH);
  const pnl = s ? s.unrealised_pnl : null;
  const tile = $('rrs-upnl');
  if (tile) tile.className = `kpi-value${pnl == null ? '' : ` ${pnlClass(pnl)}`}`;
  setEl('rrs-upnl', pnl == null ? DASH : fmtPnl(pnl));
  setEl('rrs-sl-hit', s ? _count(s.sl_hit) : DASH);
  setEl('rrs-tgt-hit', s ? _count(s.target_hit) : DASH);
}

// The chosen period's numbers, in the grid card header.
function _renderPeriodSummary() {
  const s = _data ? _data.summary : null;
  setEl('rrs-period-sub', s ? [
    `${t('rrs.open_trades')} ${s.open_trades}`,
    `${t('rrs.upnl')} ${_pnl(s.unrealised_pnl)}`,
    `${t('rrs.sl_hit')} ${_count(s.sl_hit)}`,
    `${t('rrs.target_hit')} ${_count(s.target_hit)}`,
  ].join(' · ') : DASH);
}

function _markTabs(prefix, period) {
  for (const p of PERIODS) $(`${prefix}${p}`)?.classList.toggle('active', p === period);
}

function _hitText(kind, level, on) {
  const color = kind === 'sl' ? 'var(--neg)' : 'var(--pos)';
  const label = t(kind === 'sl' ? 'rrs.sl' : 'rrs.target');
  const lvl = level == null ? '' : ` ${_num(level)}`;
  return `<div style="color:${color};white-space:nowrap">${label}${lvl} ${t('rrs.hit_word')} ${on}</div>`;
}

function _renderGrid() {
  const open = _data ? _data.trades.filter(x => x.is_open) : [];
  if (!open.length) {
    setEl('rrs-trades', `<tr><td colspan="9">${_data ? t('rrs.no_trades') : DASH}</td></tr>`);
    _limitGrid();
    return;
  }
  setEl('rrs-trades', open.map(x => `<tr>
    <td>${x.trade_no}</td><td>${x.entry_date}</td><td>${_side(x.side)}</td><td>${_num(x.entry_price)}</td>
    <td>${_num(x.quantity)}</td><td>${_pnl(x.pnl)}</td><td>${_riskReward(x)}</td>
    <td>${_num(x.sl)}</td><td>${_num(x.target)}</td>
  </tr>`).join(''));
  _limitGrid();
}

// Six rows are visible; more scroll under the sticky header.
function _limitGrid() {
  const seventh = $('rrs-trades')?.children?.[6];
  const wrap = $('rrs-trades-wrap');
  if (wrap) wrap.style.maxHeight = seventh ? `${seventh.offsetTop}px` : 'none';
}

// ── Entry row ──────────────────────────────────────────────────────────────

// Levels / close are locked only by a stored exit; an SL / target exit is derived and can be corrected.
const _locked = trade => !!trade && !trade.is_open && !trade.exit_reason;

// The chosen action closes the trade when it is the opposite of the trade's side.
function _closing() {
  const trade = _trade();
  return !!trade && $('rrs-side').value !== trade.side;
}

// The revision in force on ``day`` (revisions are oldest first) and the next one's date.
function _inForce(trade, day) {
  let rev = null;
  let next = null;
  for (const r of trade ? trade.revisions : []) {
    if (r.effective_date <= day) rev = r;
    else { next = r.effective_date; break; }
  }
  return { rev, next };
}

function _fillLevels() {
  const trade = _trade();
  const { rev, next } = _inForce(trade, $('rrs-date').value);
  _setValue('rrs-sl', rev ? rev.sl : null);
  _setValue('rrs-tgt', rev ? rev.target : null);
  setEl('rrs-eff-note', next ? `${t('rrs.applies_until')} ${next}` : '');
}

function _setButtons() {
  const trade = _trade();
  $('rrs-save').disabled = _busy || _locked(trade) || !_data;
  $('rrs-delete').disabled = _busy;
  $('rrs-delete').style.display = trade ? '' : 'none';
}

// Level is the entry price (new), shown read-only for a trade, and the exit price when closing it.
function _fillAction() {
  const trade = _trade();
  const closing = _closing();
  if (trade) {
    _setValue('rrs-level', closing ? null : (trade.is_open ? trade.entry_price : trade.exit_price));
    $('rrs-level').disabled = !closing;
  }
  for (const id of ['rrs-sl', 'rrs-tgt']) $(id).disabled = closing;
}

function _fillForm(date) {
  const trade = _trade();
  if (!trade) _selected = '';
  const trades = _data ? _data.trades : [];
  setEl('rrs-trade-sel', _option('', t('rrs.new_trade'), _selected) +
    trades.map(x => _option(x.trade_id, _tradeLabel(x), _selected)).join(''));
  const today = _data ? _data.today : '';
  _setValue('rrs-side', trade ? trade.side : 'buy');
  _setValue('rrs-date', date || today);
  $('rrs-date').min = trade ? trade.entry_date : (_data ? _data.start_date : '');
  $('rrs-date').max = today;
  _setValue('rrs-level', null);
  _setValue('rrs-qty', trade ? trade.quantity : null);
  $('rrs-level').disabled = false;
  $('rrs-qty').disabled = !!trade;
  _fillLevels();
  _fillAction();
  _setButtons();
}

export async function loadRrSetup(effDate) {
  const seq = ++_setupSeq;
  _markTabs('rrs-tab-', _period);
  let data = null;
  let ledger = null;
  try {
    [data, ledger] = await Promise.all(
      [api(`${READ}?period=${_period}`), api(`${READ}/progress?period=${_period}`)]);
  } catch (e) {
    data = null;
  }
  if (seq !== _setupSeq) return;
  _renderLedger('rrs-ledger', ledger ? ledger.rows : null);
  _data = data || null;
  _renderSummary();
  _renderPeriodSummary();
  _renderGrid();
  _fillForm(typeof effDate === 'string' ? effDate : '');
}

export function rrsSetPeriod(period) {
  if (_busy || period === _period) return undefined;
  _period = period;
  _selected = '';
  _data = null;
  _message('');
  return loadRrSetup();
}

export function rrsSelectTrade(tradeId) {
  _selected = tradeId;
  _message('');
  _fillForm('');
}

// A new trade keeps what was typed; an existing one shows the levels in force on that date.
export function rrsDateChanged() {
  if (_trade()) _fillLevels();
}

export function rrsActionChanged() {
  if (_trade()) _fillAction();
}

// ── Writes ───────────────────────────────────────────────────────────────────

const _levels = () => ({ sl: _numOrNull('rrs-sl'), target: _numOrNull('rrs-tgt') });

async function _write(doneKey, effDate, action) {
  if (_busy) return;
  _busy = true;
  _setButtons();
  _message('');
  try {
    await action();
    await loadRrSetup(effDate);
    _message(t(doneKey));
  } catch (e) {
    _message(e.message, true);
  } finally {
    _busy = false;
    _setButtons();
  }
}

export function rrsSave() {
  const trade = _trade();
  const date = $('rrs-date').value || null;
  if (trade && _closing()) {
    return _write('rrs.closed_msg', date, () => api(`${WRITE}/trades/${trade.trade_id}/close`, 'POST',
      { exit_date: date, exit_price: _numOrNull('rrs-level') }));
  }
  return _write('rrs.saved', trade ? date : '', async () => {
    if (trade) {
      await api(`${WRITE}/trades/${trade.trade_id}/levels`, 'PUT',
        { effective_date: date, ..._levels() });
      return;
    }
    const res = await api(`${WRITE}/trades`, 'POST', {
      instrument: _data.instrument,
      period: _period,
      side: $('rrs-side').value,
      entry_date: date,
      entry_price: _numOrNull('rrs-level'),
      quantity: _numOrNull('rrs-qty'),
      levels: _levels(),
    });
    _selected = res.trade_id;
  });
}

export function rrsDeleteTrade() {
  const trade = _trade();
  if (!trade || !confirm(t('rrs.confirm_delete'))) return undefined;
  return _write('rrs.deleted', '', async () => {
    await api(`${WRITE}/trades/${trade.trade_id}`, 'DELETE');
    _selected = '';
  });
}

// ── Scenarios page: read-only ledger per period ──────────────────────────────

const _ACTION = { Buy: 'rrs.buy', Sell: 'rrs.sell', Hold: 'rrs.hold' };

// Level, marked on the day it is hit.
function _levelCell(kind, level, hit, day) {
  return `${_num(level)}${hit ? _hitText(kind, null, day) : ''}`;
}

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
    return;
  }
  setEl(id, rows.map(r => `<tr>
    <td>${r.date}</td><td>${r.trade_no}</td><td>${t(_ACTION[r.action])}</td>
    <td>${r.level == null ? '' : fmt(r.level)}</td>
    <td>${_levelCell('sl', r.sl, r.sl_hit, r.date)}</td>
    <td>${_levelCell('target', r.target, r.target_hit, r.date)}</td>
    <td>${r.level != null && r.points == null ? '' : _num(r.open)}</td><td>${_riskReward(r)}</td>
    <td>${_points(r.points)}</td>
  </tr>`).join(''));
}

export function rrsSetProgPeriod(period) {
  _progPeriod = period;
  return loadRrProgress();
}
