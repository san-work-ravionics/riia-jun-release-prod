// ── FnO Experiment — Nifty / BankNifty, each with Dow Theory, Intraday and Gaps tabs ──
import { _sectionLoaders } from './nav.js';
import { rrsSetInstrument } from './risk-reward.js';

const PAGES = {
  nifty: { dow: 'rr-setup', intraday: 'experiment-intraday', gaps: 'experiment-gaps' },
  banknifty: { dow: 'rr-setup', intraday: 'banknifty-intraday', gaps: 'banknifty-gaps' },
};
const LABELS = { nifty: 'Nifty', banknifty: 'BankNifty' };

export function openExpTab(und, tab = 'dow') {
  const page = PAGES[und][tab];
  document.querySelectorAll('.nav-item').forEach(i => i.classList.toggle('active', i.dataset.exp === und));
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.getElementById(`page-${page}`).classList.add('active');
  if (tab === 'dow') {
    // one Dow Theory page serves both: show this instrument's tab row and data
    document.querySelectorAll('#page-rr-setup .exp-tabs')
      .forEach(row => { row.style.display = row.dataset.und === und ? 'flex' : 'none'; });
    document.getElementById('rrs-inst').textContent = LABELS[und];
    rrsSetInstrument(und.toUpperCase());
  }
  _sectionLoaders[page]?.();
}

export function initExpTabs() {
  document.querySelectorAll('.nav-item[data-exp]')
    .forEach(item => item.addEventListener('click', () => openExpTab(item.dataset.exp)));
}
