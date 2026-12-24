// ── FnO Trade Analysis — results of a sheet with one row per whole trade (F58) ──
// Such a sheet has no trade dates.  Its own view beside the analytics tabs: totals, group tables and the
// open positions.  Every figure comes from the server.
//   GET /api/experience/fno/trade-analysis/uploads/{id}/results
// PERSONAL DATA: names, symbols and strategies are the user's own text -> always _esc.

import { api } from './api.js';
import { setEl } from '../shared/utils.js';

const _LIST = '/api/experience/fno/trade-analysis/uploads';
const _STATUS = { closed: 'Closed', open: 'Open', exit_missing: 'Exit missing' };
let _seq = 0;   // a newer choice of sheet discards the answer still in flight

const _esc = v => String(v == null ? '' : v)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const _num = (v, d = 0) => v == null ? 'Not available'
  : Number(v).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
const _money = v => _num(v, 2);
const _pct = v => v == null ? 'Not available' : `${_num(v * 100, 1)}%`;
const _text = v => v == null || v === '' ? 'Not available' : _esc(v);

// column label -> how to print it, from one stats object
const _STATS = [
  ['Trades', s => _num(s.trades)], ['P/L (INR)', s => _money(s.pnl)], ['Winning trades', s => _num(s.winners)],
  ['Win rate', s => _pct(s.win_rate)], ['Average win', s => _money(s.average_win)],
  ['Average loss', s => _money(s.average_loss)], ['Loss / win size', s => _num(s.loss_win_ratio, 2)],
  ['Best trade', s => _money(s.best)], ['Worst trade', s => _money(s.worst)],
];

const _th = h => `<th style="padding:6px 8px;text-align:left;font-weight:700;white-space:nowrap">${_esc(h)}</th>`;
const _tr = cells => `<tr>${cells.map(c => `<td style="padding:4px 8px;white-space:nowrap">${c}</td>`).join('')}</tr>`;
const _card = (title, heads, rows) => `<div class="kpi" style="margin-bottom:16px"><div class="kpi-label">${_esc(title)}</div>`
  + `<div class="tbl-wrap" style="max-height:320px"><table style="width:100%;border-collapse:collapse;font-size:12px">`
  + `<thead><tr>${heads.map(_th).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div></div>`;

const _groupCard = (title, head, groups) => !(groups || []).length ? '' : _card(title,
  [head, ..._STATS.map(s => s[0])], groups.map(g => _tr([_text(g.key), ..._STATS.map(s => s[1](g))])));

export function renderRoundTrip(d) {
  const t = d.totals;
  const tiles = [..._STATS.map(([label, f]) => [label, f(t)]),
    ['Open positions', _num(t.open_count)], ['Open P/L (INR)', _money(t.open_pnl)]];
  const notes = (d.excluded_equity_rows ? `<div>Not included: ${_esc(d.excluded_equity_rows)} equity rows.</div>` : '')
    + (d.pnl_mismatch_rows ? `<div>P/L differs from side and prices in ${_esc(d.pnl_mismatch_rows)} rows. The sheet's P/L is used.</div>` : '');
  const open = d.open_positions || [];
  return (notes ? `<div class="kpi-sub" style="color:#b45309;margin-bottom:12px">${notes}</div>` : '')
    + `<div class="kpi" style="margin-bottom:16px"><div class="kpi-label">Totals</div>`
    + `<div style="display:flex;gap:24px;flex-wrap:wrap;margin-top:8px">`
    + tiles.map(([label, value]) => `<div><div class="kpi-sub">${_esc(label)}</div><div style="font-size:18px;font-weight:700">${value}</div></div>`).join('')
    + '</div></div>'
    + _groupCard('By year', 'Year', d.by_year)
    + _groupCard('By expiry month', 'Expiry month', d.by_expiry_month)
    + _groupCard('By underlying', 'Underlying', d.by_underlying)
    + _groupCard('By strategy', 'Strategy', d.by_strategy)
    + _groupCard('By expiry type', 'Expiry type', d.by_expiry_type)
    + (!open.length ? '' : _card('Open positions',
      ['Contract', 'Expiry', 'Buy/sell', 'Quantity (units)', 'Entry price', 'Exit price', 'P/L (INR)', 'Strategy', 'Status'],
      open.map(r => _tr([_esc(r.symbol), _text(r.expiry_date || r.expiry_ym), _esc(r.side), _num(r.quantity),
        _money(r.entry_price), _money(r.exit_price), _money(r.pnl), _text(r.strategy), _esc(_STATUS[r.status] || r.status)])))
      + (open.length < t.open_count ? `<div class="kpi-sub">Showing ${_esc(open.length)} of ${_esc(t.open_count)} rows.</div>` : ''));
}

export async function loadRoundTrip(id) {
  const seq = ++_seq;
  setEl('ta-rt-view', '');
  try {
    const data = await api(`${_LIST}/${encodeURIComponent(id)}/results`);
    if (seq === _seq) setEl('ta-rt-view', renderRoundTrip(data));
  } catch (e) {
    if (seq === _seq) setEl('ta-rt-view', `<div style="color:#dc2626;font-size:13px">${_esc(e.message)}</div>`);
  }
}
