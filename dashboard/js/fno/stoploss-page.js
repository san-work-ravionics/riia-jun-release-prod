// ── FnO — ASML Stop-Loss page (Feature 60) ──────────────────────────────────
// Six numbered sections, each showing one step's real output.
// Reads GET /api/experience/fno/stoploss; Update posts the workflow route.
import { api } from './api.js';

const INSTRUMENT = 'ASML';
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = (v, d = 1) => (v === null || v === undefined) ? '—' : Number(v).toFixed(d);
const pct = v => (v === null || v === undefined) ? '—' : `${Number(v).toFixed(2)}%`;
const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
const note = text => `<div class="kpi-sub" style="margin-bottom:8px">${text}</div>`;

function table(heads, rows, empty) {
  if (!rows.length) return note(esc(empty));
  const th = heads.map(h => `<th style="padding:6px 8px;text-align:left;white-space:nowrap">${esc(h)}</th>`).join('');
  const tr = rows.map(r => `<tr>${r.map(c => `<td style="padding:5px 8px;border-top:1px solid var(--border)">${c}</td>`).join('')}</tr>`).join('');
  return `<div class="tbl-wrap"><table><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table></div>`;
}

function renderPrices(s) {
  if (!s) return set('sl-prices', note('No data yet. Build the model first (step 5).'));
  const r = s.prices.refresh || {};
  let msg = 'Price refresh is off.';
  if (r.ok === false) msg = `Price refresh failed, stored prices used: ${esc(r.error)}`;
  else if (!r.skipped) {
    const fixed = (r.corrected || []).map(c => c.date);
    msg = `Last refresh: ${(r.added || []).length} bar(s) added ${esc((r.added || []).join(', '))}; `
      + `${fixed.length} corrected ${esc(fixed.slice(-10).join(', '))}${fixed.length > 10 ? ' (latest 10 shown)' : ''}.`;
  }
  set('sl-prices', note(`As of <b>${esc(s.as_of)}</b>, close <b>${num(s.close)}</b>. ${msg}`)
    + table(['Date', 'Open', 'High', 'Low', 'Close', 'Volume', 'vs 20-day average'],
      [...s.prices.bars].reverse().map(b => [esc(b.date), num(b.open), num(b.high), num(b.low), num(b.close),
        num(b.volume, 0), `${num(b.volume_ratio, 2)}x`]), 'No bars.'));
}

function renderSignal(s, status) {
  const m = s && s.signal_model;
  if (!m) return set('sl-signal', note(esc(status.message || 'No signal model yet.')));
  set('sl-signal', note(`Model <b>${esc(m.model)}</b>. Trained to ${esc(m.train_end)}, seed picked on data to `
    + `${esc(m.validation_end)}, tested from ${esc(m.test_start)} to ${esc(m.data_to)}.`)
    + note(`Its own test result: return ${pct(m.test_return_pct)}, Sharpe ${num(m.test_sharpe, 2)}, `
      + `drawdown ${pct(m.test_mdd_pct)}, ${esc(m.test_trades)} position changes. Now: <b>${esc(m.position_now)}</b>. `
      + `${esc(m.signals_total)} signals since 2019.`)
    + table(['Signal date', 'Signal', 'Close', 'Target'],
      m.recent_signals.map(x => [esc(x.date), `<b>${esc(x.signal)}</b>`, num(x.close), num(x.target)]), 'No signals.'));
}

function renderStop(s, c) {
  const st = s && s.stop;
  if (!st) return set('sl-stop', note('No stop-loss model yet.'));
  let html = note(`Stops for the next session, from data up to ${esc(s.as_of)}. In use: <b>${esc(st.active_label)}</b>.`);
  for (const [side, title, level] of [['long', 'If long (stop below)', 'support'], ['short', 'If short (stop above)', 'resistance']]) {
    const x = st[side];
    html += `<div style="margin:12px 0 4px"><b>${title}: ${num(x.used_stop)}</b></div>`
      + note(`Model picks ${num(x.model_stop)} (score ${num(x.model_score, 2)} = chance it is not touched in 5 days).`);
    if (x.reference) {
      html += note(`For comparison only: ${esc(x.reference.date)} ${esc(x.reference.field)} was ${num(x.reference.price)}; `
        + `model level minus that = ${num(x.reference.model_minus_reference)}.`);
    }
    html += table([`Candidate ${level}`, 'Candle date', 'From', 'Volume vs average', 'Candle', 'Model score', ''],
      x.candidates.map(k => [num(k.price), esc(k.date), esc(k.from), `${num(k.volume_ratio, 2)}x`, esc(k.candle),
        num(k.score, 2), k.chosen ? '<b>model pick</b>' : '']), 'No candidates.');
  }
  if (c && c.importance) {
    html += '<div style="margin:12px 0 4px"><b>What the model relies on</b></div>'
      + note('Higher = the model gets worse more when this input is scrambled.')
      + table(['Input', 'Importance'], c.importance.map(i => [esc(i.name.replace(/_/g, ' ')), num(i.value, 4)]), '—');
  }
  set('sl-stop', html);
}

function renderTrades(s) {
  const t = s && s.trades;
  if (!t) return set('sl-trades', note('No trades: the signal model or the stop-loss model is missing.'));
  let html = note(t.since ? `Paper trades from the signal of ${esc(t.since)}. No real orders.` : 'No signal yet.');
  const o = t.open;
  html += o
    ? note(`<b>Open ${esc(o.side)}</b> since ${esc(o.entry_date)} at ${num(o.entry)}. Stop for next session `
      + `<b>${num(o.next_stop)}</b>, target ${num(o.target)}, open result ${pct(o.unrealised_pct)}.`)
    : note('No open trade.');
  if (t.pending) {
    html += note(`<b>Waiting:</b> ${esc(t.pending.side)} enters at the next open (signal ${esc(t.pending.signal_date)}), `
      + `stop ${num(t.pending.stop)}, target ${num(t.pending.target)}.`);
  }
  html += '<div style="margin:12px 0 4px"><b>Daily stop history</b></div>'
    + table(['Date', 'Side', 'Stop', 'Target', 'Close'],
      t.daily_stops.map(d => [esc(d.date), esc(d.side), num(d.stop), num(d.target), num(d.close)]), 'None yet.')
    + '<div style="margin:12px 0 4px"><b>Closed trades</b></div>'
    + table(['Side', 'Entry date', 'Entry', 'Exit date', 'Exit', 'Why', 'Result'],
      t.closed.map(x => [esc(x.side), esc(x.entry_date), num(x.entry), esc(x.exit_date), num(x.exit), esc(x.reason),
        pct(x.pnl_pct)]), 'None yet.');
  set('sl-trades', html);
}

function renderBuild(status, c) {
  set('sl-build', note(`Status: <b>${esc(status.state)}</b>${status.stage ? ` (${esc(status.stage)})` : ''}`
    + `${status.finished_at ? `, finished ${esc(status.finished_at.slice(0, 16).replace('T', ' '))} UTC` : ''}.`
    + `${status.message ? ` ${esc(status.message)}` : ''}`)
    + note(`Stop-loss model built: ${c ? esc(c.built_at.slice(0, 16).replace('T', ' ')) + ' UTC' : 'not yet'}.`)
    + note('To rebuild: open the <a href="/dashboard/ds.html">Data Science app</a>, Build page. '
      + '1) Build ASML with Parameters = ASTA Signals (signal model). 2) Build the stop-loss model in the panel below it.'));
}

function renderCheck(c) {
  if (!c) return set('sl-check', note('Not checked yet. Build the stop-loss model first.'));
  set('sl-check', `<div style="margin-bottom:8px"><b>${esc(c.verdict.text)}</b></div>`
    + note(`Same ASTA signals, ${esc(c.test_from)} to ${esc(c.test_to)} (not used in training). Cost ${esc(c.cost_bps)} bps per side. `
      + `Sharpe uses a ${esc(c.risk_free_pct)}% risk-free rate. Buy and hold: ${num(c.buy_and_hold_pct)}%.`)
    + table(['Stop', 'Return', 'Sharpe', 'Max drawdown', 'Trades', 'Win rate', 'Average loss', 'Stopped out',
      'Long: trades / sum', 'Short: trades / sum'],
    Object.values(c.arms).map(a => [esc(a.label), pct(a.return_pct), num(a.sharpe, 2), pct(a.max_drawdown_pct), a.trades,
      `${num(a.win_rate_pct)}%`, pct(a.avg_loss_pct), a.stopped, `${a.long_trades} / ${pct(a.long_sum_pnl_pct)}`,
      `${a.short_trades} / ${pct(a.short_sum_pnl_pct)}`]), '—'));
}

function render(v) {
  renderPrices(v.snapshot);
  renderSignal(v.snapshot, v.status);
  renderStop(v.snapshot, v.check);
  renderTrades(v.snapshot);
  renderBuild(v.status, v.check);
  renderCheck(v.check);
}

export async function loadStoplossPage() {
  set('sl-msg', '');
  try {
    render(await api(`/api/experience/fno/stoploss?instrument=${INSTRUMENT}`));
  } catch (e) {
    set('sl-msg', esc(e.message));
  }
}

export async function updateStoploss() {
  const btn = document.getElementById('sl-update');
  if (btn) btn.disabled = true;
  set('sl-msg', 'Updating prices, stops and trades…');
  try {
    render(await api(`/api/v1/workflow/stoploss/${INSTRUMENT}/update`, 'POST'));
    set('sl-msg', '');
  } catch (e) {
    set('sl-msg', esc(e.message));
  } finally {
    if (btn) btn.disabled = false;
  }
}
