// ── Stress scenarios ──────────────────────────────────────────────────────────
import { t } from '../shared/i18n.js';
import { state } from './state.js';
import { fmtPnl, pnlClass } from './utils.js';
import { CCY_SYMBOL, pSym, portfolioTotal, getPortfolioCurrency } from '../shared/portfolio-currency.js';

// Server strings (currency, instrument ids/names) are escaped before they go into innerHTML.
function _esc(v) {
  return String(v ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

export function computeFilteredStress() {
  const sel = state.riskSelectedInstrument;
  const filtered = state.greeksData.filter(g =>
    (sel ? g.und === sel : true) &&
    (state.currentUnd === 'ALL' || g.und === state.currentUnd) &&
    (state.currentExpiry === 'ALL' || g.exp === state.currentExpiry)
  );
  const refInst = sel || 'NIFTY';
  const refSpot = ((state.marketData[refInst] || state.marketData.NIFTY || {}).close) || 0;
  // σ-based moves: 1σ and 2σ monthly from the reference instrument's ann_vol_pct
  const refPos = (state.positions || []).find(p => p.und === refInst)
    || (state.positions || []).find(p => p.und === 'NIFTY');
  const annVol = refPos?.ann_vol_pct ? parseFloat(refPos.ann_vol_pct) / 100 : 0.20;
  const s1 = annVol / Math.sqrt(12);
  const s2 = s1 * 2;
  const moves   = [-s2, -s1, 0.0, s1, s2];
  const sigmaLabels = ['−2σ', '−1σ', null, '+1σ', '+2σ'];
  return moves.map((move, i) => {
    let totalPnl = 0;
    filtered.forEach(g => {
      const spot = (state.marketData[g.und] || {}).close || 0;
      totalPnl += g.delta * spot * move;
    });
    return {
      move_pct:    move * 100,
      move_label:  sigmaLabels[i] || ((move > 0 ? '+' : '') + (move * 100).toFixed(1) + '%'),
      nifty_level: refSpot ? Math.round(refSpot * (1 + move)) : null,
      ref_label:   refInst,
      pnl:         Math.round(totalPnl),
    };
  });
}

export function renderStressScenarios() {
  const sel = state.riskSelectedInstrument;
  const scenarios = computeFilteredStress();
  const subEl = document.getElementById('stress-card-sub');
  if (subEl) {
    const refInst = sel || 'NIFTY';
    const refSpot = (state.marketData[refInst] || state.marketData.NIFTY || {}).close;
    const spotStr = refSpot ? ` ~${refSpot.toLocaleString('en-IN', { maximumFractionDigits: 0 })}` : '';
    subEl.textContent = `${t('greeks.stress_sub')}${refInst}${spotStr}${sel ? '' : ' · all instruments'}`;
  }
  const rowEl = document.getElementById('stress-row');
  if (rowEl) {
    const body = scenarios.map(s => {
      const isFlat = s.move_pct === 0 || Math.abs(s.move_pct) < 0.001;
      const instLbl = s.nifty_level ? `${_esc(s.ref_label)} ~${s.nifty_level.toLocaleString('en-IN')}` : '—';
      return `<tr class="rk-stress-row${isFlat ? ' flat' : ''}">
        <td class="rk-stress-move">${isFlat ? t('stress.flat') : _esc(s.move_label)}</td>
        <td class="num rk-stress-lvl">${instLbl}</td>
        <td class="num rk-stress-pnl ${pnlClass(s.pnl)}">${fmtPnl(s.pnl)}</td>
      </tr>`;
    }).join('');
    rowEl.innerHTML = `<table class="rk-tbl rk-stress-tbl"><thead><tr>
        <th>Market move</th><th class="num">Reference level</th><th class="num">P&amp;L</th>
      </tr></thead><tbody>${body}</tbody></table>`;
  }
  renderStdDevTable();
}

// ── Standard deviation range table — top of Risk page, acts as instrument selector ──
export function renderStdDevTable() {
  const el = document.getElementById('risk-stddev-card');
  if (!el) return;

  const positions = state.positions || [];
  const greeks    = state.greeksData || [];
  const mkt       = state.marketData || {};
  const sel       = state.riskSelectedInstrument;

  // Unique instruments from positions (price + vol)
  const seen = new Set();
  const instruments = [];
  for (const p of positions) {
    if (seen.has(p.und)) continue;
    seen.add(p.und);
    const d     = mkt[p.und];
    const price = d?.close ?? p.ltp ?? p.avg ?? null;
    const vol   = p.ann_vol_pct != null ? parseFloat(p.ann_vol_pct) / 100 : null;
    if (price == null || vol == null) continue;
    const cur = d?.currency ?? p.currency ?? 'INR';
    const sym = CCY_SYMBOL[cur] || CCY_SYMBOL.INR;
    instruments.push({ id: p.und, full: p.full || p.und, price, vol, sym });
  }

  // Portfolio summary row — allocation-weighted vol, portfolio total (portfolio currency) as price
  let portfolioInst = null;
  const portEur = portfolioTotal(state.portfolioMeta);
  if (portEur && greeks.length) {
    let wSum = 0, aSum = 0;
    for (const g of greeks) {
      if (g.ann_vol_pct != null && g.allocation_pct != null) {
        wSum += g.allocation_pct * g.ann_vol_pct;
        aSum += g.allocation_pct;
      }
    }
    if (aSum > 0) {
      portfolioInst = { id: 'Portfolio', full: 'Portfolio', price: portEur, vol: wSum / aSum / 100, sym: pSym() };
    }
  }

  if (!instruments.length && !portfolioInst) { el.innerHTML = ''; return; }

  const fmtPrice = (v, sym, isPort) => {
    const opts = isPort
      ? { maximumFractionDigits: 0 }
      : { minimumFractionDigits: 2, maximumFractionDigits: 2 };
    return sym + v.toLocaleString('en-US', opts);
  };
  const fmtMove = (move, sym, isPort) => {
    const opts = { maximumFractionDigits: 0 };
    const sign = move < 0 ? '−' : '+';
    return sign + sym + Math.abs(move).toLocaleString('en-US', opts);
  };

  // F41: padding comes from the scoped .rk-sd-tbl CSS; ±3σ cells carry .rk-sd-x (hidden <=900px)
  const tdNeg = (html, cls = '') =>
    `<td class="${cls}" style="font-size:11px;font-family:'IBM Plex Mono',monospace;color:var(--neg);">${html}</td>`;
  const tdPos = (html, cls = '', extra = '') =>
    `<td class="${cls}" style="font-size:11px;font-family:'IBM Plex Mono',monospace;color:var(--pos);${extra}">${html}</td>`;

  // Build prob map: und → {p1, p2, p3} from positions
  const probMap = {};
  for (const p of positions) {
    if (p.prob_exceed_1s != null) {
      probMap[p.und] = { p1: p.prob_exceed_1s, p2: p.prob_exceed_2s, p3: p.prob_exceed_3s };
    }
  }
  const fmtProb = (v) => v != null ? v.toFixed(1) + '%' : '—';

  const renderRow = (inst, isPortfolio) => {
    const isSelected = sel === inst.id || (!sel && isPortfolio);
    const mVol = inst.vol / Math.sqrt(12);
    const m1 = inst.price * mVol, m2 = inst.price * mVol * 2, m3 = inst.price * mVol * 3;
    const selStyle = isSelected
      ? 'background:color-mix(in srgb,var(--p02) 12%,transparent);outline:1px solid color-mix(in srgb,var(--p02) 30%,transparent);'
      : '';
    const probs = isPortfolio ? null : probMap[inst.id];
    const probCells = `
      <td style="font-size:11px;font-family:'IBM Plex Mono',monospace;color:var(--t2);border-left:1px solid var(--border)">${fmtProb(probs?.p1)}</td>
      <td style="font-size:11px;font-family:'IBM Plex Mono',monospace;color:var(--t2)">${fmtProb(probs?.p2)}</td>
      <td style="font-size:11px;font-family:'IBM Plex Mono',monospace;color:var(--t2)">${fmtProb(probs?.p3)}</td>`;
    return `<tr style="cursor:pointer;${selStyle}" data-inst="${_esc(inst.id)}" class="stddev-row">
      <td style="font-size:12px;font-weight:${isPortfolio ? '700' : '600'};${isPortfolio ? 'color:var(--p02)' : ''}">${_esc(inst.full)}</td>
      <td style="font-size:11px;color:var(--t3);font-family:'IBM Plex Mono',monospace">${(inst.vol * 100).toFixed(1)}%</td>
      ${tdNeg(fmtMove(-m3, inst.sym, isPortfolio), 'rk-sd-x')}
      ${tdNeg(fmtMove(-m2, inst.sym, isPortfolio))}
      ${tdNeg(fmtMove(-m1, inst.sym, isPortfolio))}
      <td style="font-size:12px;font-family:'IBM Plex Mono',monospace;border-left:1px solid var(--border);border-right:1px solid var(--border);">${fmtPrice(inst.price, inst.sym, isPortfolio)}</td>
      ${tdPos(fmtMove(+m1, inst.sym, isPortfolio))}
      ${tdPos(fmtMove(+m2, inst.sym, isPortfolio))}
      ${tdPos(fmtMove(+m3, inst.sym, isPortfolio), 'rk-sd-x')}
      ${probCells}
    </tr>`;
  };

  const allRows = [
    portfolioInst ? renderRow(portfolioInst, true) : '',
    ...instruments.map(inst => renderRow(inst, false)),
  ].join('');

  el.innerHTML = `
    <div class="card-hdr">
      <span class="card-title">Monthly Move Ranges</span>
      <span class="card-sub">Click a row to filter Risk &amp; Greeks · Portfolio row uses allocation-weighted vol in ${_esc(getPortfolioCurrency())}</span>
    </div>
    <div class="card-body" style="padding:0">
      <div class="tbl-wrap">
        <table class="rk-sd-tbl">
          <thead><tr>
            <th>Instrument</th><th>Ann Vol</th>
            <th class="rk-sd-x" style="color:var(--neg)">−3σ</th>
            <th style="color:var(--neg)">−2σ</th>
            <th style="color:var(--neg)">−1σ</th>
            <th style="border-left:1px solid var(--border);border-right:1px solid var(--border)">Current</th>
            <th style="color:var(--pos)">+1σ</th>
            <th style="color:var(--pos)">+2σ</th>
            <th class="rk-sd-x" style="color:var(--pos)">+3σ</th>
            <th style="border-left:1px solid var(--border);color:var(--t3)">P(1σ)</th>
            <th style="color:var(--t3)">P(2σ)</th>
            <th style="color:var(--t3)">P(3σ)</th>
          </tr></thead>
          <tbody>${allRows}</tbody>
          <tfoot><tr>
            <td colspan="12" style="font-size:10px;color:var(--t4);font-family:'IBM Plex Mono',monospace">Monthly σ = Ann Vol ÷ √12 · absolute move from current price · P(nσ) = empirical % of months where |move| exceeded nσ</td>
          </tr></tfoot>
        </table>
      </div>
    </div>`;

  el.querySelectorAll('.stddev-row').forEach(row => {
    row.addEventListener('click', () => {
      const id = row.dataset.inst;
      state.riskSelectedInstrument = id === 'Portfolio' ? null : id;
      document.dispatchEvent(new CustomEvent('risk-filter-change'));
    });
  });
}
