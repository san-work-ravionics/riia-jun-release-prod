// ── FnO Dashboard — Entry Point ───────────────────────────────────────────────

// ingest ?token= from OAuth callback; migrate legacy localStorage key on first load
(function() {
  const p = new URLSearchParams(window.location.search);
  const t = p.get('token');
  if (t) {
    sessionStorage.setItem('auth_token', t);
    history.replaceState({}, '', window.location.pathname);
  } else {
    const legacy = localStorage.getItem('rita_token');
    if (legacy && !sessionStorage.getItem('auth_token')) {
      sessionStorage.setItem('auth_token', legacy);
      localStorage.removeItem('rita_token');
    }
  }
})();

import { initApp, checkStatus, fetchPositions } from './app-init.js';
import { randomUUID } from '../shared/utils.js';
import { ensureDevToken } from '../shared/dev-auth.js';

const SESSION_TRACE_ID = randomUUID();

async function apiFetch(url, opts = {}) {
    try {
        const res = await fetch(url, {
            ...opts,
            headers: { ...opts.headers, 'X-Request-ID': SESSION_TRACE_ID }
        });
        if (!res.ok) console.error('[RITA] fetch error', url, res.status, SESSION_TRACE_ID);
        return res.ok ? res.json() : null;
    } catch (e) {
        console.error('[RITA] fetch failed', url, e, SESSION_TRACE_ID);
        return null;
    }
}
import { state } from './state.js';
import { initNav, setUnderlying, setExpiry, _sectionLoaders } from './nav.js';
import { loadFnoMyPortfolio, fnoSelectInstrument } from './my-portfolio.js';
import { filterPos } from './positions.js';
import {
  manSelectTile,
  manSwitchTab,
  manDragStart,
  manDragEnd,
  manDropToGroup,
  manDropToPool,
  manRemove,
  manSaveName,
  manToggleView,
  manSaveCsv,
  manRefreshLive,
  manSavePnlSnapshot,
} from './manoeuvre.js';
import { loadManoeuvreAdvice } from './manoeuvre-advice.js';
import { loadHedgeSignal } from './hedge-signal.js';
import { loadKiteStatus, kiteLogin, kiteHandleLoginReturn } from './kite-session.js';

// ── Window bindings for inline onclick= attributes ────────────────────────────
// Navigation / filter
window.toggleAnalyticsMode = function(mode) {
  state.analyticsMode = mode;
  const errEl = document.getElementById('analytics-mode-error');
  if (errEl) { errEl.textContent = ''; errEl.style.display = 'none'; }
  initApp(state.analyticsMode);
};
window.setUnderlying    = setUnderlying;
window.setExpiry        = setExpiry;
window.filterPos        = filterPos;
window.togglePaperMode  = function(isPaper) {
  state.paperMode = isPaper;
  const lbl = document.getElementById('paper-mode-label');
  if (lbl) lbl.textContent = isPaper ? 'Paper' : 'Live';
  fetchPositions();
};
// Manoeuvre
window.manSelectTile    = manSelectTile;
window.manSwitchTab     = manSwitchTab;
window.manDragStart     = manDragStart;
window.manDragEnd       = manDragEnd;
window.manDropToGroup   = manDropToGroup;
window.manDropToPool    = manDropToPool;
window.manRemove        = manRemove;
window.manSaveName      = manSaveName;
window.manToggleView    = manToggleView;
window.manSaveCsv         = manSaveCsv;
window.manRefreshLive     = manRefreshLive;
window.manSavePnlSnapshot = manSavePnlSnapshot;
window.loadManoeuvreAdvice = loadManoeuvreAdvice;  // F47 P3 — Behaviour advice panel
window.loadHedgeSignal = loadHedgeSignal;           // F45 P-C — Hedge Signal card

import { init as loadEquityScenarios } from '../scenarios/equity-scenarios.js';
import { initI18n, setLanguage, applyTranslations } from '../shared/i18n.js';
import { loadPortfolioHedge, phSetCoverage, phSetDuration, phToggleHedge, phPickStrategy, phSetScenarioTab } from './portfolio-hedge.js';
import { haSkipToVerdict } from './hedge-reasoning.js';
import { loadStudy } from './study.js';
import { loadFnoTechnical, ftaSelectInstrument, ftaRefresh } from './technical-analysis.js';
import { loadStoplossPage, updateStoploss } from './stoploss-page.js';
import { loadRrSetup, loadRrProgress, rrsSetPeriod, rrsSetProgPeriod, rrsSelectTrade,
  rrsSave, rrsDeleteTrade } from './risk-reward.js';
import { openExpTab, initExpTabs } from './experiment-tabs.js';
import { closeChartModal } from '../rita/chart-modal.js';
import { loadExperiment, fetchExpData, setExpSource } from './experiment.js';
import { loadGapExperiment, setGapSource } from './experiment-gaps.js';
import { loadBnExperiment, setBnExpSource } from './banknifty-experiment.js';
import { loadBnGapExperiment, setBnGapSource } from './banknifty-experiment-gaps.js';
import { loadExperimentSummary, openExperiment, setExsSummarySource } from './experiment-summary.js';
import { loadTradeAnalysis, taSetUnderlying, taSetExpiryMonth, taSetIncludeClosed, taRefresh, taSwitchTab } from './trade-analysis.js';
import { taAnRefresh, taAnFromChanged, taAnToggleEstimate, taAnToggleInfo, taAnSpotToggle,
  taAnChainPick, taAnSgExpandAll, taAnSgCollapseAll, taAnSgToggle, taAnDetailBToggle } from './trade-analytics.js';
import { taImpFilesChosen, taImpUpload, taImpSetFilter, taImpPage, taImpRefresh, taImpDelete, taSampleLoad, taSampleRemove } from './trade-import.js';
import { taSrcChange, taUpFileChosen, taUpSheetChanged, taUpMapChanged, taUpPreview, taUpCommit, taUpCancel, taUpDelete } from './trade-upload.js';
import { loadHedgeWorkflow, hwGoToStep, hwSelectInstrument, hwSelectPortfolio, hwRefreshStep } from './hedge-workflow.js';
import { hwToggleHedged, hwSelectStrategy, hwRerunAdvisor } from './hedge-workflow-recommendation.js';
import { hwSetCoverage, hwSetScenarioTab, hwSetSigmaStop, hwWiSelectPortfolio, hwWiSelectInstrument } from './hedge-workflow-whatif.js';
import { hwSave, hwSaveSelectRow } from './hedge-workflow-save.js';

window.setLanguage        = setLanguage;
_sectionLoaders['equity-scenarios'] = loadEquityScenarios;
window.fnoSelectInstrument = fnoSelectInstrument;

// Overview Portfolio Hedge block (ph-* DOM inside #page-overview): loadPortfolioHedge() is
// called on every boot (see window 'load' handler below); ph* handlers are used by inline
// onclick/oninput in fno.html. NOT a separate page.
window.loadPortfolioHedge = loadPortfolioHedge;
window.phSetCoverage      = phSetCoverage;
window.phSetDuration      = phSetDuration;
window.phToggleHedge      = phToggleHedge;
window.phPickStrategy     = phPickStrategy;
window.phSetScenarioTab   = phSetScenarioTab;

// Hedge Advisor reasoning screen now lives in the Recommendation step (Skip button handler).
window.haSkipToVerdict    = haSkipToVerdict;

// ── Unified Hedge Workflow (F39 Phase 2/3) ───────────────────────────────────
_sectionLoaders['hedge-workflow'] = loadHedgeWorkflow;
window.loadHedgeWorkflow   = loadHedgeWorkflow;
window.hwGoToStep          = hwGoToStep;
window.hwSelectInstrument  = hwSelectInstrument;
window.hwSelectPortfolio   = hwSelectPortfolio;
window.hwRefreshStep       = hwRefreshStep;
// Phase 3 step modules
window.hwToggleHedged      = hwToggleHedged;
window.hwSelectStrategy    = hwSelectStrategy;
window.hwRerunAdvisor      = hwRerunAdvisor;
window.hwSetCoverage       = hwSetCoverage;
window.hwSetSigmaStop      = hwSetSigmaStop;
window.hwWiSelectPortfolio = hwWiSelectPortfolio;
window.hwWiSelectInstrument = hwWiSelectInstrument;
window.hwSetScenarioTab    = hwSetScenarioTab;
window.hwSave              = hwSave;
window.hwSaveSelectRow     = hwSaveSelectRow;

// Redirect aliases — old nav keys stay registered in _sectionLoaders but now
// deep-link into the unified workflow (Migration Plan; see nav.js comment for
// the exact old-key -> step mapping). hedge/equity-hedge previously had no
// _sectionLoaders entry (nav.js special-cased them directly) — now registered
// here too so any direct `_sectionLoaders['hedge']()`-style call also redirects.
function _hwAlias(step) {
  // loadHedgeWorkflow(step) enters the step itself once the saved plan has resolved;
  // no separate hwGoToStep() call (it raced the async load and was overridden by last_step).
  return function () {
    return loadHedgeWorkflow(step);
  };
}
_sectionLoaders['hedge'] = _hwAlias('exposure');
_sectionLoaders['hedge-advisor'] = _hwAlias('recommendation');
_sectionLoaders['equity-hedge'] = _hwAlias('recommendation');
_sectionLoaders['portfolio-hedge'] = _hwAlias('exposure');

// F46 — opening Manoeuvre loads the Zerodha login chip and refreshes the tiles from Zerodha
// (manRefreshLive shows "not logged in" in the chip note without calling Kite when logged out).
_sectionLoaders['manoeuvre'] = () => { loadKiteStatus(); manRefreshLive(); loadHedgeSignal(); };
window.kiteLogin = kiteLogin;
window.loadKiteStatus = loadKiteStatus;

// Study — Rolling Futures Backtest
_sectionLoaders['study'] = loadStudy;

// Experiment — Nifty Options Strangle: summary page (one panel per experiment) + Intraday / Gaps pages
_sectionLoaders['experiment'] = loadExperimentSummary;
window.openExperiment = openExperiment;
window.setExsSummarySource = setExsSummarySource;
_sectionLoaders['experiment-intraday'] = loadExperiment;
window.loadExperiment = loadExperiment;
_sectionLoaders['experiment-gaps'] = loadGapExperiment;
window.loadGapExperiment = loadGapExperiment;
window.setGapSource = setGapSource;
window.fetchExpData = fetchExpData;
_sectionLoaders['banknifty-intraday'] = loadBnExperiment;
window.loadBnExperiment = loadBnExperiment;
window.setBnExpSource = setBnExpSource;
_sectionLoaders['banknifty-gaps'] = loadBnGapExperiment;
window.loadBnGapExperiment = loadBnGapExperiment;
window.setBnGapSource = setBnGapSource;
window.setExpSource = setExpSource;

// F60 — ASML Stop-Loss page
_sectionLoaders['asml-stoploss'] = loadStoplossPage;
window.updateStoploss = updateStoploss;

// F61 — Risk-Reward Setup page + read-only progress ledger on the Scenarios page
_sectionLoaders['rr-setup'] = loadRrSetup;
_sectionLoaders['scenarios'] = loadRrProgress;
window.closeChartModal = closeChartModal;
window.openExpTab = openExpTab;
window.rrsSelectTrade = rrsSelectTrade;
window.rrsSetPeriod = rrsSetPeriod;
window.rrsSetProgPeriod = rrsSetProgPeriod;
window.rrsSave = rrsSave;
window.rrsDeleteTrade = rrsDeleteTrade;

// Trade Analysis — F42 live Kite orders/trades/positions
_sectionLoaders['trade-analysis'] = loadTradeAnalysis;
window.loadTradeAnalysis = loadTradeAnalysis;
window.taSetUnderlying = taSetUnderlying;
window.taSetExpiryMonth = taSetExpiryMonth;
window.taSetIncludeClosed = taSetIncludeClosed;
window.taRefresh = taRefresh;
window.taSwitchTab = taSwitchTab;   // page tabs (Behaviour / Market & P&L / Suggestions / Import / Live)
// F42 Phase 2 — Console import panel (loadImportPanel runs from loadTradeAnalysis)
window.taImpFilesChosen = taImpFilesChosen;
window.taImpUpload = taImpUpload;
window.taImpSetFilter = taImpSetFilter;
window.taImpPage = taImpPage;
window.taImpRefresh = taImpRefresh;
window.taImpDelete = taImpDelete;
// F42 P5 — bundled synthetic sample data (Import-tab card, page banner)
window.taSampleLoad = taSampleLoad;
window.taSampleRemove = taSampleRemove;
// F42 Phase 3 — analytics panels (loadAnalyticsPanels runs from loadTradeAnalysis)
window.taAnRefresh = taAnRefresh;
window.taAnFromChanged = taAnFromChanged;
window.taAnToggleEstimate = taAnToggleEstimate;
window.taAnToggleInfo = taAnToggleInfo;
window.taAnSpotToggle = taAnSpotToggle;   // F42 P4 — lazy Spot vs P&L card
window.taAnChainPick = taAnChainPick;     // F42 P6 — build-up chain picker (re-renders the chart only)
window.taAnSgExpandAll = taAnSgExpandAll; // F42 P6 — Suggestions: Expand all / Collapse all / remembered open-state
window.taAnSgCollapseAll = taAnSgCollapseAll;
window.taAnSgToggle = taAnSgToggle;
window.taAnDetailBToggle = taAnDetailBToggle;   // F42 P6 — Table B top 10 / show all

// F58 — upload your own trade sheet (the uploads list loads from loadTradeAnalysis)
window.taSrcChange = taSrcChange;
window.taUpFileChosen = taUpFileChosen;
window.taUpSheetChanged = taUpSheetChanged;
window.taUpMapChanged = taUpMapChanged;
window.taUpPreview = taUpPreview;
window.taUpCommit = taUpCommit;
window.taUpCancel = taUpCancel;
window.taUpDelete = taUpDelete;

// F62 — intraday Technical Analysis page
_sectionLoaders['technical-analysis'] = loadFnoTechnical;
window.ftaSelectInstrument = ftaSelectInstrument;
window.ftaRefresh = ftaRefresh;

// My Portfolio CTA — navigates to the Hedge Workflow (Exposure step) from Overview.
// Was "navItem = ...[data-section=...]" (stale selector — nav markup uses
// data-page, not data-section, so this lookup was already always null before
// this change); now points at the real hedge-workflow nav item/section.
window.fnoMpGoHedge = function () {
  document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.section').forEach(el => el.classList.remove('active'));
  const navItem = document.querySelector('.nav-item[data-page="hedge-workflow"]');
  if (navItem) navItem.classList.add('active');
  const section = document.getElementById('page-hedge-workflow');
  if (section) section.classList.add('active');
  if (typeof _sectionLoaders['hedge-workflow'] === 'function') {
    _sectionLoaders['hedge-workflow']('exposure');
  }
};

// ── Boot ──────────────────────────────────────────────────────────────────────
initI18n(); applyTranslations();
window.addEventListener('load', async () => {
  await ensureDevToken();
  initNav();
  initExpTabs();
  initApp('real');
  kiteHandleLoginReturn();   // F46: back from Zerodha → open Manoeuvre, show outcome, strip query
  checkStatus();
  loadPortfolioHedge();
  // Poll API status every 30s
  setInterval(checkStatus, 30000);
});
