// ── FnO Trade Analysis (F42 Phase 1) ──────────────────────────────────────────
// Live Kite orders / trades / positions for NIFTY + BANKNIFTY options.
// Flow (ADR-001): browser → RITA Experience endpoint → RITA gateway client → Kite gateway.
// GET /api/v1/experience/fno/trade-analysis/live
// Kite exposes the current trading day only; past days come from the Console import.

import { api } from './api.js';
import { setEl } from '../shared/utils.js';
import { fmtPnl, pnlClass } from './utils.js';
import { loadImportPanel } from './trade-import.js';
import { loadAnalyticsPanels, errorWithRef, getSuggestionsCache, taResetAnalytics } from './trade-analytics.js';
import { loadUploads } from './trade-upload.js';   // cycle is safe: only called from functions
import { loadRoundTrip } from './trade-round-trip.js';

const _PATH = '/api/v1/experience/fno/trade-analysis/live';
const _MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

let _und = 'ALL';
let _month = '';
let _includeClosed = true;
let _monthsFilled = false;
let _source = '';        // F58: '' = Zerodha Console data, else an uploaded sheet id (memory only)
let _roundTrip = false;  // the shown sheet has one row per whole trade: it also has a results view
let _rtTab = 'results';  // tab shown for such a sheet (memory only)
let _undOptions = null;  // the static underlying options, restored when going back to Console

export const _esc = v => String(v == null ? '' : v)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const _na = () => _source ? 'Not available' : '—';
export const _num = (v, d = 0) => v == null ? _na()
  : Number(v).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
export const _pnl = v => v == null ? _na() : fmtPnl(v);
const _time = v => v == null ? '—' : _esc(String(v).replace('T', ' ').slice(11, 19) || v);

function _reasonText(reason, message) {
  if (reason === 'token_expired') {
    return 'Kite session expired. Log in to Zerodha on the Manoeuvre page, then press Refresh.';
  }
  if (reason === 'not_logged_in') {
    return 'Not logged in to Zerodha. Log in on the Manoeuvre page, then press Refresh.';
  }
  if (reason === 'unreachable') return 'Kite gateway is not reachable. Press Refresh to retry.';
  return message || 'Live Kite data is unavailable.';
}

function _row(cells) {
  return '<tr>' + cells.map(c => `<td>${c}</td>`).join('') + '</tr>';
}

function _fill(id, rows, cols, emptyText) {
  setEl(id, rows.length ? rows.join('')
    : `<tr><td colspan="${cols}" style="color:var(--t3);text-align:center">${emptyText}</td></tr>`);
}

function _fillMonths(months) {
  if (_source || _monthsFilled || !Array.isArray(months) || !months.length) return;
  const sel = document.getElementById('ta-month-select');
  if (!sel) return;
  sel.innerHTML = '<option value="">All expiries</option>'
    + months.map(m => `<option value="${_esc(m)}">${_esc(_MONTHS[m - 1] || m)}</option>`).join('');
  sel.value = _month;
  _monthsFilled = true;
}

function _renderKpis(k) {
  const v = k || {};
  setEl('ta-kpi-orders', k ? `${_num(v.orders_total)} <span style="font-size:11px;color:var(--t3)">`
    + `${_num(v.orders_complete)} done · ${_num(v.orders_rejected)} rej · ${_num(v.orders_cancelled)} canc · ${_num(v.orders_open)} open</span>` : '—');
  setEl('ta-kpi-trades', k ? _num(v.trades_count) : '—');
  setEl('ta-kpi-lots', k ? _num(v.lots_traded, 2) : '—');
  setEl('ta-kpi-open-pos', k ? _num(v.open_positions) : '—');
  setEl('ta-kpi-roundtrips', k ? _num(v.round_trips_today) : '—');
  [['ta-kpi-net-pnl', v.net_pnl], ['ta-kpi-realised', v.realised_pnl], ['ta-kpi-unrealised', v.unrealised_pnl]]
    .forEach(([id, val]) => {
      setEl(id, k ? _pnl(val) : '—');
      const el = document.getElementById(id);
      if (el) el.className = 'kpi-value' + (k && val != null ? ' ' + pnlClass(val) : '');
    });
}

let _liveAvailable = null;
let _lastLiveData = null;

function _renderLiveAlerts(data) {
  const el = document.getElementById('ta-live-alerts');
  if (!el) return;
  if (!data.available || !data.kpis) { el.innerHTML = ''; return; }

  const sg = getSuggestionsCache();
  const rules = (sg && sg.available) ? (sg.rules || []) : [];
  const applicable = rules.filter(r => r.status === 'applicable');
  if (!applicable.length) { el.innerHTML = ''; return; }

  const kpis = data.kpis;
  const crossed = [];

  for (const r of applicable) {
    if (r.id === 'max_trades_per_day' && r.parameter?.value != null) {
      const cap = r.parameter.value;
      if (kpis.trades_count != null && kpis.trades_count > cap) {
        crossed.push(`<b>${_esc(r.title)}</b>: ${_num(kpis.trades_count)} fills today · historical cap ${_num(cap)}`);
      }
    }
  }

  const n = applicable.length;
  const summary = `<span style="color:var(--t3);font-size:11px">${n} historical rule${n > 1 ? 's' : ''} active — `
    + `<a href="#" onclick="taSwitchTab('suggestions');return false" style="color:var(--acc)">Suggestions tab</a></span>`;

  if (!crossed.length) { el.innerHTML = summary; return; }

  el.innerHTML = `<div style="background:rgba(245,158,11,.12);border:1px solid rgba(245,158,11,.5);`
    + `border-radius:6px;padding:8px 12px;margin-bottom:8px;font-size:12px">`
    + `<span style="color:#92400e;font-weight:700">⚠ Pattern alert</span> · `
    + crossed.join(' · ') + `</div>` + summary;
}

export function checkLiveAlerts() { if (_lastLiveData) _renderLiveAlerts(_lastLiveData); }

function _render(data) {
  if (_source) return;   // F58: a late live answer must not paint over an uploaded-sheet view
  _lastLiveData = data;
  _renderLiveAlerts(data);
  // Live Kite feed lives in a collapsible block: closed (with the reason in its title) when Kite is
  // not connected, opened automatically when data arrives, so the analysis below stays on screen.
  const banner = document.getElementById('ta-status-banner');
  if (banner) {
    banner.style.display = data.available && data.message ? '' : 'none';
    banner.textContent = data.available ? (data.message || '') : '';
  }
  const live = document.getElementById('ta-live-details');
  const state = document.getElementById('ta-live-state');
  if (state) {
    state.textContent = data.available ? '' : `— not connected: ${_reasonText(data.reason, data.message)}`;
    state.style.color = data.available ? '' : '#dc2626';
  }
  if (live && _liveAvailable !== !!data.available) live.open = !!data.available;
  _liveAvailable = !!data.available;
  setEl('ta-history-note', _esc(data.history_note || ''));
  setEl('ta-asof', data.as_of_date ? `As of ${_esc(data.as_of_date)} · Kite live, current day only` : '—');
  _fillMonths((data.filter || {}).expiry_months);
  _renderKpis(data.kpis);

  _fill('ta-expiry-body', (data.by_expiry || []).map(b => _row([
    _esc(b.label), _num(b.trades), _num(b.orders), _num(b.net_quantity), _num(b.open_legs),
    `<span class="${b.pnl == null ? '' : pnlClass(b.pnl)}">${_pnl(b.pnl)}</span>`,
  ])), 6, 'No activity today');

  _fill('ta-orders-body', (data.orders || []).map(o => _row([
    _time(o.order_timestamp), _esc(o.tradingsymbol), _esc(o.transaction_type || '—'), _esc(o.status || '—'),
    _num(o.quantity), _num(o.filled_quantity), _num(o.pending_quantity), _num(o.lots, 2),
    _num(o.average_price, 2), _esc(o.order_type || '—'), _esc(o.product || '—'),
    _esc(o.underlying || '—'), _esc(o.expiry || '—'), _num(o.strike), _esc(o.option_type || '—'), _num(o.lot_size),
  ])), 16, 'No orders today');

  _fill('ta-trades-body', (data.trades || []).map(t => _row([
    _time(t.fill_timestamp), _esc(t.tradingsymbol), _esc(t.transaction_type || '—'),
    _num(t.quantity), _num(t.lots, 2), _num(t.average_price, 2), _esc(t.trade_id || '—'),
    _esc(t.order_id || '—'), _esc(t.underlying || '—'), _esc(t.expiry || '—'),
    _num(t.strike), _esc(t.option_type || '—'), _num(t.lot_size),
  ])), 13, 'No trades today');

  _fill('ta-positions-body', (data.positions || []).map(p => _row([
    _esc(p.tradingsymbol), _esc(p.side || '—'), _num(p.net_quantity), _num(p.lots, 2),
    _num(p.average_price, 2), _num(p.last_price, 2),
    `<span class="${p.pnl == null ? '' : pnlClass(p.pnl)}">${_pnl(p.pnl)}</span>`,
    _pnl(p.m2m), _pnl(p.realised), _pnl(p.unrealised), _esc(p.product || '—'),
    _esc(p.underlying || '—'), _esc(p.expiry || '—'), _num(p.strike), _esc(p.option_type || '—'), _num(p.lot_size),
  ])), 16, 'No open positions');

  const s = data.snapshot || {};
  setEl('ta-snapshot-info', s.available
    ? `Snapshots: ${_num(s.days_captured)} day(s) captured · ${_esc(s.first_date || '—')} → ${_esc(s.last_date || '—')} · ${_num(s.total_trades)} trades stored`
    : '');
  const snapEl = document.getElementById('ta-snapshot-info');
  if (snapEl) snapEl.style.display = s.available ? '' : 'none';  // no snapshot store since the gateway move

  const x = data.excluded || {};
  setEl('ta-excluded-note', `Excluded symbols — non-option: ${_num(x.non_option)} · other underlying: ${_num(x.other_underlying)}`
    + ` · out of window: ${_num(x.out_of_window)} · unresolved: ${_num(x.unresolved)}`);
}

function _renderFailure(text) {
  _render({ available: false, reason: 'load_failed', message: text, history_note: '', kpis: null });
}

// Live Kite feed: one request at a time. Opening the Live Kite tab, Refresh and the filters all
// load it; while it runs the feed title says so (the first call of the day can take ~30 s).
let _liveInFlight = null;

let _liveOpenWhenDone = false;

function _loadLive(openWhenDone = false) {
  if (openWhenDone) _liveOpenWhenDone = true;
  if (_liveInFlight) return _liveInFlight;
  const state = document.getElementById('ta-live-state');
  const t0 = Date.now();
  const tick = () => {
    if (state) { state.textContent = `— loading live Kite data… ${Math.round((Date.now() - t0) / 1000)} s`; state.style.color = ''; }
  };
  tick();
  const timer = setInterval(tick, 1000);
  _liveInFlight = (async () => {
    try {
      const qs = new URLSearchParams({ underlying: _und, include_closed: String(_includeClosed) });
      if (_month) qs.set('expiry_month', _month);
      const data = await api(`${_PATH}?${qs.toString()}`);
      clearInterval(timer);
      if (!data) { _renderFailure('Trade Analysis could not be loaded: no data returned.'); return; }
      _render(data);
    } catch (e) {
      clearInterval(timer);
      _renderFailure('Live Kite feed could not be loaded: ' + errorWithRef(e));
    } finally {
      clearInterval(timer);
      _liveInFlight = null;
      // Opened from the Live Kite tab: show the section (feed, or the reason it is not connected).
      const live = document.getElementById('ta-live-details');
      if (_liveOpenWhenDone && live) live.open = true;
      _liveOpenWhenDone = false;
    }
  })();
  return _liveInFlight;
}

// Find the saved data before drawing anything, so "No data" never flashes over it.
async function _findSaved() {
  const run = document.getElementById('ta-running');
  if (run) { run.textContent = 'Analysis is running…'; run.style.display = ''; }
  await loadUploads();
  return !!_source;   // true: the saved sheet was picked and has loaded the page
}

export async function loadTradeAnalysis() {
  taInitTabs();  // idempotent
  if (!_source && (await _findSaved())) return;
  loadImportPanel();  // F42 P2 — independent of the live Kite feed; never throws
  loadUploads();      // F58 — the caller's uploaded sheets; never throws
  const results = _roundTrip ? loadRoundTrip(_source) : null;   // beside the same analytics
  loadAnalyticsPanels().catch(() => {});  // F42 P3 — six analytics panels, each fails on its own
  return _source ? Promise.resolve(results) : _loadLive();   // live Kite belongs to the Console view only
}

// F58 — which data is shown.
export function taGetSource() {
  return _source;
}

const _opt = (value, label) => `<option value="${_esc(value).replace(/"/g, '&quot;')}">${_esc(label)}</option>`;

function _monthOptions(yms) {
  const years = new Map();
  (yms || []).forEach(ym => {
    const [y, m] = String(ym).split('-').map(Number);
    if (!years.has(m)) years.set(m, []);
    years.get(m).push(y);
  });
  return [...years.keys()].sort((a, b) => a - b)
    .map(m => _opt(m, `${_MONTHS[m - 1] || m} ${years.get(m).sort().join(', ')}`)).join('');
}

function _show(el, on) {
  if (el) el.style.display = on ? '' : 'none';
}

function _applySourceUi(ds) {
  const und = document.getElementById('ta-und-select');
  if (und) {
    if (_undOptions === null) _undOptions = und.innerHTML;
    und.innerHTML = ds ? _opt('ALL', 'All underlyings') + (ds.underlyings || []).map(u => _opt(u, u)).join('') : _undOptions;
    und.value = 'ALL';
  }
  const month = document.getElementById('ta-month-select');
  if (month) {
    month.innerHTML = _opt('', 'All expiries') + (ds ? _monthOptions(ds.expiry_months) : '');
    month.value = '';
  }
  const closed = document.getElementById('ta-include-closed');
  _show(closed && closed.parentElement, !ds);
  _show(document.querySelector('[data-ta-tabbtn="live"]'), !ds);
  _show(document.querySelector('[data-ta-tabbtn="results"]'), _roundTrip);
  setEl('ta-an-source-label', ds ? 'Analytics' : 'Analytics (from your imported Console data)');
  if (ds) {
    _show(document.getElementById('ta-sample-banner'), false);
    _show(document.getElementById('ta-empty-cta'), false);
    _show(document.getElementById('ta-status-banner'), false);
  }
  setEl('ta-asof', '—');
  setEl('ta-history-note', '');
}

// ds = one item of GET .../uploads, or null for the Console data.
export function taSetSource(ds, tab = 'results') {
  const id = ds ? ds.id : '';
  if (id === _source) return Promise.resolve();
  _source = id;
  _roundTrip = !!ds && ds.layout === 'round_trip';
  _rtTab = 'results';
  _und = 'ALL';
  _month = '';
  _monthsFilled = false;
  _applySourceUi(ds);
  const src = document.getElementById('ta-src-select');
  if (src) src.value = id;
  taResetAnalytics();
  const loading = loadTradeAnalysis();   // its taInitTabs leaves the Live Kite tab when that is hidden
  if (_roundTrip) taSwitchTab(tab);   // not the tab the sheet was saved from
  return loading;
}

// Current page filters (read by the P3 analytics module so it reuses the same selectors).
export function taGetFilters() {
  return _source ? { underlying: _und, month: _month, dataset: _source } : { underlying: _und, month: _month };
}

export function taSetUnderlying(und) {
  _und = und || 'ALL';
  return loadTradeAnalysis();
}

export function taSetExpiryMonth(m) {
  _month = m ? String(m) : '';
  return loadTradeAnalysis();
}

export function taSetIncludeClosed(flag) {
  _includeClosed = !!flag;
  return loadTradeAnalysis();
}

export function taRefresh() {
  return loadTradeAnalysis();
}

// ── Page tabs: the page is long, so each group of cards is one tab (visibility only; data loads as before) ──
const _TA_TABS = ['behaviour', 'market', 'suggestions', 'import', 'live'];
const _RT_TABS = ['results', 'behaviour', 'market', 'suggestions', 'import'];
const _TA_TAB_KEY = 'rita.fno.tradeAnalysis.tab';

export function taSwitchTab(tab) {
  const tabs = _roundTrip ? _RT_TABS : _TA_TABS;
  const active = tabs.includes(tab) && !(_source && tab === 'live') ? tab : tabs[0];
  if (_roundTrip) _rtTab = active;
  // The filters do not narrow the results view, so they are hidden on it.
  _show(document.getElementById('ta-filters'), active !== 'results');
  document.querySelectorAll('#page-trade-analysis [data-ta-tab]').forEach(el => {
    el.style.display = el.dataset.taTab.split(' ').includes(active) ? '' : 'none';
  });
  document.querySelectorAll('#ta-tabs .ta-tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.taTabbtn === active);
  });
  try { if (active !== 'results') localStorage.setItem(_TA_TAB_KEY, active); } catch (e) { /* storage unavailable: tab simply is not remembered */ }
  // Charts drawn while their tab was hidden need a resize once visible.
  window.dispatchEvent(new Event('resize'));
  // Opening Live Kite fetches today's feed (shares a request already running).
  if (active === 'live') _loadLive(true);
}

export function taInitTabs() {
  let saved = null;
  try { saved = localStorage.getItem(_TA_TAB_KEY); } catch (e) { /* ignore */ }
  taSwitchTab(_roundTrip ? _rtTab : saved);
}
