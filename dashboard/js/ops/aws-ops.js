/**
 * F54 AWS Ops Monitor — ops dashboard module.
 * Exports: loadAwsOps, refreshAwsOps
 * Window bindings: window.loadAwsOps, window.refreshAwsOps
 */
import { api } from './api.js';
import { setEl } from './utils.js';

export async function loadAwsOps() {
  try {
    const data = await api('/api/experience/ops/aws-status');
    setEl('ops-aws-instance-count', data.instances ? data.instances.length : '—');
    const running = data.instances ? data.instances.filter(i => i.state === 'running').length : 0;
    setEl('ops-aws-running-count', data.instances ? running : '—');
    if (data.cost) {
      setEl('ops-aws-cost-amount', '$' + data.cost.current_month_usd.toFixed(2));
      const badge = document.getElementById('ops-aws-cost-badge');
      if (badge) {
        badge.textContent = data.cost.alert_level.toUpperCase();
        badge.className = 'badge-' + data.cost.alert_level;
      }
    } else {
      setEl('ops-aws-cost-amount', '—');
      setEl('ops-aws-cost-badge', '—');
    }
    setEl(
      'ops-aws-last-refreshed',
      data.last_refreshed_at ? new Date(data.last_refreshed_at).toLocaleString() : 'Never'
    );
    const tbody = document.getElementById('ops-aws-instance-tbody');
    if (tbody) {
      if (!data.instances || data.instances.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6">No data — click Refresh</td></tr>';
      } else {
        tbody.innerHTML = data.instances.map(i =>
          '<tr>' +
          '<td>' + (i.instance_id || '—') + '</td>' +
          '<td>' + (i.instance_type || '—') + '</td>' +
          '<td>' + (i.state || '—') + '</td>' +
          '<td>' + (i.name || '—') + '</td>' +
          '<td>' + (i.region || '—') + '</td>' +
          '<td>' + (i.launched_at ? new Date(i.launched_at).toLocaleDateString() : '—') + '</td>' +
          '</tr>'
        ).join('');
      }
    }
  } catch (e) {
    setEl('ops-aws-instance-count', '—');
    setEl('ops-aws-running-count', '—');
    setEl('ops-aws-cost-amount', '—');
    setEl('ops-aws-cost-badge', '—');
    setEl('ops-aws-last-refreshed', '—');
  }
}

export async function refreshAwsOps() {
  try {
    await api('/api/v1/workflow/aws/refresh', 'POST', {});
    await loadAwsOps();
  } catch (e) {
    setEl('ops-aws-cost-badge', 'Error');
  }
}
