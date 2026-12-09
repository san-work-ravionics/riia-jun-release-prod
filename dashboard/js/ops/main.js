// ── Ops Dashboard — Entry Point ───────────────────────────────────────────────
import { nav, sectionLoaders, loadSection } from './nav.js';
import { loadOverview } from './overview.js';
import { loadMonitoring } from './monitoring.js';
import { loadDeploy } from './deploy.js';
import { loadObservability } from './observability.js';
import { loadErrorLog, runTradeAnalysisCheck } from './diagnostics.js';
import { loadArchitecture, selectArchContainer } from './architecture.js';
import { loadChat } from './chat.js';
import { loadDailyOps, triggerSnapshot, loadInstruments, toggleInstrument, saveInstruments, searchInstrument, onboardInstrument } from './daily-ops.js';
import { loadRisk } from './risk.js';
import { refreshSidebar } from './sidebar.js';
import { loadTestResults } from './test-results.js';
import { loadUsers, saveUserRoles } from './users.js';
import { loadAgentBuilds, submitTokenEstimate, toggleEstimateWidget, closeChartModal } from './agent-builds.js';
import { loadGameCompliance, toggleGcDetail } from './game-compliance.js';
import { loadAlerts } from './alerts.js';
import { loadSourceAvailability } from './source-availability.js';
import { loadFunctionalKPIs } from './functional-kpis.js';
import { loadUtilities, runGoal, runMarket, runStrategy, runFullPipeline, doReset } from './utils.js';
import { loadApiMetrics, filterApiMetrics } from './api-metrics.js';
import { loadAwsOps, refreshAwsOps } from './aws-ops.js';  // F54
import { initI18n, setLanguage, applyTranslations } from '../shared/i18n.js';
import { ensureDevToken } from '../shared/dev-auth.js';

// ── Populate section loader registry ─────────────────────────────────────────
sectionLoaders['overview']             = loadOverview;
sectionLoaders['monitoring']           = loadMonitoring;
sectionLoaders['test']                 = loadTestResults;
sectionLoaders['deploy']               = loadDeploy;
sectionLoaders['observability']        = () => { loadErrorLog(); return loadObservability(); };
sectionLoaders['chat']                 = loadChat;
sectionLoaders['risk']                 = () => { loadRisk(); loadDailyOps(); loadInstruments(); };
sectionLoaders['users']                = loadUsers;
sectionLoaders['agent-builds']         = loadAgentBuilds;
sectionLoaders['game-compliance']      = loadGameCompliance;
sectionLoaders['architecture']         = loadArchitecture;
sectionLoaders['aws']                  = loadAwsOps;  // F54

// ── Window bindings for inline onclick= attributes ────────────────────────────
window.nav                    = nav;
window.loadErrorLog           = loadErrorLog;            // Observability → Error log
window.runTradeAnalysisCheck  = runTradeAnalysisCheck;   // Observability → Trade Analysis diagnostics
window.refreshTestResults     = loadTestResults;
window.triggerSnapshot        = triggerSnapshot;
window.loadChat               = loadChat;
window.loadDailyOps           = loadDailyOps;
window.toggleInstrument       = toggleInstrument;
window.saveInstruments        = saveInstruments;
window.searchInstrument       = searchInstrument;
window.onboardInstrument      = onboardInstrument;
window.loadUsers              = loadUsers;
window.saveUserRoles          = saveUserRoles;
window.loadAgentBuilds        = loadAgentBuilds;
window.submitTokenEstimate    = submitTokenEstimate;
window.toggleEstimateWidget   = toggleEstimateWidget;
window.closeChartModal        = closeChartModal;
window.loadGameCompliance     = loadGameCompliance;
window.toggleGcDetail         = toggleGcDetail;
window.runGoal                = runGoal;
window.runMarket              = runMarket;
window.runStrategy            = runStrategy;
window.runFullPipeline        = runFullPipeline;
window.doReset                = doReset;
window.filterApiMetrics       = filterApiMetrics;
window.setLanguage            = setLanguage;
window.selectArchContainer    = selectArchContainer;
window.loadAwsOps             = loadAwsOps;   // F54
window.refreshAwsOps          = refreshAwsOps;  // F54

// ── Boot ──────────────────────────────────────────────────────────────────────
initI18n(); applyTranslations();
document.addEventListener('DOMContentLoaded', async () => {
  await ensureDevToken();  // localhost: mint the dev token before the first call (production: ops.html login gate)
  loadOverview();
  loadMonitoring();
  loadAlerts();
  loadSourceAvailability();
  loadFunctionalKPIs();
  setInterval(refreshSidebar, 30000);
});
