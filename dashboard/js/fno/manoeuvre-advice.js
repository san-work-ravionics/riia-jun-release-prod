import { api } from './api.js';
import { fmtPnl } from './utils.js';
import { manGetAdviceParams, manPositions } from './manoeuvre.js';
import { state } from './state.js';
import { portfolioTotal } from '../shared/portfolio-currency.js';

let _adviceSeq = 0;

function _fmt(val, decimals = 0) {
  if (val == null || isNaN(val)) return '—';
  return typeof fmtPnl === 'function' ? fmtPnl(val) : val.toFixed(decimals);
}

function _pct(val) {
  if (val == null || isNaN(val)) return '—';
  return Math.round(val * 100) + '%';
}

function _n(val) {
  if (val == null || isNaN(val)) return '—';
  return val.toFixed(1);
}

function _statusHtml(label, status, count, needed) {
  if (status === 'no_history') return `No ${label} history recorded yet.`;
  if (status === 'not_enough_history') {
    const remaining = needed - count;
    return `Needs ${remaining} more ${label} event${remaining !== 1 ? 's' : ''} to show analysis. (${count} recorded so far.)`;
  }
  return null;  // null = render full text
}

function _rollingText(r) {
  const o = r.overall;
  const gate = _statusHtml('rolling', o.status, o.count, o.needed);
  if (gate !== null) return gate;
  const tested = o.tested ?? 0;
  const s = (n) => n !== 1 ? 's' : '';
  let text = `You rolled ${o.count} time${s(o.count)} (${o.up ?? '—'} up / ${o.down ?? '—'} down).`;
  if (tested > 0 && o.tested_effect?.mean != null) {
    text += ` The tested direction covered ${tested} roll${s(tested)}; on those, P&L shifted by an average of ${_fmt(o.tested_effect.mean)}.`;
  }
  if (o.roll_effect?.mean != null) {
    text += ` The net roll effect averaged ${_fmt(o.roll_effect.mean)} per roll.`;
  }
  return text;
}

function _exitText(e) {
  const o = e.overall;
  const gate = _statusHtml('exit timing', o.status, o.count, o.needed);
  if (gate !== null) return gate;
  const s = o.count !== 1 ? 's' : '';
  let text = `You exited ${o.count} position${s}`;
  if (o.dte?.mean != null) {
    text += `, on average ${_n(o.dte.mean)} days before expiry (median ${_n(o.dte.median ?? o.dte.mean)} days).`;
  } else {
    text += '.';
  }
  const earlyPct = o.early_profit_taking?.share != null ? Math.round(o.early_profit_taking.share * 100) : null;
  const holdPct = o.hold_to_expiry_share != null ? Math.round(o.hold_to_expiry_share * 100) : null;
  if (earlyPct != null) text += ` ${earlyPct}% of exits were early profit takes`;
  if (holdPct != null) text += `; ${holdPct}% held to expiry.`;
  else if (earlyPct != null) text += '.';
  return text;
}

function _lossText(l) {
  const o = l.overall;
  const gate = _statusHtml('loss response', o.status, o.count, o.needed);
  if (gate !== null) return gate;
  const s = o.count !== 1 ? 's' : '';
  let text = `You faced ${o.count} loss episode${s}.`;
  if (o.by_action && o.by_action.length > 0) {
    const actions = o.by_action
      .map(a => {
        const pct = a.share != null ? ` (${Math.round(a.share * 100)}%)` : '';
        return `${a.action}: ${a.count} time${a.count !== 1 ? 's' : ''}${pct}`;
      })
      .join('; ');
    text += ` Actions taken: ${actions}.`;
  }
  return text;
}

function _outcomeText(g) {
  const o = g.overall;
  const gate = _statusHtml('group outcome', o.status, o.count, o.needed);
  if (gate !== null) return gate;
  const s = o.count !== 1 ? 's' : '';
  let text = `Across ${o.count} closed group-month${s}`;
  if (o.win_rate != null) text += `, the win rate was ${_pct(o.win_rate)}.`;
  else text += '.';
  if (o.pnl_at_close?.mean != null) {
    text += ` Average P&L at close was ${_fmt(o.pnl_at_close.mean)}`;
    if (o.pnl_at_close.median != null) text += ` (median ${_fmt(o.pnl_at_close.median)})`;
    text += '.';
  }
  if (o.max_drawdown?.mean != null) {
    text += ` Average max drawdown was ${_fmt(o.max_drawdown.mean)}.`;
  }
  return text;
}

function _hedgeCoverageText(params) {
  if (!params?.und) return 'Select a tile to see hedge coverage.';
  const { und, month } = params;

  const positions = manPositions().filter(p => p.und === und && p.exp === month);
  if (!positions.length) return `No ${und} ${month} positions — hedge coverage N/A.`;

  const spot = (state.marketData[und] || {}).close;
  if (!spot) return 'No spot price available for coverage calculation.';

  const refPos = (state.positions || []).find(p => p.und === und);
  const annVol = refPos?.ann_vol_pct ? parseFloat(refPos.ann_vol_pct) / 100 : 0.20;
  const sigma1 = annVol / Math.sqrt(12);

  // Approximate net delta from FnO positions: FUT=1, CE≈0.5, PE≈-0.5 (ATM)
  const _posDelta = p => {
    const sign = p.side === 'Long' ? 1 : -1;
    if (p.type === 'FUT') return p.qty * sign;
    if (p.type === 'CE')  return p.qty * sign * 0.5;
    return p.qty * sign * -0.5;  // PE
  };

  let pnlUp = 0, pnlDown = 0;
  positions.forEach(p => {
    const d = _posDelta(p);
    pnlUp   += d * spot *  sigma1;
    pnlDown += d * spot * -sigma1;
  });

  const sigma1Pct  = (sigma1 * 100).toFixed(1);
  const spotDown   = Math.round(spot * (1 - sigma1)).toLocaleString('en-IN');
  const spotUp     = Math.round(spot * (1 + sigma1)).toLocaleString('en-IN');
  const fmtV = v  => (v >= 0 ? '+' : '') + Math.round(v).toLocaleString('en-IN');

  let assessment = '';
  const portValue = portfolioTotal(state.portfolioMeta);
  if (portValue) {
    const equity1s = portValue * sigma1;
    const ratio    = Math.abs(pnlDown) / equity1s;
    if (ratio > 1.25) {
      assessment = `⚠ Over-hedged — position responds at ${(ratio * 100).toFixed(0)}% of equity 1σ loss. `
        + `Premium paid is likely exceeding protection value; consider reducing size.`;
    } else if (ratio < 0.65) {
      assessment = `~ Under-hedged — position responds at ${(ratio * 100).toFixed(0)}% of equity 1σ loss. `
        + `The portfolio is exposed beyond the hedge.`;
    } else {
      assessment = `✓ Well-sized — hedge responds at ${(ratio * 100).toFixed(0)}% of equity 1σ loss. Coverage matches the target move.`;
    }
  }

  return `1σ monthly for ${und}: ±${sigma1Pct}% (${spotDown} ↔ ${spotUp}). `
    + `Hedge P&L at −1σ: ${fmtV(pnlDown)} | +1σ: ${fmtV(pnlUp)}. `
    + (assessment || 'Set portfolio to compare ratio.');
}

function _renderPanel(data) {
  const params = manGetAdviceParams();
  const displayMonth = params ? `${params.month}-${params.ym.slice(2, 4)}` : null;
  const title = params
    ? `Behaviour: ${params.und} ${displayMonth} · ${params.group_id}`
    : 'Behaviour Analysis';

  const patterns = [
    { id: 'man-adv-hedge', label: 'Hedge coverage', text: _hedgeCoverageText(params) },
    { id: 'man-adv-rolling', label: 'Rolling', text: _rollingText(data.rolling) },
    { id: 'man-adv-exit', label: 'Exit timing', text: _exitText(data.exit_timing) },
    { id: 'man-adv-loss', label: 'Loss response', text: _lossText(data.loss_response) },
    { id: 'man-adv-outcome', label: 'Group outcome', text: _outcomeText(data.group_outcome) },
  ];

  const rows = patterns.map(p => `
    <div class="man-adv-row" id="${p.id}">
      <div class="man-adv-label">${p.label}</div>
      <div class="man-adv-text">${p.text}</div>
    </div>
  `).join('');

  return `
    <div class="man-spark-panel" style="height:100%;overflow-y:auto;">
      <div class="man-spark-title" id="man-adv-title">${title}</div>
      ${rows}
      <div style="font-family:var(--fm);font-size:10px;color:var(--t3);margin-top:8px;">Based on fills to date.</div>
    </div>
  `;
}

export async function loadManoeuvreAdvice() {
  const panel = document.getElementById('man-advice-panel');
  if (!panel) return;

  const params = manGetAdviceParams();
  if (!params || !params.und) {
    panel.innerHTML = `
      <div class="man-spark-panel">
        <div class="man-spark-title">Behaviour Analysis</div>
        <div style="font-family:var(--fm);font-size:11px;color:var(--t3);padding:8px 0;">Select a tile to see analysis.</div>
      </div>`;
    return;
  }

  const reqId = ++_adviceSeq;
  panel.innerHTML = `
    <div class="man-spark-panel">
      <div class="man-spark-title">Behaviour Analysis</div>
      <div style="font-family:var(--fm);font-size:11px;color:var(--t3);padding:8px 0;">Loading…</div>
    </div>`;

  try {
    const qs = `?und=${encodeURIComponent(params.und)}&month=${encodeURIComponent(params.month)}&ym=${encodeURIComponent(params.ym)}&group=${encodeURIComponent(params.group_id)}`;
    const data = await api('/api/v1/experience/fno/manoeuvre/behaviour' + qs);
    if (reqId !== _adviceSeq) return;
    panel.innerHTML = _renderPanel(data);
  } catch (e) {
    if (reqId !== _adviceSeq) return;
    panel.innerHTML = `
      <div class="man-spark-panel">
        <div class="man-spark-title">Behaviour Analysis</div>
        <div style="font-family:var(--fm);font-size:11px;color:var(--t3);padding:8px 0;">Analysis unavailable. — ${String(e.message || e)}</div>
      </div>`;
  }
}
