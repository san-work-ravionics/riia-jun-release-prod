// ── Position Manoeuvre ────────────────────────────────────────────────────────
// Converted from fno-manoeuvre.js to ES module.
// Globals replaced with state imports.
import { t } from '../shared/i18n.js';
import { state } from './state.js';
import { fmtPnl, pnlClass } from './utils.js';
import { apiBase } from './api.js';
import { mkChart, destroyChart } from '../shared/charts.js';
import { fetchManoeuvreLiveAll, liveLegsToRows } from './manoeuvre-live.js';
import { loadKiteStatus } from './kite-session.js';
import { MOVE_PTS, tileSensitivity, tileBias } from './manoeuvre-sensitivity.js';

// HTML-escape for labels that may come from Kite data (F46 review C1).
const _escHtml = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// ── Constants ─────────────────────────────────────────────────────────────────
const MAN_STORE_PFX = 'rita_man_v7_';   // + und_month key e.g. rita_man_v7_NIFTY_APR
const MAN_LOT = { NIFTY: 65, BANKNIFTY: 30 };

const MAN_GROUPS = [
  { id: 'anchor',      name: 'Monthly Anchor',   defaultView: 'bull', icon: '⚓' },
  { id: 'directional', name: 'Directional',       defaultView: 'bull', icon: '◈' },
  { id: 'futures',     name: 'Futures',           defaultView: 'bull', icon: '⇄' },
  { id: 'spread',      name: 'Spread',            defaultView: 'bull', icon: '≋' },
  { id: 'hedge',       name: 'Hedge',             defaultView: 'bear', icon: '⛨' },
];

// ── State ─────────────────────────────────────────────────────────────────────
let manSelectedMonth = null;
let manSelectedUnd   = 'NIFTY';
let manGroupState    = {};
let manAssign        = {};
let manActiveTab     = 'anchor';
let manPnlHistory    = [];
let manPnlPortfolio  = [];   // whole book per day: sum of every tile's month total
let _manDrag         = null;

// ── F46 P2: live data (Refresh from Zerodha) ─────────────────────────────────
// Live legs are kept HERE, not written into state.positions, so the other FnO sections
// (Overview, Positions, R:R, Risk, expiry pills) never see Kite rows. manPositions() overlays
// them on state.positions for every und+month tile the refresh returned, and they stay until
// the next refresh (also across initApp reloads of state.positions, which can land after the
// automatic refresh when the page opens on Manoeuvre).
let _manLiveByKey  = {};     // 'NIFTY|DEC' → liveLegsToRows(view) for each available view
let _manLiveBusy   = false;
let _manSpotByKey  = {};     // 'NIFTY|DEC' → live index level of the last refresh
let _manTrendByKey = {};     // 'NIFTY|DEC' → recorded month totals [{date, pnl_now}], oldest first

// Positions seen by the Manoeuvre page: DB rows, with live legs replacing each refreshed und+exp.
export function manPositions() {
  const keys = Object.keys(_manLiveByKey);
  if (!keys.length) return state.positions;
  const live = new Set(keys);
  return state.positions.filter(p => !live.has(p.und + '|' + p.exp))
    .concat(...keys.map(k => _manLiveByKey[k]));
}

// ── NSE Expiry Logic ──────────────────────────────────────────────────────────
const MONTH_NAMES = ['JAN','FEB','MAR','APR','MAY','JUN',
                     'JUL','AUG','SEP','OCT','NOV','DEC'];

function lastThursdayOf(year, month0) {
  const d = new Date(year, month0 + 1, 0); // last day of month
  while (d.getDay() !== 4) d.setDate(d.getDate() - 1);
  return d;
}

function manActiveMonths() {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  let year  = today.getFullYear();
  let month = today.getMonth();

  const expiry = lastThursdayOf(year, month);
  if (today > expiry) {
    month += 1;
    if (month > 11) { month = 0; year += 1; }
  }

  const result = [];
  for (let i = 0; i < 3; i++) {
    let m = month + i;
    let y = year;
    if (m > 11) { m -= 12; y += 1; }
    result.push(MONTH_NAMES[m]);
  }
  return result;
}

// ── Per-month Persistence ─────────────────────────────────────────────────────
function manStoreKey(und, month) { return MAN_STORE_PFX + und + '_' + month; }

function manSave(month) {
  const und = manSelectedUnd;
  try {
    localStorage.setItem(manStoreKey(und, month),
      JSON.stringify({ groupState: manGroupState, assign: manAssign }));
  } catch(e) {}
  fetch(apiBase() + '/api/v1/portfolio/man-groups', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ month, und, groupState: manGroupState, assign: manAssign }),
  }).catch(() => {});
}

// Group setup of any und+month (DB first, then this browser's copy), without touching the
// page state. Used for the selected tile (manLoad) and for recording every refreshed tile.
async function manFetchSetup(und, month) {
  try {
    const res = await fetch(apiBase() + `/api/v1/portfolio/man-groups?month=${month}&und=${und}`);
    if (res.ok) {
      const d = await res.json();
      const setup = { groupState: d.groupState || {}, assign: d.assign || {} };
      try { localStorage.setItem(manStoreKey(und, month), JSON.stringify(setup)); } catch(e) {}
      return setup;
    }
  } catch(e) {}
  try {
    const s = localStorage.getItem(manStoreKey(und, month));
    if (s) {
      const d = JSON.parse(s);
      return { groupState: d.groupState || {}, assign: d.assign || {} };
    }
  } catch(e) {}
  return { groupState: {}, assign: {} };
}

async function manLoad(month) {
  const setup = await manFetchSetup(manSelectedUnd, month);
  manGroupState = setup.groupState;
  manAssign     = setup.assign;
}

function manGroupEffective(gid, groupState = manGroupState) {
  const saved = groupState[gid] || {};
  const def   = MAN_GROUPS.find(g => g.id === gid);
  return {
    name: saved.name ?? def.name,
    view: saved.view ?? def.defaultView,
  };
}

// ── P&L sums ──────────────────────────────────────────────────────────────────
// C2: a live leg can arrive without a P&L from Kite (pnl null). A sum that includes one is
// unknown (null → shown as '—'), never counted as 0. An empty list sums to 0.
function manNowSum(values) {
  return values.some(v => v == null) ? null : values.reduce((s, v) => s + v, 0);
}
const manPnlCell = v => (v == null ? '—' : fmtPnl(v));
const manPnlCls  = v => (v == null ? '' : pnlClass(v));

// ── Lot Expansion ─────────────────────────────────────────────────────────────
function manLots(p) {
  // F46 P2: live legs use Kite's lot size (or the whole qty as one lot when unknown);
  // DB rows keep MAN_LOT exactly as before. lotKey format is unchanged for both.
  const lotSz = p.live ? (p.lot_size || p.qty || 1) : (MAN_LOT[p.und] || 1);
  const nLots = Math.max(1, Math.round(p.qty / lotSz));
  const pnlPerLot = p.pnl == null ? null : p.pnl / nLots;
  const lotPnlExp = p.pnl_at_expiry != null ? p.pnl_at_expiry / nLots : null;
  return Array.from({ length: nLots }, (_, i) => ({
    ...p,
    lotKey:  (p.full ?? p.instrument ?? p.und) + '_L' + (i + 1),
    lotIdx:  i + 1,
    nLots,
    lotSz,
    lotPnl: pnlPerLot,
    lotPnlExp,
  }));
}

// ── At-expiry Intrinsic P&L for one lot ───────────────────────────────────────
function manPayoff(lot, price) {
  const sign = lot.side === 'Long' ? 1 : -1;
  let intrinsic;
  if      (lot.type === 'FUT') intrinsic = price;
  else if (lot.type === 'CE')  intrinsic = Math.max(0, price - (lot.strike_val || 0));
  else                         intrinsic = Math.max(0, (lot.strike_val || 0) - price);
  return sign * lot.lotSz * (intrinsic - lot.avg);
}

// ── Advice panel params (consumed by manoeuvre-advice.js) ────────────────────
export function manGetAdviceParams() {
  if (!manSelectedMonth) return null;
  const idx = MONTH_NAMES.indexOf(manSelectedMonth);
  const now = new Date();
  const yr = idx < now.getMonth() ? now.getFullYear() + 1 : now.getFullYear();
  const ym = `${yr}-${String(idx + 1).padStart(2, '0')}`;
  return { und: manSelectedUnd, month: manSelectedMonth, ym, group_id: manActiveTab };
}

// ── Section 1: Month Tiles ────────────────────────────────────────────────────
const _BIAS = {
  bull:      ['man.bias_bull', 'pos'],
  bear:      ['man.bias_bear', 'neg'],
  both_gain: ['man.bias_both_gain', 'pos'],
  both_lose: ['man.bias_both_lose', 'neg'],
  flat:      ['man.bias_flat', ''],
};

// Rupee change of the tile for ±100 index points, and the direction it is positioned for.
function manSensitivityHtml(und, exp) {
  const live = _manSpotByKey[und + '|' + exp];
  const spot = live ?? (state.marketData[und] || {}).close;
  const s = tileSensitivity(manPositions().filter(p => p.und === und && p.exp === exp), spot);
  if (!s) return '';
  const [key, cls] = _BIAS[tileBias(s)];
  const val = v => `<span class="${pnlClass(v)}">${fmtPnl(Math.round(v))}</span>`;
  return `<div class="kpi-sub" style="margin-top:4px;">+${MOVE_PTS} pts ${val(s.up)} · −${MOVE_PTS} pts ${val(s.down)}${live ? '' : ' · ' + t('man.sens_at_close')}</div>
        <div class="kpi-sub ${cls}" style="font-weight:700;">${t(key)}</div>`;
}

// Change of the recorded month total: against the previous recorded day and the first one.
function manTrendHtml(und, exp) {
  const days = _manTrendByKey[und + '|' + exp] || [];
  if (!days.length) return '';
  if (days.length < 2) return `<div class="kpi-sub">${t('man.trend_one_day')}</div>`;
  const last = days[days.length - 1];
  const part = from => {
    const change = last.pnl_now - from.pnl_now;
    const arrow = change > 0 ? '▲' : change < 0 ? '▼' : '■';
    return `<span class="${change === 0 ? '' : pnlClass(change)}">${arrow} ${fmtPnl(change)}</span> ${t('man.trend_since')} ${from.date.slice(8)}-${from.date.slice(5, 7)}`;
  };
  const rows = [part(days[days.length - 2])];
  if (days.length > 2) rows.push(part(days[0]));
  return `<div class="kpi-sub">${rows.join('<br>')}</div>`;
}

// Recorded history of every month tile; a tile that cannot be read simply shows no trend.
async function manLoadTrends() {
  const tiles = manActiveMonths().flatMap(m => ['NIFTY', 'BANKNIFTY'].map(u => [u, m]));
  await Promise.all(tiles.map(async ([und, month]) => {
    try {
      const res = await fetch(apiBase() + `/api/v1/portfolio/man-pnl-history?month=${month}&und=${und}`);
      const data = res.ok ? await res.json() : {};
      _manTrendByKey[und + '|' + month] = (data.days || [])
        .filter(d => d.total && d.total.pnl_now != null)
        .map(d => ({ date: d.date, pnl_now: d.total.pnl_now }));
    } catch (e) {
      console.warn('[manoeuvre] trend load failed for', und, month, e);
    }
  }));
}
export function renderMonthTiles() {
  const months = manActiveMonths();
  const pnlByMonthUnd = (und, exp) => {
    const open = manPositions().filter(p => p.und === und && p.exp === exp);
    return manWithClosed(open, manClosedFor(und, exp), manNowSum(open.map(p => p.pnl)));
  };
  const cntByMonthUnd = (und, exp) =>
    manPositions().filter(p => p.und === und && p.exp === exp).length;

  const tileHtml = (und, exp) => {
    const pnl    = pnlByMonthUnd(und, exp);
    const cnt    = cntByMonthUnd(und, exp);
    const isSelected = exp === manSelectedMonth && und === manSelectedUnd;
    const isEmpty    = cnt === 0 && !manClosedFor(und, exp).length;
    const undLabel   = und === 'BANKNIFTY' ? 'BANKNIFTY' : 'NIFTY';
    const undColor   = und === 'NIFTY' ? 'var(--p02)' : 'var(--p04)';
    return `
      <div class="kpi man-month-tile${isSelected ? ' selected' : ''}"
           style="${isEmpty ? 'opacity:.55;' : ''}"
           onclick="manSelectTile('${und}','${exp}')">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;">
          <span style="font-family:var(--fm);font-size:9px;font-weight:700;color:${undColor};
                       text-transform:uppercase;letter-spacing:.06em;">${undLabel}</span>
          <span class="exp-badge ${exp.toLowerCase()}">${exp}</span>
        </div>
        <div class="kpi-value ${isEmpty ? '' : manPnlCls(pnl)}" style="font-size:18px;">
          ${isEmpty ? '—' : manPnlCell(pnl)}
        </div>
        <div class="kpi-sub">${cnt} position${cnt !== 1 ? 's' : ''}${isSelected ? ' · ' + t('man.selected') : ''}</div>
      </div>`;
  };

  // Second row, same column order: how the month's P&L is moving and what a 100-point move does.
  const insightHtml = (und, exp) => {
    const body = manTrendHtml(und, exp) + manSensitivityHtml(und, exp);
    const isSelected = exp === manSelectedMonth && und === manSelectedUnd;
    return `
      <div class="kpi man-month-tile${isSelected ? ' selected' : ''}" style="${body ? '' : 'opacity:.55;'}"
           onclick="manSelectTile('${und}','${exp}')">
        <div style="font-family:var(--fm);font-size:9px;font-weight:700;color:var(--t3);
                    text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px;">${und} ${exp}</div>
        ${body || '<div class="kpi-sub">—</div>'}
      </div>`;
  };

  const tiles = months.flatMap(exp => [['NIFTY', exp], ['BANKNIFTY', exp]]);
  const row = render => `<div class="kpi-row man-month-grid">${tiles.map(([u, e]) => render(u, e)).join('')}</div>`;
  const html = row(tileHtml) + row(insightHtml);

  const el = document.getElementById('man-month-tiles');
  if (el) el.innerHTML = html;
}

export async function manSelectTile(und, month) {
  if (manSelectedMonth) manSave(manSelectedMonth);
  manSelectedMonth = month;
  manSelectedUnd   = und;
  await manLoad(month);
  await Promise.all([manLoadHistory(month), manLoadClosed(und, month)]);
  renderMonthTiles();
  renderTabStrip();
  renderActiveGroupCard();
  renderPool();
}

// ── Section 2: Tab Strip + Group Cards ────────────────────────────────────────
function renderTabStrip() {
  const el = document.getElementById('man-tab-strip');
  if (!el) return;
  el.innerHTML = MAN_GROUPS.map(g => {
    const eff = manGroupEffective(g.id);
    const allLots = manPositions().filter(p => p.exp === manSelectedMonth && p.und === manSelectedUnd).flatMap(manLots);
    const count = allLots.filter(lot => manAssign[lot.lotKey] === g.id).length;
    const isActive = g.id === manActiveTab;
    return `<button class="man-tab${isActive ? ' active' : ''}"
              onclick="manSwitchTab('${g.id}')">
              <span class="man-tab-icon">${g.icon}</span>
              ${eff.name}
              ${count ? `<span class="man-tab-badge">${count}</span>` : ''}
            </button>`;
  }).join('');
}

export function manSwitchTab(gid) {
  manActiveTab = gid;
  renderTabStrip();
  renderActiveGroupCard();
}

function renderActiveGroupCard() {
  const el = document.getElementById('man-group-panel');
  if (!el) return;
  const g   = MAN_GROUPS.find(x => x.id === manActiveTab);
  if (!g) return;
  const eff = manGroupEffective(g.id);
  el.innerHTML = renderGroupCard(g.id, eff);
  renderHistoryCharts(g.id);
  window.loadManoeuvreAdvice?.();
}

// ── Group / month totals ──────────────────────────────────────────────────────
// Totals for one und+month tile under a group setup: per group and for the whole tile
// (all lots, grouped or still in the pool). At expiry is null unless every lot has one.
function manSumExp(lots) {
  return lots.length && lots.every(lot => lot.lotPnlExp != null)
    ? lots.reduce((s, lot) => s + lot.lotPnlExp, 0)
    : null;
}

// ── Closed legs (exited legs kept against their group) ────────────────────────
// Kite lists a closed leg (net qty 0, realised pnl) only until the next trading day, so every
// refresh stores today's closed legs per group (PUT /man-closed-legs). A group's P&L is then its
// open legs (Kite) + the realised P&L of its closed legs, continuous across manoeuvres
// (e.g. future + sold call → call exited and rolled down: future + new call + old call realised).
let _manClosedByKey = {};    // 'UND|MON' → stored closed legs of that tile (GET /man-closed-legs)

function manClosedFor(und, month) { return _manClosedByKey[und + '|' + month] || []; }
const manRealised = legs => legs.reduce((s, c) => s + (c.realised_pnl || 0), 0);
const manClosedLots = legs => legs.reduce((s, c) => s + (c.lot_count || 0), 0);
// Open-leg sum + realised; an unknown open sum stays unknown (C2), no closed legs → unchanged.
function manAddRealised(v, legs) { return legs.length && v != null ? v + manRealised(legs) : v; }

async function manLoadClosed(und, month) {
  try {
    const res = await fetch(apiBase() + `/api/v1/portfolio/man-closed-legs?month=${month}&und=${und}`);
    const d = res.ok ? await res.json() : {};
    _manClosedByKey[und + '|' + month] = Array.isArray(d.legs) ? d.legs : [];
  } catch (e) { /* keep what we had */ }
}

// Today's closed legs of one tile → one row per group the lots were in, found through the saved
// assignment keys (full_L1, full_L2, …); the realised P&L is shared by lot count. No assigned lot →
// the pool (group_id null). A leg Kite sent without a P&L is skipped (fine-tune from order history).
function manClosedRows(closedLegs, setup) {
  const out = [];
  for (const c of closedLegs || []) {
    if (c.pnl == null) continue;
    const keys = Object.keys(setup.assign).filter(k => k.startsWith(c.full + '_L'));
    if (!keys.length) {
      out.push({ instrument: c.instrument, full: c.full, group_id: null, lot_count: 1, realised_pnl: c.pnl });
      continue;
    }
    const byGroup = {};
    for (const k of keys) byGroup[setup.assign[k]] = (byGroup[setup.assign[k]] || 0) + 1;
    for (const [gid, n] of Object.entries(byGroup)) {
      out.push({ instrument: c.instrument, full: c.full, group_id: gid, lot_count: n,
                 realised_pnl: Math.round((c.pnl * n / keys.length) * 100) / 100 });
    }
  }
  return out;
}

async function manRecordClosed(und, month, rows) {
  const res = await fetch(apiBase() + '/api/v1/portfolio/man-closed-legs', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ month, und, legs: rows }),
  });
  if (!res.ok) throw new Error(await res.text());
}

// Open lots + closed legs. At expiry of a closed leg = its realised P&L (fixed); a group with only
// closed legs shows their realised P&L everywhere.
function manWithClosed(lots, closed, openValue) {
  if (lots.length) return manAddRealised(openValue, closed);
  return closed.length ? manRealised(closed) : null;
}

function manTileTotals(und, month, setup, closed = manClosedFor(und, month)) {
  const allLots = manPositions().filter(p => p.exp === month && p.und === und).flatMap(manLots);
  const groups = MAN_GROUPS.map(g => {
    const eff   = manGroupEffective(g.id, setup.groupState);
    const gLots = allLots.filter(lot => setup.assign[lot.lotKey] === g.id);
    const cl    = closed.filter(c => c.group_id === g.id);
    const lvl   = key => lot => ((state.scenarioLevels[lot.und] || {})[eff.view] || {})[key];
    const sumAt = key => {
      const withLvl = gLots.filter(lot => lvl(key)(lot) != null);
      const open = withLvl.length ? withLvl.reduce((s, lot) => s + manPayoff(lot, lvl(key)(lot)), 0) : null;
      return open == null ? (gLots.length || !cl.length ? null : manRealised(cl)) : open + manRealised(cl);
    };
    return {
      id:            g.id,
      name:          eff.name,
      pnl_now:       gLots.length || cl.length ? manWithClosed(gLots, cl, manNowSum(gLots.map(lot => lot.lotPnl))) : 0,
      pnl_at_expiry: manWithClosed(gLots, cl, manSumExp(gLots)),
      sl_pnl:        sumAt('sl'),
      target_pnl:    sumAt('target'),
      lot_count:     gLots.length,
      closed_count:  manClosedLots(cl),
    };
  });
  const total = {
    id:            'total',
    name:          null,
    pnl_now:       manWithClosed(allLots, closed, manNowSum(allLots.map(lot => lot.lotPnl))),
    pnl_at_expiry: manWithClosed(allLots, closed, manSumExp(allLots)),
    sl_pnl:        null,
    target_pnl:    null,
    lot_count:     allLots.length,
    closed_count:  manClosedLots(closed),
  };
  const isGroup = gid => MAN_GROUPS.some(g => g.id === gid);
  const pooled  = allLots.filter(lot => !isGroup(setup.assign[lot.lotKey]));
  const poolCl  = closed.filter(c => !isGroup(c.group_id));
  return { groups, total, pool: {
    pnl_now:       manWithClosed(pooled, poolCl, manNowSum(pooled.map(lot => lot.lotPnl))),
    pnl_at_expiry: manWithClosed(pooled, poolCl, manSumExp(pooled)),
    lot_count:     pooled.length,
    closed_count:  manClosedLots(poolCl),
  } };
}

// Record today's point (per group + tile total) for one und+month. Same-day calls replace it.
async function manRecordHistory(und, month, setup) {
  const { groups, total } = manTileTotals(und, month, setup);
  if (!total.lot_count && !total.closed_count) return false;
  // C2: a tile whose total is unknown records nothing today; groups with an unknown P&L are left out.
  if (total.pnl_now == null) throw new Error(t('man.history_missing_pnl'));
  const round = v => (v == null ? null : Math.round(v));
  // lot_count in history = open + closed lots, so a group made only of closed legs still plots
  const pt = ({ closed_count, ...p }) => ({ ...p, lot_count: p.lot_count + (closed_count || 0),
                     pnl_now: round(p.pnl_now), pnl_at_expiry: round(p.pnl_at_expiry),
                     sl_pnl: round(p.sl_pnl), target_pnl: round(p.target_pnl) });
  const res = await fetch(apiBase() + '/api/v1/portfolio/man-pnl-history', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ month, und, groups: groups.filter(g => g.pnl_now != null).map(pt),
                           total: pt(total), notes: null }),
  });
  if (!res.ok) throw new Error(await res.text());
  return true;
}

// ── Group Card ────────────────────────────────────────────────────────────────
function renderGroupCard(gid, eff) {
  const allLots = manPositions().filter(p => p.exp === manSelectedMonth && p.und === manSelectedUnd).flatMap(manLots);
  const gLots   = allLots.filter(lot => manAssign[lot.lotKey] === gid);
  const closedG = manClosedFor(manSelectedUnd, manSelectedMonth).filter(c => c.group_id === gid);
  const isBull  = eff.view === 'bull';

  const rows = gLots.map(lot => {
    const sc_    = (state.scenarioLevels[lot.und] || {})[eff.view] || {};
    const pnlSL  = sc_.sl     != null ? manPayoff(lot, sc_.sl)     : null;
    const pnlTgt = sc_.target != null ? manPayoff(lot, sc_.target) : null;
    const undClr = lot.und === 'NIFTY' ? 'var(--p02)' : 'var(--p04)';
    const undBg  = lot.und === 'NIFTY' ? 'var(--p02-bg)' : 'var(--p04-bg)';
    const lotBadge = lot.nLots > 1
      ? `<span style="font-family:var(--fm);font-size:9px;font-weight:700;padding:1px 4px;
                      border-radius:2px;background:var(--surface2);border:1px solid var(--border);
                      color:var(--t3);margin-right:3px;">L${lot.lotIdx}</span>`
      : '';
    return `<tr>
      <td style="white-space:nowrap;">
        <span style="font-family:var(--fm);font-size:9px;font-weight:600;padding:1px 4px;
                     border-radius:2px;background:${undBg};color:${undClr};margin-right:3px;">
          ${lot.und === 'BANKNIFTY' ? 'BNK' : lot.und}
        </span>
        ${lotBadge}
        <span style="font-family:var(--fm);font-size:11px;font-weight:500;">${_escHtml(lot.full)}</span>
      </td>
      <td><span class="exp-badge ${lot.exp.toLowerCase()}">${lot.exp}</span></td>
      <td><span class="side-badge ${lot.side.toLowerCase()}">${lot.side}</span></td>
      <td class="val">${lot.lotSz}</td>
      <td class="val">${lot.type === 'FUT'
        ? lot.avg.toLocaleString('en-IN', { minimumFractionDigits: 2 })
        : lot.avg.toFixed(2)}</td>
      <td class="${pnlSL  != null && pnlSL  >= 0 ? 'pos' : 'neg'} val">${pnlSL  != null ? fmtPnl(pnlSL)  : '—'}</td>
      <td class="${pnlTgt != null && pnlTgt >= 0 ? 'pos' : 'neg'} val">${pnlTgt != null ? fmtPnl(pnlTgt) : '—'}</td>
      <td class="${manPnlCls(lot.lotPnl)} val">${manPnlCell(lot.lotPnl)}</td>
      <td class="${lot.lotPnlExp != null ? pnlClass(lot.lotPnlExp) : ''} val">${lot.lotPnlExp != null ? fmtPnl(lot.lotPnlExp) : '—'}</td>
      <td style="text-align:center;padding:3px 6px;">
        <button onclick="manRemove('${lot.lotKey}')"
          style="font-family:var(--fm);font-size:10px;padding:1px 6px;border-radius:3px;
                 border:1px solid var(--border);background:var(--surface);cursor:pointer;color:var(--t3);"
          title="Return to pool">↩</button>
      </td>
    </tr>`;
  }).join('') + closedG.map(c => `<tr style="opacity:.6;" title="${_escHtml(t('man.closed_title'))}">
      <td style="white-space:nowrap;">
        <span style="font-family:var(--fm);font-size:9px;font-weight:700;padding:1px 4px;border-radius:2px;
                     background:var(--surface2);border:1px solid var(--border);color:var(--t3);margin-right:3px;">
          ${t('man.closed_lbl')} ${_escHtml(c.closed_on)}
        </span>
        <span style="font-family:var(--fm);font-size:11px;font-weight:500;">${_escHtml(c.full)}</span>
      </td>
      <td><span class="exp-badge ${manSelectedMonth.toLowerCase()}">${manSelectedMonth}</span></td>
      <td>—</td>
      <td class="val">${c.lot_count}</td>
      <td class="val">—</td>
      <td class="${manPnlCls(c.realised_pnl)} val">${manPnlCell(c.realised_pnl)}</td>
      <td class="${manPnlCls(c.realised_pnl)} val">${manPnlCell(c.realised_pnl)}</td>
      <td class="${manPnlCls(c.realised_pnl)} val">${manPnlCell(c.realised_pnl)}</td>
      <td class="${manPnlCls(c.realised_pnl)} val">${manPnlCell(c.realised_pnl)}</td>
      <td></td>
    </tr>`).join('');

  const undsInGroup = [...new Set(gLots.map(l => l.und))];
  function scLabel(key) {
    if (!undsInGroup.length) return '—';
    return undsInGroup.map(u => {
      const v = ((state.scenarioLevels[u] || {})[eff.view] || {})[key];
      return v != null
        ? (undsInGroup.length > 1
            ? u.replace('BANKNIFTY', 'BNK') + ' ' + v.toLocaleString('en-IN')
            : v.toLocaleString('en-IN'))
        : '—';
    }).join(' / ');
  }

  // Group totals = open lots + realised P&L of the group's closed legs (manTileTotals).
  const gTot   = manTileTotals(manSelectedUnd, manSelectedMonth, { groupState: manGroupState, assign: manAssign })
                   .groups.find(x => x.id === gid);
  const totSL  = gTot.sl_pnl;
  const totTgt = gTot.target_pnl;
  const totNow = gTot.pnl_now;
  // At expiry only when every open lot has a value (live legs with a spot); closed legs are fixed.
  const totExp = gTot.pnl_at_expiry;
  const hasExp = totExp != null;
  const hasAny = gLots.length > 0 || closedG.length > 0;

  const dropHint = `<div class="man-empty-zone">${t('man.drop_hint')}</div>`;
  const tableSection = hasAny ? `
    <div style="overflow-x:auto;max-height:184px;overflow-y:auto;">
      <table style="width:100%;border-collapse:collapse;font-size:11px;">
        <thead><tr>
          <th class="man-th" style="text-align:left;position:sticky;top:0;z-index:1;">${t('man.col_instrument')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_exp')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_side')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_qty')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_entry')}</th>
          <th class="man-th" style="color:var(--neg);background:var(--neg-bg);border-bottom-color:var(--neg-bd);position:sticky;top:0;z-index:1;">${t('man.at_sl')} ${scLabel('sl')}</th>
          <th class="man-th" style="color:var(--p01);background:var(--p01-bg);border-bottom-color:var(--p01-bd);position:sticky;top:0;z-index:1;">${t('man.at_tgt')} ${scLabel('target')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_pnl_now')}</th>
          <th class="man-th" style="position:sticky;top:0;z-index:1;">${t('man.col_pnl_exp')}</th>
          <th style="background:var(--surface2);border-bottom:1px solid var(--border);width:30px;position:sticky;top:0;z-index:1;"></th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>` : dropHint;

  const g = MAN_GROUPS.find(x => x.id === gid);

  return `
    <div class="man-group-layout"
         ondragover="event.preventDefault();document.getElementById('man-group-drop-${gid}').style.outline='2px dashed var(--p02)'"
         ondragleave="document.getElementById('man-group-drop-${gid}').style.outline=''"
         ondrop="manDropToGroup(event,'${gid}');document.getElementById('man-group-drop-${gid}').style.outline=''">
      <div class="man-group-drop-target" id="man-group-drop-${gid}">
        <!-- Header -->
        <div class="man-group-hdr">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span style="font-size:16px;">${g.icon}</span>
            <input class="man-name-input" value="${eff.name.replace(/"/g, '&quot;')}"
              onchange="manSaveName('${gid}',this.value)"
              ondragstart="event.stopPropagation()" title="Click to rename">
            <span class="man-view-badge ${isBull ? 'bull' : 'bear'}">${isBull ? t('man.view_bull') : t('man.view_bear')}</span>
            ${gLots.length ? `<span style="font-family:var(--fm);font-size:10px;color:var(--t3);">${gLots.length} lot${gLots.length !== 1 ? 's' : ''}</span>` : ''}
          </div>
          <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
            ${hasAny ? `
              <span style="font-family:var(--fm);font-size:10px;color:var(--t3);">${t('man.at_sl')}&nbsp;<span class="${manPnlCls(totSL)}" style="font-weight:600;">${manPnlCell(totSL)}</span></span>
              <span style="font-family:var(--fm);font-size:10px;color:var(--t3);">${t('man.at_tgt')}&nbsp;<span class="${manPnlCls(totTgt)}" style="font-weight:600;">${manPnlCell(totTgt)}</span></span>
              <span style="font-family:var(--fm);font-size:10px;color:var(--t3);">${t('man.now_lbl')}&nbsp;<span class="${manPnlCls(totNow)}" style="font-weight:600;">${manPnlCell(totNow)}</span></span>
              ${hasExp ? `<span style="font-family:var(--fm);font-size:10px;color:var(--t3);">${t('man.exp_lbl')}&nbsp;<span class="${manPnlCls(totExp)}" style="font-weight:600;">${manPnlCell(totExp)}</span></span>` : ''}
            ` : ''}
            <button class="man-view-btn" onclick="manToggleView('${gid}')">${isBull ? t('man.bear_view_btn') : t('man.bull_view_btn')}</button>
          </div>
        </div>
        <!-- Lots table -->
        ${tableSection}
      </div>
      <!-- Month at-expiry panel (where P&L history used to be) -->
      ${renderMonthExpiryPanel(gid)}
    </div>`;
}

// ── Month at-expiry panel ─────────────────────────────────────────────────────
// When gid is given (called from a group card): show that group's at-expiry as the
// primary number with the month total as a secondary reference row.
// Without gid: show the month total at the top, all groups listed below.
function renderMonthExpiryPanel(gid) {
  const { groups, total, pool } = manTileTotals(manSelectedUnd, manSelectedMonth,
                                                { groupState: manGroupState, assign: manAssign });
  const val = v => v == null
    ? '<span style="color:var(--t4);">—</span>'
    : `<span class="${pnlClass(v)}">${fmtPnl(v)}</span>`;
  // Two equal-weight KPI tiles: Now | At Expiry
  const kpiPair = (p, hasP) => `
    <div style="display:flex;gap:8px;margin:4px 0 6px;">
      <div style="flex:1;background:var(--surface2);border-radius:4px;padding:5px 7px;">
        <div style="font-family:var(--fm);font-size:9px;color:var(--t3);margin-bottom:2px;">${t('man.now_lbl')}</div>
        <div style="font-family:var(--fm);font-size:14px;font-weight:700;">${hasP ? val(p.pnl_now) : '—'}</div>
      </div>
      <div style="flex:1;background:var(--surface2);border-radius:4px;padding:5px 7px;">
        <div style="font-family:var(--fm);font-size:9px;color:var(--t3);margin-bottom:2px;">${t('man.exp_lbl')}</div>
        <div style="font-family:var(--fm);font-size:14px;font-weight:700;">${hasP ? val(p.pnl_at_expiry) : '—'}</div>
      </div>
    </div>`;
  // Secondary row shows both Now and At Expiry
  const row = (label, p) => `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;font-family:var(--fm);font-size:11px;padding:2px 0;">
      <span style="color:var(--t2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;">${label}</span>
      <span style="color:var(--t3);font-size:9px;white-space:nowrap;">${val(p.pnl_now)}</span>
      <span style="font-weight:600;white-space:nowrap;">${val(p.pnl_at_expiry)}</span>
    </div>`;
  const has = p => p.lot_count || p.closed_count;

  if (gid) {
    const gTot = groups.find(x => x.id === gid);
    const gEff = manGroupEffective(gid);
    const hasG = gTot && has(gTot);
    return `
      <div class="man-spark-panel">
        <div class="man-spark-title">${t('man.exp_lbl')} · ${_escHtml(gEff.name)}</div>
        ${kpiPair(gTot, hasG)}
        ${hasG && gTot.pnl_at_expiry == null
          ? `<div class="man-spark-empty" style="padding:4px 0;">${t('man.exp_needs_refresh')}</div>` : ''}
        ${has(total) ? `<div style="border-top:1px solid var(--border);padding-top:4px;">${row(`${t('man.total_lbl')} ${manSelectedUnd} ${manSelectedMonth}`, total)}</div>` : ''}
      </div>`;
  }

  const rows = groups.filter(has).map(g => {
    const icon = (MAN_GROUPS.find(x => x.id === g.id) || {}).icon || '';
    return row(`${icon} ${_escHtml(g.name)}`, g);
  }).join('') + (has(pool) ? row(t('man.pool_lbl'), pool) : '');
  return `
      <div class="man-spark-panel">
        <div class="man-spark-title">${t('man.exp_lbl')} · ${manSelectedUnd} ${manSelectedMonth}</div>
        ${kpiPair(total, has(total))}
        ${has(total) && total.pnl_at_expiry == null
          ? `<div class="man-spark-empty" style="padding:4px 0;">${t('man.exp_needs_refresh')}</div>` : ''}
        <div style="border-top:1px solid var(--border);padding-top:4px;overflow-y:auto;">${rows}</div>
      </div>`;
}

// ── P&L history chart ─────────────────────────────────────────────────────────
// One line chart in #man-hist-container (between the month tiles and the Groups card) with three
// lines: the active group's P&L, the month total's P&L for this und+month, and the whole
// portfolio (every tile's month total, NIFTY + BANKNIFTY, all months, summed per day). All are
// recorded on each Refresh from Zerodha and include the realised P&L of closed legs.
// The x-axis is every recorded day of the tile or the portfolio; a missing value leaves a gap.
function renderHistoryCharts(gid) {
  const id   = 'man-hist-chart';
  const host = document.getElementById('man-hist-chart-wrap');
  if (!host) return;
  destroyChart(id);
  host.innerHTML = `
      <div class="man-spark-panel">
        <div class="man-spark-title">${t('man.pnl_history')} · ${_escHtml(manGroupEffective(gid).name)} / ${t('man.total_lbl')} ${manSelectedUnd} ${manSelectedMonth}</div>
        <div class="man-spark-wrap"><canvas id="${id}"></canvas></div>
        <div id="${id}-empty" class="man-spark-empty" style="display:none;">
          ${t('man.no_history')}<br>${t('man.history_hint')}
        </div>
      </div>`;
  const canvas  = document.getElementById(id);
  const emptyEl = document.getElementById(id + '-empty');
  if (!canvas) return;

  const days = manPnlHistory.filter(day => day.total);
  const byDate = new Map(days.map(day => [day.date, day]));
  const pfByDate = new Map(manPnlPortfolio.map(p => [p.date, p.pnl_now]));
  const labels = [...new Set([...byDate.keys(), ...pfByDate.keys()])].sort();
  if (!labels.length) {
    destroyChart(id);
    canvas.style.display = 'none';
    if (emptyEl) emptyEl.style.display = 'block';
    return;
  }
  canvas.style.display = 'block';
  if (emptyEl) emptyEl.style.display = 'none';

  const groupPnl = labels.map(d => {
    const day = byDate.get(d);
    const g = day && (day.groups || []).find(x => x.id === gid);
    return g && g.lot_count ? g.pnl_now : null;
  });
  const totalPnl = labels.map(d => (byDate.has(d) ? byDate.get(d).total.pnl_now : null));
  const portfolioPnl = labels.map(d => (pfByDate.has(d) ? pfByDate.get(d) : null));
  const groupName = manGroupEffective(gid).name;

  const cssVar = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const line = (label, data, color) => ({
    label,
    data,
    borderColor: color,
    backgroundColor: color,
    borderWidth: 2,
    tension: 0.35,
    fill: false,
    spanGaps: true,
    pointRadius: 3,
    pointHoverRadius: 5,
  });

  mkChart(id, {
    type: 'line',
    data: {
      labels,
      datasets: [
        line(groupName, groupPnl, cssVar('--p02')),
        line(`${t('man.total_lbl')} ${manSelectedUnd} ${manSelectedMonth}`, totalPnl, cssVar('--p04')),
        line(t('man.portfolio_total_lbl'), portfolioPnl, cssVar('--p03')),
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 300 },
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: {
          display: true,
          position: 'top',
          labels: { font: { family: 'var(--fm)', size: 10 }, color: cssVar('--t2'), boxWidth: 12, padding: 8 },
        },
        tooltip: { callbacks: { label: ctx => ' ' + ctx.dataset.label + ' ' + fmtPnl(ctx.parsed.y) } },
      },
      scales: {
        x: {
          ticks: { font: { family: 'var(--fm)', size: 9 }, color: cssVar('--t3'), maxRotation: 0 },
          grid:  { color: cssVar('--border') + '55' },
        },
        y: {
          ticks: { font: { family: 'var(--fm)', size: 9 }, color: cssVar('--t3'), callback: v => fmtPnl(v) },
          grid:  { color: cssVar('--border') + '55' },
        },
      },
    },
  });
}

async function manLoadHistory(month) {
  try {
    const res = await fetch(apiBase() + `/api/v1/portfolio/man-pnl-history?month=${month}&und=${manSelectedUnd}`);
    const data = res.ok ? await res.json() : {};
    manPnlHistory = Array.isArray(data.days) ? data.days : [];
    manPnlPortfolio = Array.isArray(data.portfolio) ? data.portfolio : [];
  } catch(e) {
    manPnlHistory = [];
    manPnlPortfolio = [];
  }
}

// ── Action Logger ─────────────────────────────────────────────────────────────
function manLogAction(action, lotKey, fromGroup, toGroup) {
  fetch(apiBase() + '/api/v1/portfolio/adjust-position-action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      date:           (state.marketData.NIFTY || {}).date  || '',
      month:          manSelectedMonth || '',
      action,
      lot_key:        lotKey,
      from_group:     fromGroup || '',
      to_group:       toGroup   || '',
      nifty_spot:     (state.marketData.NIFTY     || {}).close || null,
      banknifty_spot: (state.marketData.BANKNIFTY || {}).close || null,
    }),
  }).catch(() => {});
}

// ── Section 3: Pool ───────────────────────────────────────────────────────────
function renderPool() {
  const el = document.getElementById('man-pool-container');
  if (!el) return;

  const allLots = manPositions().filter(p => p.exp === manSelectedMonth && p.und === manSelectedUnd).flatMap(manLots);
  const poolLots = allLots.filter(lot => !manAssign[lot.lotKey]);
  const assignedCount = allLots.filter(lot => manAssign[lot.lotKey]).length;

  const col1 = poolLots.filter((_, i) => i % 4 === 0);
  const col2 = poolLots.filter((_, i) => i % 4 === 1);
  const col3 = poolLots.filter((_, i) => i % 4 === 2);
  const col4 = poolLots.filter((_, i) => i % 4 === 3);

  const undClr = u => u === 'NIFTY' ? 'var(--p02)' : 'var(--p04)';
  const undBg  = u => u === 'NIFTY' ? 'var(--p02-bg)' : 'var(--p04-bg)';

  function lotRow(lot) {
    const lotBadge = lot.nLots > 1
      ? `<span style="font-family:var(--fm);font-size:8px;font-weight:700;padding:0 3px;
                      border-radius:2px;background:var(--surface);border:1px solid var(--border);
                      color:var(--t3);flex-shrink:0;">L${lot.lotIdx}</span>`
      : '';
    return `<div class="man-row" draggable="true"
        ondragstart="manDragStart(event,'${lot.lotKey}')" ondragend="manDragEnd(event)">
      <span class="man-drag-handle" style="font-size:11px;">⠿</span>
      <span style="font-family:var(--fm);font-size:8px;font-weight:700;padding:1px 4px;border-radius:2px;
                   background:${undBg(lot.und)};color:${undClr(lot.und)};flex-shrink:0;">
        ${lot.und === 'BANKNIFTY' ? 'BNK' : 'NF'}
      </span>
      ${lotBadge}
      <span style="font-family:var(--fm);font-size:10px;font-weight:500;flex:1;min-width:0;
                   white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${_escHtml(lot.full)}</span>
      <span class="inst-badge ${lot.type.toLowerCase()}" style="flex-shrink:0;font-size:9px;padding:1px 4px;">${lot.type}</span>
      <span class="side-badge ${lot.side.toLowerCase()}" style="flex-shrink:0;font-size:9px;padding:1px 4px;">${lot.side === 'Long' ? 'L' : 'S'}</span>
      <span class="${manPnlCls(lot.lotPnl)}" style="font-family:var(--fm);font-size:10px;flex-shrink:0;">${manPnlCell(lot.lotPnl)}</span>
    </div>`;
  }

  function colHtml(lots) {
    return lots.length
      ? lots.map(lotRow).join('')
      : `<div style="padding:16px 8px;font-family:var(--fm);font-size:11px;color:var(--t4);text-align:center;">—</div>`;
  }

  el.innerHTML = `
    <div class="card">
      <div class="card-hdr">
        <span class="card-title">${t('man.pool_title')}${manSelectedUnd || ''} ${manSelectedMonth || '—'}</span>
        <span class="card-sub">${poolLots.length} ${t('man.unassigned')}${assignedCount} ${t('man.in_groups')}</span>
      </div>
      <div class="man-pool-2col"
           ondragover="event.preventDefault();this.style.background='var(--surface2)'"
           ondragleave="this.style.background=''"
           ondrop="manDropToPool(event);this.style.background=''">
        <div class="man-pool-col">${colHtml(col1)}</div>
        <div class="man-pool-col">${colHtml(col2)}</div>
        <div class="man-pool-col">${colHtml(col3)}</div>
        <div class="man-pool-col">${colHtml(col4)}</div>
      </div>
    </div>`;
}

// ── Drag-drop ─────────────────────────────────────────────────────────────────
export function manDragStart(e, lotKey) {
  _manDrag = lotKey;
  e.dataTransfer.setData('text/plain', lotKey);
  e.dataTransfer.effectAllowed = 'move';
  setTimeout(() => { if (e.target) e.target.classList.add('dragging'); }, 0);
}
export function manDragEnd(e) {
  _manDrag = null;
  if (e.target) e.target.classList.remove('dragging');
}
export function manDropToGroup(e, gid) {
  e.preventDefault();
  const lotKey = e.dataTransfer.getData('text/plain') || _manDrag;
  if (!lotKey) return;
  const prevGroup = manAssign[lotKey] || '';
  manAssign[lotKey] = gid;
  manLogAction('assign', lotKey, prevGroup, gid);
  manSave(manSelectedMonth);
  renderTabStrip();
  renderActiveGroupCard();
  renderPool();
}
export function manDropToPool(e) {
  e.preventDefault();
  const lotKey = e.dataTransfer.getData('text/plain') || _manDrag;
  if (!lotKey) return;
  const prevGroup = manAssign[lotKey] || '';
  delete manAssign[lotKey];
  manLogAction('unassign', lotKey, prevGroup, '');
  manSave(manSelectedMonth);
  renderTabStrip();
  renderActiveGroupCard();
  renderPool();
}
export function manRemove(lotKey) {
  const prevGroup = manAssign[lotKey] || '';
  delete manAssign[lotKey];
  manLogAction('remove', lotKey, prevGroup, '');
  manSave(manSelectedMonth);
  renderTabStrip();
  renderActiveGroupCard();
  renderPool();
}

// ── Name / View ───────────────────────────────────────────────────────────────
export function manSaveName(gid, name) {
  if (!manGroupState[gid]) manGroupState[gid] = {};
  manGroupState[gid].name = name;
  manSave(manSelectedMonth);
}
export function manToggleView(gid) {
  if (!manGroupState[gid]) manGroupState[gid] = {};
  const current = manGroupEffective(gid).view;
  manGroupState[gid].view = current === 'bull' ? 'bear' : 'bull';
  manSave(manSelectedMonth);
  renderActiveGroupCard();
}

// ── CSV Export ────────────────────────────────────────────────────────────────
export function manSaveCsv() {
  if (!manSelectedMonth) { alert(t('man.alert_select_month')); return; }
  const today = new Date().toISOString().slice(0, 10);
  const hdr = ['Date','Month','Group','View','Instrument','Lot','Underlying','Expiry',
                'Type','Side','Qty','Entry','@SL_PnL','@Target_PnL','PnL_Now'];
  const rowData = [];
  const allLots = manPositions().filter(p => p.exp === manSelectedMonth && p.und === manSelectedUnd).flatMap(manLots);
  for (const g of MAN_GROUPS) {
    const eff   = manGroupEffective(g.id);
    const gLots = allLots.filter(lot => manAssign[lot.lotKey] === g.id);
    for (const lot of gLots) {
      const sc_    = (state.scenarioLevels[lot.und] || {})[eff.view] || {};
      const pnlSL  = sc_.sl     != null ? manPayoff(lot, sc_.sl).toFixed(0)     : '';
      const pnlTgt = sc_.target != null ? manPayoff(lot, sc_.target).toFixed(0) : '';
      rowData.push([today, manSelectedMonth, eff.name, eff.view.toUpperCase(),
        lot.instrument, 'L'+lot.lotIdx, lot.und, lot.exp, lot.type, lot.side,
        lot.lotSz, lot.avg.toFixed(2), pnlSL, pnlTgt, lot.lotPnl == null ? '' : lot.lotPnl.toFixed(0)]);
    }
  }
  if (!rowData.length) { alert(t('man.alert_no_lots')); return; }
  const csv = [hdr, ...rowData].map(r => r.join(',')).join('\n');
  const blob = new Blob([csv], { type: 'text/csv' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `manoeuvre_${manSelectedMonth}_${today}.csv`;
  document.body.appendChild(a); a.click();
  document.body.removeChild(a); URL.revokeObjectURL(a.href);
}

// ── Save P&L Snapshot ─────────────────────────────────────────────────────────
export async function manSavePnlSnapshot() {
  if (!manSelectedUnd || !manSelectedMonth) return;
  const btn = document.getElementById('man-save-pnl-btn');
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const setup = await manFetchSetup(manSelectedUnd, manSelectedMonth);
    const saved = await manRecordHistory(manSelectedUnd, manSelectedMonth, setup);
    if (saved) {
      await Promise.all([manLoadHistory(manSelectedMonth), manLoadTrends()]);
      renderHistoryCharts(manActiveTab);
      renderMonthTiles();
    }
  } catch (e) {
    console.warn('[manoeuvre] manual P&L save failed', e);
  } finally {
    const b = document.getElementById('man-save-pnl-btn');
    if (b) { b.disabled = false; b.textContent = t('man.save_pnl_btn'); }
  }
}

// ── Init ──────────────────────────────────────────────────────────────────────
export async function initManoeuvre() {
  const months = manActiveMonths();
  manSelectedMonth = months[0];
  manSelectedUnd   = 'NIFTY';
  await manLoad(manSelectedMonth);
  manActiveTab = 'anchor';

  await Promise.all([manLoadHistory(manSelectedMonth), manLoadClosed(manSelectedUnd, manSelectedMonth)]);

  renderMonthTiles();
  renderTabStrip();
  renderActiveGroupCard();
  renderPool();
  manLoadTrends().then(renderMonthTiles);
}

// ── F46 P2: Refresh from Zerodha ──────────────────────────────────────────────
// Manual, read-only. One Kite read fills every month tile; the live legs replace that
// und+month's rows on this page only (manPositions). Group assignments hold because live legs
// carry the same `full` (lotKey) as DB rows. Outcome text goes in the Zerodha chip note.
const _LIVE_LOGIN_REASONS = {
  not_configured: 'man.live_reason_not_configured',
  not_logged_in:  'man.live_reason_not_logged_in',
  token_expired:  'man.live_reason_token_expired',
};

// After a refresh, for every refreshed tile: store today's closed legs against their groups, reload
// the tile's closed legs, then record today's P&L point (open + realised). Each tile's setup is
// loaded (DB / browser copy) rather than taken from the page, because the automatic refresh on open
// can finish before the page has loaded its own setup.
async function manRecordLiveTiles(keys, closedByKey) {
  for (const key of keys) {
    const [und, month] = key.split('|');
    const setup = await manFetchSetup(und, month);
    try {
      await manRecordClosed(und, month, manClosedRows(closedByKey[key], setup));
    } catch (e) {
      console.warn('[manoeuvre] closed-legs record failed for', key, e);
    }
    await manLoadClosed(und, month);
    try {
      await manRecordHistory(und, month, setup);
    } catch (e) {
      console.warn('[manoeuvre] history record failed for', key, e);
    }
  }
  if (manSelectedMonth) await manLoadHistory(manSelectedMonth);
}

function _manLiveNote(text) {
  const el = document.getElementById('man-kite-chip-note');
  if (el) el.textContent = text || '';
}

export async function manRefreshLive() {
  if (_manLiveBusy) return;
  _manLiveBusy = true;
  const btn = document.getElementById('man-live-refresh-btn');
  if (btn) { btn.disabled = true; btn.textContent = t('man.live_refreshing'); }
  _manLiveNote('');
  try {
    const monthIdxs = manActiveMonths().map(m => MONTH_NAMES.indexOf(m) + 1);
    const data = await fetchManoeuvreLiveAll(monthIdxs);
    const views = (data && Array.isArray(data.views)) ? data.views : [];
    const byKey = {};
    const closedByKey = {};
    for (const v of views) {
      if (v && v.available && v.exp) {
        byKey[v.underlying + '|' + v.exp] = liveLegsToRows(v);
        closedByKey[v.underlying + '|' + v.exp] = Array.isArray(v.closed_legs) ? v.closed_legs : [];
      }
    }
    if (Object.keys(byKey).length) {
      _manLiveByKey  = byKey;
      _manSpotByKey  = Object.fromEntries(views
        .filter(v => v && v.available && v.exp && v.spot != null)
        .map(v => [v.underlying + '|' + v.exp, v.spot]));
      const d = new Date(data.fetched_at);
      _manLiveNote(t('man.live_refreshed') + ' ' + (isNaN(d.getTime()) ? '' : d.toLocaleTimeString()));
      await manRecordLiveTiles(Object.keys(byKey), closedByKey);
      await manLoadTrends();
    } else {
      const first = views.find(v => v && v.reason) || {};
      _manLiveNote(_LIVE_LOGIN_REASONS[first.reason] ? t(_LIVE_LOGIN_REASONS[first.reason])
                                                     : (first.message || t('man.live_error')));
      if (first.reason === 'token_expired' || first.reason === 'not_logged_in') loadKiteStatus();
    }
  } catch (e) {
    _manLiveNote(t('man.live_error'));
  } finally {
    _manLiveBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = t('man.live_refresh_btn'); }
    renderMonthTiles();
    renderTabStrip();
    renderActiveGroupCard();
    renderPool();
  }
}
