// ── Risk-Reward section ───────────────────────────────────────────────────────
import { t } from '../shared/i18n.js';
import { state } from './state.js';
import { fmtPnl, pnlClass } from './utils.js';
import { apiBase } from './api.js';

let _activeScenUnd = null;

// 5-dot proximity indicator: ●●●○○  filled count = round(pct/20)
function _dots(pct, filledColor) {
  const n = Math.round(Math.max(0, Math.min(100, pct)) / 20);
  return Array.from({ length: 5 }, (_, i) =>
    `<span style="color:${i < n ? filledColor : 'var(--border)'};font-size:9px;line-height:1">●</span>`
  ).join('');
}

// Bull = FUT Long, CE Long, PE Short  |  Bear = FUT Short, CE Short, PE Long
export function getBullBear(p) {
  if (p.type === 'FUT') return p.side === 'Long' ? 'bull' : 'bear';
  if (p.type === 'CE')  return p.side === 'Long' ? 'bull' : 'bear';
  if (p.type === 'PE')  return p.side === 'Short' ? 'bull' : 'bear';
  return 'bull';
}

// ── localStorage history ──────────────────────────────────────────────────────
export function loadHistory() {
  try { return JSON.parse(localStorage.getItem('rrHistory') || '[]'); } catch { return []; }
}

export function saveToday() {
  const history = loadHistory();
  const todayStr = state.marketData.NIFTY && state.marketData.NIFTY.date;
  if (!todayStr) return;
  const niftyPnl  = state.positions.filter(p => p.und === 'NIFTY').reduce((s, p) => s + p.pnl, 0);
  const bnknPnl   = state.positions.filter(p => p.und === 'BANKNIFTY').reduce((s, p) => s + p.pnl, 0);
  const existing  = history.find(h => h.date === todayStr);
  if (!existing || !existing.nifty) {
    const idx = history.findIndex(h => h.date === todayStr);
    const entry = { date: todayStr, nifty: state.marketData.NIFTY.close, banknifty: (state.marketData.BANKNIFTY || {}).close, asml: (state.marketData.ASML || {}).close || null, niftyPnl, bnknPnl };
    if (idx >= 0) history[idx] = entry; else history.push(entry);
    if (history.length > 30) history.shift();
    try { localStorage.setItem('rrHistory', JSON.stringify(history)); } catch {}
  }
}

export async function syncPriceHistory() {
  try {
    const serverDays = await fetch(apiBase() + '/api/v1/portfolio/price-history').then(r => r.json());
    if (!Array.isArray(serverDays) || !serverDays.length) return;
    const history = loadHistory();
    let changed = false;
    serverDays.forEach(sd => {
      const existing = history.find(h => h.date === sd.date);
      if (!existing) {
        history.push({ date: sd.date, nifty: sd.nifty, banknifty: sd.banknifty,
                       niftyPnl: sd.niftyPnl ?? null, bnknPnl: sd.bnknPnl ?? null,
                       niftyRPnl: sd.niftyRPnl ?? null, bnknRPnl: sd.bnknRPnl ?? null });
        changed = true;
      } else {
        if (!existing.nifty || !existing.banknifty) {
          existing.nifty = sd.nifty; existing.banknifty = sd.banknifty; changed = true;
        }
        if (sd.niftyPnl != null && (existing.niftyPnl == null || existing.niftyPnl === undefined)) {
          existing.niftyPnl = sd.niftyPnl; existing.bnknPnl = sd.bnknPnl ?? null; changed = true;
        }
        if (sd.niftyRPnl != null) {
          existing.niftyRPnl = sd.niftyRPnl; existing.bnknRPnl = sd.bnknRPnl ?? null; changed = true;
        }
      }
    });
    if (changed) {
      history.sort((a, b) => new Date(a.date.replace(/-/g, ' ')) - new Date(b.date.replace(/-/g, ' ')));
      if (history.length > 60) history.splice(0, history.length - 60);
      try { localStorage.setItem('rrHistory', JSON.stringify(history)); } catch {}
    }
  } catch (e) { /* non-critical */ }
}

export function getProgressDir(und, mode) {
  const history = loadHistory();
  if (history.length < 2) return 'neutral';
  if (!state.scenarioLevels?.[und]?.[mode]) return 'neutral';
  const key = und === 'NIFTY' ? 'nifty' : 'banknifty';
  const todayC = history[history.length - 1][key];
  const yestC  = history[history.length - 2][key];
  const { sl, target } = state.scenarioLevels[und][mode];
  const isBull = target > sl;
  const todayPct = isBull ? (todayC - sl) / (target - sl) : (sl - todayC) / (sl - target);
  const yestPct  = isBull ? (yestC  - sl) / (target - sl) : (sl - yestC)  / (sl - target);
  return todayPct > yestPct ? 'toward' : todayPct < yestPct ? 'away' : 'neutral';
}

export function computeScen(sl, target, current, delta) {
  const isBull = target > sl;
  const pct = isBull
    ? Math.max(0, Math.min(100, (current - sl)   / (target - sl)   * 100))
    : Math.max(0, Math.min(100, (sl   - current) / (sl   - target) * 100));
  const risk    = Math.abs(current - sl);
  const reward  = Math.abs(target  - current);
  const rr      = reward / risk;
  const pnlTgt  = Math.round(delta * (target - current));
  const pnlSL   = Math.round(delta * (sl     - current));
  return { isBull, pct, risk, reward, rr, pnlTgt, pnlSL };
}

export function renderScenCard(und, mode) {
  if (!_hasScenLevels(und)) return '';
  const current = state.marketData[und].close;
  const isBull  = mode === 'bull';
  const { sl, target } = state.scenarioLevels[und][mode];
  const sc  = computeScen(sl, target, current, state.portDelta[und]);
  const dir = getProgressDir(und, mode);
  const pct = sc.pct.toFixed(1);
  const rrColor    = sc.rr >= 1 ? 'var(--pos)' : 'var(--neg)';
  const dirLabel   = dir === 'toward' ? t('rr.dir_toward') : dir === 'away' ? t('rr.dir_away') : t('rr.dir_neutral');
  const dirColor   = dir === 'toward' ? 'var(--pos)' : dir === 'away' ? 'var(--p03)' : 'var(--t3)';
  const groupPnl   = state.positions.filter(p => p.und === und && getBullBear(p) === mode).reduce((s, p) => s + p.pnl, 0);
  const cls        = isBull ? 'bull' : 'bear';
  return `<div class="scen-card ${cls}">
    <div class="scen-hdr">
      <div class="scen-title">${isBull ? t('rr.bull_view') : t('rr.bear_view')}</div>
      <span class="scen-badge ${cls}">${isBull ? t('rr.badge_bullish') : t('rr.badge_bearish')}</span>
    </div>
    <div class="scen-bar-labels">
      <span>${t('rr.sl_label')}${sl.toLocaleString('en-IN')}</span>
      <span>${t('rr.target_label')}${target.toLocaleString('en-IN')}</span>
    </div>
    <div class="scen-bar-wrap">
      <div class="scen-bar-outer">
        <div class="scen-bar-fill ${dir}" style="width:${pct}%"></div>
      </div>
      <div class="scen-bar-marker ${dir}" style="left:${pct}%"></div>
      <div class="scen-bar-current ${dir}" style="left:${pct}%">▲ ${current.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</div>
    </div>
    <div class="scen-progress" style="color:${dirColor}">${dirLabel} &nbsp;·&nbsp; ${pct}%</div>
    <div class="scen-stats">
      <div class="scen-stat"><div class="scen-stat-lbl">${t('rr.risk_pts')}</div><div class="scen-stat-val neg">${sc.risk.toFixed(0)}</div></div>
      <div class="scen-stat"><div class="scen-stat-lbl">${t('rr.reward_pts')}</div><div class="scen-stat-val pos">${sc.reward.toFixed(0)}</div></div>
      <div class="scen-stat"><div class="scen-stat-lbl">${t('rr.rr_label')}</div><div class="scen-stat-val" style="color:${rrColor}">1 : ${sc.rr.toFixed(2)}</div></div>
      <div class="scen-stat"><div class="scen-stat-lbl">${t('rr.progress')}</div><div class="scen-stat-val" style="color:${dirColor}">${pct}%</div></div>
    </div>
    <div class="scen-impact">
      <div class="scen-impact-row">
        <span class="scen-impact-lbl">${isBull ? t('rr.current_bull_bets') : t('rr.current_bear_bets')}</span>
        <span class="${groupPnl >= 0 ? 'pos' : 'neg'}" style="font-family:var(--fm);font-size:12px;font-weight:600">${fmtPnl(groupPnl)}</span>
      </div>
      <div class="scen-impact-row">
        <span class="scen-impact-lbl">${t('rr.portfolio_at_target')} (${target.toLocaleString('en-IN')}):</span>
        <span class="${sc.pnlTgt >= 0 ? 'pos' : 'neg'}" style="font-family:var(--fm);font-size:12px;font-weight:600">${fmtPnl(sc.pnlTgt)}</span>
      </div>
      <div class="scen-impact-row">
        <span class="scen-impact-lbl">${t('rr.portfolio_at_sl')} (${sl.toLocaleString('en-IN')}):</span>
        <span class="${sc.pnlSL >= 0 ? 'pos' : 'neg'}" style="font-family:var(--fm);font-size:12px;font-weight:600">${fmtPnl(sc.pnlSL)}</span>
      </div>
    </div>
  </div>`;
}

export function renderView(und, mode) {
  const isBull = mode === 'bull';
  const tagCls = isBull ? 'bull' : 'bear';
  const label  = isBull ? t('rr.bull_view_tag') : t('rr.bear_view_tag');
  return `
    <div class="rr-view-hdr">
      <span class="rr-view-tag ${tagCls}">${label}</span>
      <div class="line"></div>
    </div>
    <div class="rr-view-grid">
      <div>${renderScenCard(und, mode)}</div>
      <div>${renderBullBearTable(und, mode)}</div>
    </div>`;
}

export function renderBullBearKpis(und) {
  if (!_hasScenLevels(und)) return '';
  const exp = p => state.currentExpiry === 'ALL' || p.exp === state.currentExpiry;
  const bullPnl = state.positions.filter(p => p.und === und && exp(p) && getBullBear(p) === 'bull').reduce((s, p) => s + p.pnl, 0);
  const bearPnl = state.positions.filter(p => p.und === und && exp(p) && getBullBear(p) === 'bear').reduce((s, p) => s + p.pnl, 0);
  const bullCnt = state.positions.filter(p => p.und === und && exp(p) && getBullBear(p) === 'bull').length;
  const bearCnt = state.positions.filter(p => p.und === und && exp(p) && getBullBear(p) === 'bear').length;
  const spot    = state.marketData[und].close;
  return `<div class="kpi-row c4" style="margin-bottom:16px;">
    <div class="kpi"><div class="kpi-label">${t('rr.current_pnl')}</div><div class="kpi-value ${pnlClass(bullPnl + bearPnl)}">${fmtPnl(bullPnl + bearPnl)}</div><div class="kpi-sub">${t('rr.bull_bear_combined')}</div></div>
    <div class="kpi"><div class="kpi-label">${t('rr.bull_bets_pnl')}</div><div class="kpi-value ${pnlClass(bullPnl)}">${fmtPnl(bullPnl)}</div><div class="kpi-sub">${bullCnt} pos · FUT Long · CE Long · PE Short</div></div>
    <div class="kpi"><div class="kpi-label">${t('rr.bear_bets_pnl')}</div><div class="kpi-value ${pnlClass(bearPnl)}">${fmtPnl(bearPnl)}</div><div class="kpi-sub">${bearCnt} pos · FUT Short · CE Short · PE Long</div></div>
    <div class="kpi"><div class="kpi-label">${und} Spot</div><div class="kpi-value" style="font-family:var(--fm)">${spot.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</div><div class="kpi-sub">${state.marketData[und].date}</div></div>
  </div>`;
}

export function renderBullBearTable(und, mode) {
  const grp    = state.positions.filter(p => p.und === und && (state.currentExpiry === 'ALL' || p.exp === state.currentExpiry) && getBullBear(p) === mode);
  const isBull = mode === 'bull';
  const total  = grp.reduce((s, p) => s + p.pnl, 0);
  return `<div class="card" style="margin-bottom:14px;">
    <div class="card-hdr">
      <span class="card-title" style="color:${isBull ? 'var(--p01)' : 'var(--neg)'}">${isBull ? '▲' : '▼'} ${und} ${isBull ? t('rr.bull_positions') : t('rr.bear_positions')}</span>
      <span class="card-sub">${grp.length} pos · ${fmtPnl(total)} · ${isBull ? 'FUT Long · CE Long · PE Short' : 'FUT Short · CE Short · PE Long'}</span>
    </div>
    <div class="card-body" style="padding:0">
      <div class="tbl-wrap">
        <table>
          <thead><tr><th>Instrument</th><th>Exp</th><th>${t('rr.col_type')}</th><th>Side</th><th>Qty</th><th>${t('rr.col_avg')}</th><th>${t('rr.col_ltp')}</th><th>${t('rr.col_pnl')}</th></tr></thead>
          <tbody>${grp.map(p => `<tr>
            <td>${p.full}</td>
            <td><span class="exp-badge ${p.exp.toLowerCase()}">${p.exp}</span></td>
            <td><span class="inst-badge ${p.type.toLowerCase()}">${p.type}</span></td>
            <td><span class="side-badge ${p.side.toLowerCase()}">${p.side}</span></td>
            <td class="val">${p.qty.toLocaleString ? p.qty.toLocaleString('en-IN') : p.qty}</td>
            <td class="val">${p.type === 'FUT' ? '₹' + p.avg.toLocaleString('en-IN', { minimumFractionDigits: 2 }) : p.avg.toFixed(2)}</td>
            <td class="val">${p.type === 'FUT' ? '₹' + p.ltp.toLocaleString('en-IN', { minimumFractionDigits: 2 }) : p.ltp.toFixed(2)}</td>
            <td class="${pnlClass(p.pnl)}">${fmtPnl(p.pnl)}</td>
          </tr>`).join('')}</tbody>
        </table>
      </div>
      <div class="tbl-footer">
        <span class="lbl">${isBull ? 'Bull' : 'Bear'} Total:</span>
        <span class="val ${pnlClass(total)}">${fmtPnl(total)}</span>
      </div>
    </div>
  </div>`;
}

export function renderRRHistory() {
  const history = loadHistory();
  if (!history.length) return `<div class="info-note" style="margin-top:18px;">${t('rr.no_history_hint')}</div>`;
  if (!_hasScenLevels('NIFTY') || !_hasScenLevels('BANKNIFTY')) return '';
  const rows = [...history].reverse().map((h, i) => {
    const isToday = h.date === state.marketData.NIFTY?.date;
    const nBull = computeScen(state.scenarioLevels.NIFTY.bull.sl,     state.scenarioLevels.NIFTY.bull.target,     h.nifty,     state.portDelta.NIFTY).pct;
    const nBear = computeScen(state.scenarioLevels.NIFTY.bear.sl,     state.scenarioLevels.NIFTY.bear.target,     h.nifty,     state.portDelta.NIFTY).pct;
    const bBull = computeScen(state.scenarioLevels.BANKNIFTY.bull.sl, state.scenarioLevels.BANKNIFTY.bull.target, h.banknifty, state.portDelta.BANKNIFTY).pct;
    const bBear = computeScen(state.scenarioLevels.BANKNIFTY.bear.sl, state.scenarioLevels.BANKNIFTY.bear.target, h.banknifty, state.portDelta.BANKNIFTY).pct;
    const prev  = history[history.length - 1 - (i + 1)];
    const arrow = (cur, prevVal) => !prev ? '—' : cur > prevVal ? '<span style="color:var(--pos)">↑</span>' : cur < prevVal ? '<span style="color:var(--p03)">↓</span>' : '=';
    const prevNBull = prev ? computeScen(state.scenarioLevels.NIFTY.bull.sl,     state.scenarioLevels.NIFTY.bull.target,     prev.nifty,     state.portDelta.NIFTY).pct     : null;
    const prevNBear = prev ? computeScen(state.scenarioLevels.NIFTY.bear.sl,     state.scenarioLevels.NIFTY.bear.target,     prev.nifty,     state.portDelta.NIFTY).pct     : null;
    const prevBBull = prev ? computeScen(state.scenarioLevels.BANKNIFTY.bull.sl, state.scenarioLevels.BANKNIFTY.bull.target, prev.banknifty, state.portDelta.BANKNIFTY).pct : null;
    const prevBBear = prev ? computeScen(state.scenarioLevels.BANKNIFTY.bear.sl, state.scenarioLevels.BANKNIFTY.bear.target, prev.banknifty, state.portDelta.BANKNIFTY).pct : null;
    const hasPnl    = h.niftyPnl != null;
    const totalPnl  = hasPnl ? h.niftyPnl + h.bnknPnl : null;
    const hasRPnl   = h.niftyRPnl != null;
    const totalRPnl = hasRPnl ? h.niftyRPnl + h.bnknRPnl : null;
    const pnlCell   = (v) => v == null ? `<td class="val" style="color:var(--t3)">—</td>`
      : `<td class="${v >= 0 ? 'pos' : 'neg'}">${fmtPnl(v)}</td>`;
    const arrowPnl  = (cur, p) => !p || p.niftyPnl == null ? '' :
      cur > (p.niftyPnl + p.bnknPnl) ? '<span style="color:var(--pos)">↑</span>' :
      cur < (p.niftyPnl + p.bnknPnl) ? '<span style="color:var(--p03)">↓</span>' : '=';
    const s = isToday ? 'font-weight:600;background:var(--surface2)' : '';
    if (!h.nifty || !h.banknifty) return '';
    const dotCell = (pct, prev, color) =>
      `<td class="val" style="white-space:nowrap">${arrow(pct, prev)} ${_dots(pct, color)} ${pct.toFixed(1)}%</td>`;
    return `<tr style="${s}">
      <td class="val">${h.date}${isToday ? ' ◀' : ''}</td>
      <td class="val">${h.nifty.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
      <td class="val">${h.banknifty.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
      ${pnlCell(hasPnl ? h.niftyPnl : null)}
      ${pnlCell(hasPnl ? h.bnknPnl : null)}
      ${hasPnl ? `<td class="${totalPnl >= 0 ? 'pos' : 'neg'}" style="font-weight:600">${arrowPnl(totalPnl, prev)} ${fmtPnl(totalPnl)}</td>` : `<td class="val" style="color:var(--t3)">—</td>`}
      ${pnlCell(totalRPnl)}
      ${dotCell(nBull, prevNBull, 'var(--p01)')}
      ${dotCell(nBear, prevNBear, 'var(--neg)')}
      ${dotCell(bBull, prevBBull, 'var(--p01)')}
      ${dotCell(bBear, prevBBear, 'var(--neg)')}
    </tr>`;
  }).join('');
  return `<div class="card" style="margin-top:18px;">
    <div class="card-hdr">
      <span class="card-title">${t('rr.daily_history')}</span>
      <span class="card-sub">${t('rr.history_sub')}</span>
    </div>
    <div class="card-body" style="padding:0">
      <div class="tbl-wrap">
        <table>
          <thead>
            <tr>
              <th rowspan="2">${t('rr.col_date')}</th>
              <th rowspan="2">NIFTY</th>
              <th rowspan="2">BANKNIFTY</th>
              <th rowspan="2">${t('rr.col_n_unreal')}</th>
              <th rowspan="2">${t('rr.col_bn_unreal')}</th>
              <th rowspan="2">${t('rr.col_total_unreal')}</th>
              <th rowspan="2">${t('rr.col_realized')}</th>
              <th colspan="2" style="text-align:center;border-bottom:1px solid var(--border)">NIFTY Progress</th>
              <th colspan="2" style="text-align:center;border-bottom:1px solid var(--border)">BANKNIFTY Progress</th>
            </tr>
            <tr>
              <th style="color:var(--p01)">▲ Bull</th>
              <th style="color:var(--neg)">▼ Bear</th>
              <th style="color:var(--p01)">▲ Bull</th>
              <th style="color:var(--neg)">▼ Bear</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  </div>`;
}

function _hasScenLevels(und) {
  return state.scenarioLevels?.[und]?.bull && state.scenarioLevels?.[und]?.bear
      && state.marketData?.[und];
}

function _refreshScenRows() {
  document.querySelectorAll('#scen-compact-tbl .scen-row').forEach(r => {
    const on = r.dataset.und === _activeScenUnd;
    r.classList.toggle('scen-row-active', on);
    r.style.background = on ? 'var(--surface2)' : '';
    const chevron = r.querySelector('.scen-row-chevron');
    if (chevron) chevron.textContent = on ? '▾' : '▸';
  });
}

function _refreshScenPanel() {
  const sectionsEl = document.getElementById('scen-instrument-sections');
  if (!sectionsEl) return;
  if (!_activeScenUnd || !_hasScenLevels(_activeScenUnd)) { sectionsEl.innerHTML = ''; return; }
  const und = _activeScenUnd;
  sectionsEl.innerHTML = `<div id="scen-section-${und.toLowerCase()}"
    style="padding-top:16px;border-top:2px solid var(--p01)">
    ${renderBullBearKpis(und)}${renderView(und, 'bull')}${renderView(und, 'bear')}
  </div>`;
}

export function renderScenarios() {
  const allInsts = Object.keys(state.scenarioLevels || {}).filter(und => _hasScenLevels(und));
  const activeInsts = state.currentUnd === 'ALL'
    ? allInsts
    : allInsts.filter(und => und === state.currentUnd);

  const deltaSubParts = allInsts.map(und => `${und} ${state.portDelta[und] ?? '—'}`).join(' · ');

  // ── Summary table — always visible, 2 rows per instrument (bull + bear) ──
  const summaryRows = activeInsts.flatMap(und =>
    ['bull', 'bear'].map(mode => {
      const isBull   = mode === 'bull';
      const { sl, target } = state.scenarioLevels[und][mode];
      const cur      = state.marketData[und].close;
      const sc       = computeScen(sl, target, cur, state.portDelta[und]);
      const dir      = getProgressDir(und, mode);
      const dirIcon  = dir === 'toward' ? '<span style="color:var(--pos)">↑</span>'
                     : dir === 'away'   ? '<span style="color:var(--p03)">↓</span>' : '—';
      const dotColor = dir === 'toward' ? 'var(--pos)' : dir === 'away' ? 'var(--p03)' : (isBull ? 'var(--p01)' : 'var(--neg)');
      const groupPnl = state.positions.filter(p => p.und === und && getBullBear(p) === mode).reduce((s, p) => s + p.pnl, 0);
      const isActive = _activeScenUnd === und;
      return `<tr class="scen-row${isActive ? ' scen-row-active' : ''}" data-und="${und}"
        style="cursor:pointer${isActive ? ';background:var(--surface2)' : ''}">
        <td>
          <span style="font-family:var(--fm);font-size:10px;font-weight:600;padding:2px 7px;border-radius:3px;background:var(--surface2);color:var(--t2)">${und}</span>
          <span style="font-family:var(--fm);font-size:10px;font-weight:600;padding:2px 7px;border-radius:3px;background:${isBull ? 'var(--p01-bg)' : 'var(--neg-bg)'};color:${isBull ? 'var(--p01)' : 'var(--neg)'}">${isBull ? 'Bull' : 'Bear'}</span>
        </td>
        <td class="val">${sl.toLocaleString('en-IN')}</td>
        <td class="val" style="font-weight:600">${cur.toLocaleString('en-IN', { minimumFractionDigits: 2 })}</td>
        <td class="val">${target.toLocaleString('en-IN')}</td>
        <td class="val" style="white-space:nowrap">${dirIcon} ${_dots(sc.pct, dotColor)} ${sc.pct.toFixed(1)}%</td>
        <td class="val" style="color:${sc.rr >= 1 ? 'var(--pos)' : 'var(--neg)'};font-weight:600">1 : ${sc.rr.toFixed(2)}</td>
        <td class="${pnlClass(groupPnl)}">${fmtPnl(groupPnl)}</td>
        <td class="${sc.pnlTgt >= 0 ? 'pos' : 'neg'}">${fmtPnl(sc.pnlTgt)}</td>
        <td class="${sc.pnlSL >= 0 ? 'pos' : 'neg'}">${fmtPnl(sc.pnlSL)}</td>
        <td class="scen-row-chevron" style="font-size:10px;color:var(--t3);font-family:var(--fm);text-align:center">${isActive ? '▾' : '▸'}</td>
      </tr>`;
    })
  ).join('');

  const summaryCard = document.getElementById('scen-summary-card');
  if (summaryCard) {
    summaryCard.innerHTML = `
      <div class="card-hdr">
        <span class="card-title">${t('rr.rr_summary')}</span>
        <span class="card-sub">Δ: ${deltaSubParts || '—'} · ↑ toward target · click row for positions &amp; detail</span>
      </div>
      <div class="card-body" style="padding:0">
        <div class="tbl-wrap">
          <table id="scen-compact-tbl">
            <thead><tr>
              <th>${t('rr.col_scenario')}</th>
              <th>${t('rr.col_stop_loss')}</th>
              <th>${t('rr.col_current')}</th>
              <th>${t('rr.col_target')}</th>
              <th>${t('rr.col_progress')}</th>
              <th>${t('rr.col_rr')}</th>
              <th>${t('rr.col_current_pnl')}</th>
              <th>${t('rr.col_at_target')}</th>
              <th>${t('rr.col_at_stop')}</th>
              <th></th>
            </tr></thead>
            <tbody>${summaryRows || '<tr><td colspan="10" style="text-align:center;padding:16px;color:var(--t3);font-family:var(--fm);font-size:12px">No scenario levels configured</td></tr>'}</tbody>
          </table>
        </div>
      </div>`;

    summaryCard.querySelector('#scen-compact-tbl tbody')?.addEventListener('click', e => {
      const row = e.target.closest('tr.scen-row');
      if (!row) return;
      const und = row.dataset.und;
      _activeScenUnd = (_activeScenUnd === und) ? null : und;
      _refreshScenRows();
      _refreshScenPanel();
      if (_activeScenUnd)
        document.getElementById('scen-instrument-sections')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  }

  // Keep panel data fresh on every state update (prices may have changed)
  _refreshScenPanel();

  document.getElementById('rr-history').innerHTML = renderRRHistory();
}
