// 资源概览与按作业的只读核时明细。不向用户展示目录、命令或完整 manifest。
'use strict';
(function () {
  const t = (key, fallback, params = {}) => VCS.t(key, params, fallback);
  const el = id => document.getElementById(id);
  const esc = value => VCS.esc(String(value ?? '—'));
  const number = value => Number.isFinite(value)
    ? value.toLocaleString(VCS.i18n.lang === 'en' ? 'en-US' : 'zh-CN', { maximumFractionDigits: 3 })
    : '—';
  const periods = [7, 30, 90];
  const pageSize = 40;
  const excludedNote = count => t('dashboard.usage.excluded',
    '台账有 {count} 条记录不可读或重复，未计入统计。', { count });

  function renderOverview(result) {
    const display = result && result.ok ? result : {};
    const set = (id, value) => { const field = el(id); if (field) field.textContent = value; };
    const incomplete = !!(display.error || display.excluded_count);
    set('ov-jobs30', incomplete && !display.jobs_total ? '—' : number(display.jobs_30d));
    set('ov-used30', incomplete && !display.used_core_hours_30d ? '—' : number(display.used_core_hours_30d));
    set('ov-ch30', number(display.campaign_estimated_spent));
    // 批次数据不可用时，空上限不能解释为用户未设置预算。
    const hasEstimate = Number.isFinite(display.campaign_estimated_spent);
    const remaining = hasEstimate && Number.isFinite(display.budget_cap)
      ? display.remaining_core_hours : null;
    set('ov-remain', hasEstimate && display.budget_cap === null
      ? t('dashboard.data.no_budget', '未设总上限') : number(remaining));
    const budgetCard = el('ov-remain')?.parentElement;
    if (budgetCard) {
      budgetCard.classList.toggle('ok', Number.isFinite(remaining) && remaining > 0);
      budgetCard.classList.toggle('fail', Number.isFinite(remaining) && remaining < 0);
    }
    const monitor = display.monitor || {};
    set('ov-monitor', monitor.running > 0 ? t('dashboard.jobs.running', '运行中')
      : monitor.queued > 0 ? t('dashboard.jobs.queued', '排队中')
        : !incomplete && monitor.running === 0 && monitor.queued === 0 ? t('dashboard.usage.idle', '空闲') : '—');
    const missing = el('ov-missing');
    if (missing) {
      const gaps = [];
      if (display.excluded_count) gaps.push(excludedNote(display.excluded_count));
      if (display.usage_unknown_n) gaps.push(t('dashboard.usage.missing',
        '{count} 个作业记录不全，未计入核时。', { count: display.usage_unknown_n }));
      if (display.jobs_undated) gaps.push(t('dashboard.usage.undated',
        '{count} 个作业缺少有效创建时间。', { count: display.jobs_undated }));
      missing.hidden = !gaps.length;
      missing.textContent = gaps.join(' ');
    }
  }

  function usageRows(result, limit) {
    const jobs = result.jobs || [];
    const unknown = result.unknown || [];
    const rows = jobs.slice(0, limit).map(row => {
      const basis = [row.profile_fallback ? t('dashboard.usage.profile', '当前集群配置')
        : t('dashboard.usage.attempt', '提交记录')];
      if (row.includes_queue) basis.push(t('dashboard.usage.submitted', '可能含排队时间'));
      if (row.running) basis.push(t('dashboard.jobs.running', '运行中'));
      if (row.attempt_count > 1) basis.push(t('dashboard.usage.rounds', '{count} 轮',
        { count: row.attempt_count }));
      return `<tr><th scope="row" data-i18n-raw>${esc(row.name)}</th>` +
        `<td>${number(row.hours)}</td><td>${number(row.cores)}</td>` +
        `<td>${number(row.core_hours)}</td><td>${esc(basis.join(' · '))}</td></tr>`;
    });
    for (const item of unknown.slice(0, Math.max(0, limit - jobs.length))) {
      const reason = VCS.i18n.lang === 'en'
        ? t('dashboard.usage.unavailable', '记录不完整') : item.reason;
      rows.push(`<tr class="usage-gap"><th scope="row" data-i18n-raw>${esc(item.name)}</th>` +
        `<td colspan="3">${esc(t('dashboard.usage.unknown', '无法计时'))}</td><td>${esc(reason)}</td></tr>`);
    }
    return rows.join('');
  }

  function openDetails() {
    const panel = document.createElement('div');
    const title = t('dashboard.usage.title', '用量明细');
    const headers = [t('dashboard.usage.name', '作业'), t('dashboard.usage.hours', '时长 (h)'),
      t('dashboard.usage.cores', '核数'), t('dashboard.usage.unit', '核时'),
      t('dashboard.usage.source', '依据')];
    panel.className = 'usage-panel';
    panel.innerHTML = '<div class="usage-controls"><label>' +
      esc(t('dashboard.usage.period', '统计时段')) +
      '<select class="ipt" id="usage-days">' + periods.map(days =>
        `<option value="${days}"${days === 30 ? ' selected' : ''}>` +
        esc(t('dashboard.usage.days', '近 {days} 天', { days })) + '</option>').join('') +
      '</select></label><strong id="usage-total" role="status" aria-live="polite"></strong></div>' +
      '<p class="studio-note">' + esc(t('dashboard.usage.explanation',
        '按每轮结束时间筛选，计入该轮完整时长，扣除已记录的重新排队时间。运行中计至当前。缺少运行起点时可能按提交时间估算，包含排队等待。')) + '</p>' +
      '<div class="usage-scroll" tabindex="0" role="region" aria-label="' + esc(title) + '">' +
      '<table><thead><tr>' + headers.map(header => `<th scope="col">${esc(header)}</th>`).join('') +
      '</tr></thead><tbody></tbody></table></div>' +
      '<button class="btn quiet" type="button" hidden>' + esc(t('dashboard.usage.show_more', '显示更多')) + '</button>';
    const modal = VCS.modal({ title, body: panel });
    modal.el.classList.add('usage-dialog');
    const select = panel.querySelector('select');
    const status = panel.querySelector('#usage-total');
    const body = panel.querySelector('tbody');
    const more = panel.querySelector('button');
    let sequence = 0;
    let limit = pageSize;
    let current = null;

    function render() {
      if (!current) return;
      const size = current.jobs.length + current.unknown.length;
      const summary = [];
      if (current.excluded_count) summary.push(excludedNote(current.excluded_count));
      if (current.jobs.length) summary.push(t('dashboard.usage.total', '共 {count} 个作业，{hours} 核时',
        { count: current.jobs_counted, hours: number(current.core_hours) }));
      if (current.unknown.length) summary.push(t('dashboard.usage.missing',
        '{count} 个作业记录不全，未计入核时。', { count: current.unknown.length }));
      status.textContent = summary.join(' · ') || t('dashboard.usage.empty', '所选时段内没有可计时的作业。');
      more.hidden = size <= limit;
      body.innerHTML = usageRows(current, limit);
    }

    async function load() {
      const owner = ++sequence;
      current = null;
      more.hidden = true;
      body.replaceChildren();
      limit = pageSize;
      status.textContent = t('dashboard.usage.loading', '正在读取用量…');
      let result;
      try { result = await VCS.call('usage_stats', Number(select.value)); }
      catch (_) { result = null; }
      if (owner !== sequence || !panel.isConnected) return;
      if (!result || !result.ok || !Array.isArray(result.jobs) || !Array.isArray(result.unknown)) {
        status.textContent = t('dashboard.data.unavailable', '数据暂不可用');
        return;
      }
      current = result;
      render();
    }

    select.addEventListener('change', load);
    more.addEventListener('click', () => { limit += pageSize; render(); });
    load();
  }

  const trigger = el('db-usage-details');
  if (trigger) trigger.addEventListener('click', openDetails);
  window.Usage = { renderOverview };
  if (window.__VCS_TEST__) window.Usage.__test = { usageRows };
})();
