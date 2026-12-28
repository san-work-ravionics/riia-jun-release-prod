// ── Technical Analysis ─────────────────────────────────────
import { t } from '../shared/i18n.js';
import { api } from './api.js';
import { setEl } from './utils.js';
import { renderTaPanels, markTaPanel, renderTaCharts } from '../shared/ta-render.js';

function _getInstrument() {
  return (localStorage.getItem('ritaInstrument') || 'NIFTY').toUpperCase();
}

// Elder's three screens: Tide (monthly), Wave (weekly), Ripple (daily).
const _SCREENS = [
  { timeframe: 'monthly', title: 'ta.screen_tide' },
  { timeframe: 'weekly',  title: 'ta.screen_wave' },
  { timeframe: 'daily',   title: 'ta.screen_ripple' },
];
let _timeframe = 'monthly'; // whose plots are shown
let _chartRequest = 0;      // drops late responses after a quick second click

function _selectTimeframe(timeframe) {
  _timeframe = timeframe;
  const el = document.getElementById('ta-commentary');
  if (el) markTaPanel(el, _timeframe);
  _loadCharts(_getInstrument());
}

async function _loadCommentary(inst) {
  const el = document.getElementById('ta-commentary');
  if (!el) return;
  const results = await Promise.all(_SCREENS.map(s =>
    api(`/api/v1/experience/rita/technical-commentary?instrument=${encodeURIComponent(inst)}&timeframe=${s.timeframe}`)
      .catch(() => null)
  ));
  setEl('ta-commentary-title', `${t('ta.commentary_header')}${inst}`);
  renderTaPanels(el, _SCREENS, results, _timeframe, _selectTimeframe);
}

export async function loadTechnicalAnalysis() {
  const inst = _getInstrument();
  await Promise.all([_loadCommentary(inst), _loadCharts(inst)]);
}

// x-axis: month names at the first bar of a month (daily: every month,
// weekly: every quarter), with the year in place of January. Monthly shows years.
function _xTick(timeframe) {
  return dates => i => {
    const month = dates[i]?.slice(0, 7);
    if (i === 0 || !month || month === dates[i - 1].slice(0, 7)) return undefined;
    const [year, mm] = month.split('-');
    if (timeframe !== 'daily' && mm === '01') return year;
    if (timeframe === 'monthly' || (timeframe === 'weekly' && (mm - 1) % 3)) return undefined;
    return new Date(`${month}-01T00:00:00`).toLocaleString('en-GB', { month: 'short' });
  };
}

async function _loadCharts(inst) {
  const request = ++_chartRequest;
  const timeframe = _timeframe;

  let rows = [];
  try {
    rows = await api(`/api/v1/market-signals?instrument=${encodeURIComponent(inst)}&timeframe=${timeframe}&periods=90`);
  } catch (e) {
    rows = [];
  }

  if (request !== _chartRequest) return;
  renderTaCharts(rows, { prefix: 'chart-ta', xTick: _xTick(timeframe), atrBands: timeframe === 'daily', atrDecimals: 1 });
}
