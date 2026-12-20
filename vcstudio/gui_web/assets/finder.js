// 本机页面和项目切换器。只读取工作区已公开的项目字段，导航走现有未保存检查。
'use strict';
(function () {
  const t = (key, fallback, params = {}) => VCS.t(key, params, fallback);
  const keywords = {
    'prepare-structure': ['finder.keywords.prepare_structure', 'POSCAR CIF surface slab SMILES molecule'],
    'prepare-input': ['finder.keywords.prepare_input', 'INCAR POTCAR KPOINTS VASP Gaussian DFT'],
    'prepare-templates': ['finder.keywords.prepare_templates', 'recipe method'],
    'prepare-preflight': ['finder.keywords.prepare_preflight', 'check validation'],
    'project-overview': ['finder.keywords.project_overview', 'import adsorption Li-S'],
    'run-jobs': ['finder.keywords.run_jobs', 'queue submit continue monitor'],
    'run-remote': ['finder.keywords.run_remote', 'SSH PBS Slurm HPC'],
    'analyze-energy': ['finder.keywords.analyze_energy', 'adsorption ΔE'],
    'analyze-thermo': ['finder.keywords.analyze_thermo', 'free energy ΔG NEB'],
    'analyze-kinetics': ['finder.keywords.analyze_kinetics', 'CatMAP'],
    'analyze-electronic': ['finder.keywords.analyze_electronic', 'DOS PDOS bands'],
    'analyze-charge': ['finder.keywords.analyze_charge', 'Bader ELF'],
    'analyze-wavefunction': ['finder.keywords.analyze_wavefunction', 'Multiwfn VMD GaussView ESP NCI AIM cube'],
    'publish-report': ['finder.keywords.publish_report', 'PDF Word DOCX HTML'],
    'publish-figures': ['finder.keywords.publish_figures', 'plot chart'],
    'publish-export': ['finder.keywords.publish_export', 'archive DOI ZIP'],
    'environment-cluster': ['finder.keywords.environment_cluster', 'SSH'],
    'environment-settings': ['finder.keywords.environment_settings', 'mode language theme'],
  };

  function normalized(value) {
    return String(value || '').normalize('NFKC').trim().toLowerCase();
  }

  function entries() {
    const workspace = VCS.workspace;
    const projects = workspace.projects.filter(project => project.id && project.id !== 'current');
    const projectId = workspace.state.project_id;
    const missingProject = projectId && projectId !== 'current' &&
      !projects.some(project => project.id === projectId);
    const rows = [];
    for (const [id, def] of Object.entries(workspace.routes)) {
      const scoped = !def.standalone && ['project', 'analyze', 'publish'].includes(def.area);
      if (scoped && missingProject) continue;
      if (!workspace.routeIsAvailable(def)) continue;
      const label = t(def.labelKey, def.label);
      const areaKey = 'finder.' + def.area;
      const area = t(areaKey, def.area);
      const [tagKey, aliases] = keywords[id] || [];
      const localized = tagKey && ((VCS.i18n.source || {})[tagKey] || t(tagKey, ''));
      rows.push({
        id, kind: 'route', label, detail: area, projectId: scoped ? projectId : '',
        search: normalized([area, label, def.label, id.replaceAll('-', ' '), aliases, localized].join(' ')),
      });
    }
    if (workspace.routeIsAvailable(workspace.routes['project-overview'])) {
      const labels = workspace.projectLabels(projects);
      for (const project of projects) {
        const label = labels.get(project.id);
        if (!label) continue;
        const progress = t('finder.project_status', '完成 {done} / {total}', {
          done: project.n_done ?? '—', total: project.n_members ?? '—',
        });
        rows.push({
          id: project.id, kind: 'project', label,
          detail: t('finder.project', '项目') + ' · ' + progress,
          search: normalized([label, project.id, 'project', t('finder.project', '项目')].join(' ')),
        });
      }
    }
    return rows;
  }

  function match(rows, input) {
    const query = normalized(input);
    if (!query) return rows;
    const tokens = query.split(/\s+/);
    const starts = [];
    const rest = [];
    for (const row of rows) {
      if (!tokens.every(token => row.search.includes(token))) continue;
      (normalized(row.label).startsWith(query) ? starts : rest).push(row);
    }
    return starts.concat(rest);
  }

  function activate(row, dialog) {
    // 模式和项目列表可能在弹窗打开期间刷新。按目标身份复核，不能沿用旧索引。
    if (!entries().some(item => item.kind === row.kind && item.id === row.id &&
        item.projectId === row.projectId)) return null;
    const project = row.kind === 'project';
    const options = { source: 'workspace-search' };
    const projectId = project ? row.id : row.projectId;
    if (projectId) options.projectId = projectId;
    // 先归还焦点，再由工作区接管未保存确认和页面聚焦。
    if (dialog) dialog.close();
    return VCS.workspace.navigateRoute(project ? 'project-overview' : row.id, options);
  }

  let generation = 0;
  function open() {
    if (!VCS.workspace || document.querySelector('.modal-mask, .shell-backdrop:not([hidden])')) return;
    const session = ++generation;
    const body = document.createElement('div');
    body.className = 'finder';
    body.innerHTML = '<input id="finder-query" type="search" autocomplete="off" spellcheck="false" ' +
      'role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="finder-list" ' +
      'aria-describedby="finder-keys">' +
      '<div class="finder-results" role="listbox" id="finder-list" tabindex="-1"></div>' +
      '<div class="finder-footer"><span class="finder-keys" id="finder-keys"></span>' +
      '<span class="finder-total" role="status" aria-live="polite"></span></div>';
    const input = body.querySelector('input');
    const list = body.querySelector('#finder-list');
    const title = t('finder.open', '搜索页面和项目');
    input.placeholder = t('finder.placeholder', '输入页面、任务关键词或项目名');
    input.setAttribute('aria-label', title);
    list.setAttribute('aria-label', title);
    body.querySelector('.finder-keys').textContent = t('finder.keys', '↑ ↓ 选择　Enter 打开　Esc 关闭');
    const dialog = VCS.modal({ title, body });
    dialog.el.classList.add('finder-dialog');
    let selected = -1;
    let rows = [];

    function highlight(index) {
      const previous = list.children[selected];
      if (previous) previous.setAttribute('aria-selected', 'false');
      selected = index;
      const item = list.children[index];
      if (!item) { input.removeAttribute('aria-activedescendant'); return; }
      item.setAttribute('aria-selected', 'true');
      input.setAttribute('aria-activedescendant', item.id);
      item.scrollIntoView({ block: 'nearest' });
    }

    function update() {
      rows = match(entries(), input.value);
      const fragment = document.createDocumentFragment();
      rows.forEach((row, index) => {
        const item = document.createElement('div');
        item.className = 'finder-entry';
        item.setAttribute('role', 'option');
        item.setAttribute('aria-selected', 'false');
        item.dataset.index = String(index);
        item.dataset.kind = row.kind;
        item.id = 'finder-entry-' + index;
        const name = document.createElement('strong');
        if (row.kind === 'project') name.setAttribute('data-i18n-raw', '');
        name.textContent = row.label;
        const detail = document.createElement('span');
        detail.textContent = row.detail;
        item.append(name, detail);
        fragment.appendChild(item);
      });
      list.replaceChildren(fragment);
      if (!rows.length) {
        const empty = document.createElement('div');
        empty.className = 'finder-empty';
        empty.textContent = t('finder.empty', '当前模式中没有匹配项。请更换关键词或切换模式。');
        list.appendChild(empty);
      }
      body.querySelector('.finder-total').textContent = t('finder.results', '{count} 个结果',
        { count: rows.length });
      highlight(rows.length ? 0 : -1);
    }

    async function choose(index) {
      if (!rows[index] || !input.isConnected || session !== generation) return;
      try {
        const navigation = activate(rows[index], dialog);
        if (navigation === null) {
          update();
          input.focus({ preventScroll: true });
          return;
        }
        await navigation;
      } catch (_) {
        if (session === generation) VCS.toast(t('dashboard.data.unavailable', '数据暂不可用'), 'fail');
      }
    }

    list.addEventListener('click', event => {
      const item = event.target.closest('[data-index]');
      if (item && item === list.children[item.dataset.index]) choose(Number(item.dataset.index));
    });
    input.addEventListener('input', update);
    input.addEventListener('keydown', event => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey ||
          event.metaKey || event.shiftKey || !rows.length) return;
      if (event.key === 'Enter') {
        event.preventDefault();
        if (!event.repeat) choose(selected);
        return;
      }
      if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      event.preventDefault();
      highlight((selected + rows.length + (event.key === 'ArrowDown' ? 1 : -1)) % rows.length);
    });
    update();
    return true;
  }

  const trigger = document.getElementById('finder-toggle');
  if (trigger) trigger.addEventListener('click', open);
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.repeat || event.isComposing || event.altKey || event.shiftKey ||
        (!event.ctrlKey && !event.metaKey) || event.key.toLowerCase() !== 'k') return;
    if (open()) event.preventDefault();
  });
  if (window.__VCS_TEST__) window.__VCS_FINDER_TEST__ = { entries, match, activate };
})();
