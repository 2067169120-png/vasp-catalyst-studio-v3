// report-workbench.js — Phase C report configuration, bound preview and publishing UI.
// Scientific snapshot/validation/revision fields are server-owned and are never
// accepted from editable controls or reconstructed by the browser.
'use strict';

(function () {
  const VCS = window.VCS;
  if (!VCS) return;

  const $ = id => document.getElementById(id);
  const PROJECT_ID_RE = /^[A-Za-z0-9._~-]{1,160}$/;
  const CAPSULE_TOKEN_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$/;
  const SHA256_RE = /^[a-f0-9]{64}$/;
  let capsuleNonce = 0;
  let archiveNonce = 0;
  const FORMAT_ORDER = Object.freeze(['html', 'docx', 'pdf']);
  const STEP_ORDER = Object.freeze([
    'scope', 'audience', 'gates', 'outline', 'content', 'language', 'export',
  ]);
  const REQUEST_KEYS = Object.freeze([
    'preset_id', 'requested_kind', 'audience', 'locale', 'formats',
    'scope', 'outline', 'theme_id', 'options',
  ]);

  const State = {
    projectId: '',
    projectName: '',
    mode: 'report',
    appliedMode: '',
    loadedSpecQuery: '',
    routeQuery: {},
    pendingIntent: null,
    bootstrap: null,
    catalog: null,
    spec: null,
    capabilities: Object.create(null),
    capabilityReady: false,
    preview: null,
    history: [],
    historyStatus: 'loading',
    historyError: '',
    outputDestinationToken: '',
    outputDisplayName: '',
    outputProjectId: '',
    lastPublish: null,
    publishedPreviewId: '',
    dirty: true,
    bootstrapBusy: false,
    previewBusy: false,
    publishBusy: false,
    bootstrapGeneration: 0,
    previewGeneration: 0,
    publishGeneration: 0,
    routeGeneration: 0,
    previewTimer: null,
    activeStep: 'scope',
    formatStates: Object.create(null),
    insightBusy: false,
    insightStatus: 'empty',
    insightDiff: null,
    insightGraph: null,
    capsuleDestinationToken: '',
    capsuleDestinationName: '',
    capsuleProjectId: '',
    capsuleRevisionId: '',
    capsuleOperationKey: '',
    capsuleReceipt: null,
    capsuleReceiptFingerprint: '',
    capsuleGeneration: 0,
    archiveBusy: false,
    archiveStatus: 'idle',
    archiveRevisionId: '',
    archivePlan: null,
    archiveConfirmationToken: '',
    archiveDestinationToken: '',
    archiveResult: null,
    archiveGeneration: 0,
    archiveOperationKey: '',
    archivePreviewToken: '',
    archiveDestinationBinding: '',
    archiveEnvelope: null,
    archiveEnvelopeFingerprint: '',
  };

  function plain(value) {
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  }

  function clone(value) {
    try { return JSON.parse(JSON.stringify(value)); } catch (_) { return null; }
  }

  function safeId(value) {
    const text = String(value || '').trim();
    return PROJECT_ID_RE.test(text) ? text : '';
  }

  function safeText(value, fallback = '—') {
    if (value === null || value === undefined || value === '') return fallback;
    return String(value);
  }

  function sameProject(projectId) {
    const current = currentProject();
    return !!current && projectIdentity(current) === projectId;
  }

  function projectIdentity(project) {
    return safeId(project && (project.project_id || project.id || project.project_uuid));
  }

  function currentProject() {
    if (window.Project && typeof window.Project.current === 'function') {
      const project = window.Project.current();
      if (project && projectIdentity(project)) return project;
    }
    const workspace = VCS.workspace;
    const id = safeId(workspace && workspace.state && workspace.state.project_id);
    if (!id || !workspace || !Array.isArray(workspace.projects)) return null;
    return workspace.projects.find(project => safeId(project.id || project.project_id) === id) || null;
  }

  function draftKey(projectId = State.projectId, mode = State.mode) {
    const suffix = String(projectId || '').replace(/[^A-Za-z0-9._-]/g, '-').slice(0, 60);
    const modeSuffix = String(mode || 'report').replace(/[^A-Za-z0-9._-]/g, '-').slice(0, 24);
    return suffix && modeSuffix ? `report-spec-${suffix}-${modeSuffix}` : '';
  }

  function setOperation(message, kind = '') {
    const box = $('rw-operation-status');
    if (!box) return;
    box.textContent = String(message || '');
    box.className = 'rw-operation-status' + (kind ? ` ${kind}` : '');
  }

  function showAlert(message) {
    const box = $('rw-alert');
    if (!box) return;
    const text = String(message || '').trim();
    box.hidden = !text;
    box.textContent = text;
  }

  function pathValue(object, path) {
    return String(path || '').split('.').reduce((value, part) =>
      value && typeof value === 'object' ? value[part] : undefined, object);
  }

  function setPath(object, path, value) {
    const parts = String(path || '').split('.').filter(Boolean);
    if (!object || !parts.length) return;
    let target = object;
    parts.slice(0, -1).forEach(part => {
      if (!target[part] || typeof target[part] !== 'object' || Array.isArray(target[part])) {
        target[part] = {};
      }
      target = target[part];
    });
    target[parts[parts.length - 1]] = value;
  }

  function requestFromSpec() {
    const source = plain(State.spec);
    const request = {};
    REQUEST_KEYS.forEach(key => {
      if (Object.prototype.hasOwnProperty.call(source, key)) request[key] = clone(source[key]);
    });
    return request;
  }

  function specFingerprint() {
    try { return JSON.stringify(requestFromSpec()); } catch (_) { return ''; }
  }

  function publicSnapshotId(preview) {
    const snapshot = plain(preview && preview.public_snapshot);
    return String(snapshot.snapshot_id || snapshot.id || snapshot.semantic_sha256 ||
      snapshot.input_fingerprint || '');
  }

  function hasCompletePreviewToken(preview) {
    const token = plain(preview && preview.preview_token);
    const hash = value => /^[0-9a-f]{64}$/.test(String(value || ''));
    return token.schema === 'vcstudio.report-preview-token/v1' &&
      String(token.preview_id || '') === String(preview && preview.preview_id || '') &&
      safeId(token.project_id) === State.projectId &&
      ['spec_sha256', 'snapshot_sha256', 'validation_sha256', 'report_model_sha256']
        .every(key => hash(token[key])) &&
      Number.isSafeInteger(Number(token.base_revision)) && Number(token.base_revision) >= 0 &&
      (token.base_manifest_sha256 === null || hash(token.base_manifest_sha256));
  }

  function revisionNumber(value) {
    if (value === null || value === undefined) return null;
    if (typeof value === 'number' || typeof value === 'string') {
      const number = Number(value);
      return Number.isSafeInteger(number) && number >= 0 ? number : null;
    }
    const record = plain(value);
    return revisionNumber(record.sequence != null ? record.sequence : record.revision);
  }

  function catalogRecord(value) {
    if (Array.isArray(value)) return value;
    return Object.entries(plain(value)).map(([id, record]) =>
      Object.assign({ id }, plain(record)));
  }

  function uiIsEnglish() {
    return !!(VCS.i18n && VCS.i18n.lang === 'en');
  }

  function tr(key, zh, en = zh, params = {}) {
    return VCS.t(key, params, uiIsEnglish() ? en : zh);
  }

  function labelOf(record, fallback) {
    return String(uiIsEnglish()
      ? (record.label_en || record.label || record.name || fallback)
      : (record.label_zh || record.label || record.name || fallback));
  }

  function normalizeHistory(value, projectId) {
    const body = plain(value);
    const wrongProject = record => 'project_id' in record && record.project_id !== projectId;
    if (wrongProject(body)) return null;
    const rows = Array.isArray(value) ? value : body.revisions || body.history || body.items || body.entries;
    if (!Array.isArray(rows) || rows.some(row => plain(row) !== row || wrongProject(row))) return null;
    const ids = rows.map(insightRevision).filter(Boolean);
    return new Set(ids).size === ids.length ? rows : null;
  }

  function normalizeAccessibility(value) {
    const record = plain(value);
    const statuses = new Set(['conditional', 'partial', 'unsupported', 'unknown']);
    const status = statuses.has(record.status) ? record.status : 'unknown';
    const normalized = {
      status,
      reason: String(record.reason || '服务端未声明该格式的可访问性能力。'),
      reason_zh: String(record.reason_zh || record.reason || '服务端未声明该格式的可访问性能力。'),
      reason_en: String(record.reason_en || record.reason ||
        'The server did not declare accessibility support for this format.'),
    };
    [
      'visual', 'searchable', 'semantic_structure', 'document_language',
      'metadata', 'image_alt', 'tagged', 'pdf_ua', 'manual_review_required',
    ].forEach(name => {
      normalized[name] = typeof record[name] === 'boolean' ? record[name] : null;
    });
    return normalized;
  }

  function accessibilitySummary(value) {
    const accessibility = normalizeAccessibility(value);
    const labels = uiIsEnglish()
      ? { conditional: 'conditional', partial: 'partial', unsupported: 'unsupported', unknown: 'unknown' }
      : { conditional: '有条件', partial: '部分', unsupported: '不支持', unknown: '未知' };
    const reason = uiIsEnglish() ? accessibility.reason_en : accessibility.reason_zh;
    return VCS.t('report.accessibility.summary', {
      status: labels[accessibility.status], reason,
    }, '可访问性：{status}。{reason}');
  }

  function explicitCapabilities(bootstrap, capabilityResult) {
    const catalog = plain(bootstrap && (bootstrap.catalog || bootstrap.report_catalog));
    const sources = [
      plain(capabilityResult && capabilityResult.formats),
      plain(bootstrap && bootstrap.capabilities && bootstrap.capabilities.formats),
      plain(bootstrap && bootstrap.formats),
      plain(catalog.formats),
    ];
    const accessibilitySources = [
      plain(capabilityResult && capabilityResult.accessibility),
      plain(bootstrap && bootstrap.capabilities && bootstrap.capabilities.accessibility),
      plain(bootstrap && bootstrap.accessibility),
      plain(catalog.accessibility),
    ];
    const normalized = Object.create(null);
    FORMAT_ORDER.forEach(format => {
      const record = sources.map(source => source[format]).find(item =>
        item && typeof item === 'object' && typeof item.available === 'boolean');
      const nestedAccessibility = sources.map(source => plain(source[format]).accessibility)
        .find(item => item && typeof item === 'object');
      const topLevelAccessibility = accessibilitySources.map(source => source[format])
        .find(item => item && typeof item === 'object');
      normalized[format] = {
        available: record ? record.available === true : false,
        reason: record ? String(record.reason || '') : '服务端未明确确认此格式可用。',
        accessibility: normalizeAccessibility(nestedAccessibility || topLevelAccessibility),
      };
    });
    return normalized;
  }

  function selectedFormatsAreAvailable() {
    const formats = Array.isArray(State.spec && State.spec.formats) ? State.spec.formats : [];
    return State.capabilityReady && formats.length > 0 && formats.every(format =>
      FORMAT_ORDER.includes(format) && State.capabilities[format] &&
      State.capabilities[format].available === true);
  }

  function activateStep(step, { focus = false } = {}) {
    const wanted = STEP_ORDER.includes(step) ? step : 'scope';
    State.activeStep = wanted;
    document.querySelectorAll('#rw-step-list [data-rw-step]').forEach(button => {
      const active = button.dataset.rwStep === wanted;
      if (active) button.setAttribute('aria-current', 'step');
      else button.removeAttribute('aria-current');
      button.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll('#rw-spec-form [data-rw-panel]').forEach(panel => {
      panel.hidden = panel.dataset.rwPanel !== wanted;
    });
    if (focus) {
      const panel = $(`rw-step-${wanted}`);
      const target = panel && panel.querySelector('input:not([disabled]),select:not([disabled]),button:not([disabled])');
      if (target) target.focus();
    }
  }

  function replaceOptions(select, records, current, fallbackLabel) {
    if (!select) return;
    select.innerHTML = '';
    records.forEach(raw => {
      const record = typeof raw === 'string' ? { id: raw } : plain(raw);
      const id = String(record.id || record.value || '').trim();
      if (!id) return;
      const option = document.createElement('option');
      option.value = id;
      option.textContent = labelOf(record, fallbackLabel ? fallbackLabel(id) : id);
      select.appendChild(option);
    });
    if (Array.from(select.options).some(option => option.value === String(current || ''))) {
      select.value = String(current);
    }
  }

  function capabilityAvailable(record) {
    return !!record && typeof record === 'object' && record.available === true;
  }

  function capabilityReason(record, availableLabel = '服务端已确认可用') {
    const value = plain(record);
    if (value.available === true) return String(value.reason || availableLabel);
    return String(value.reason || '服务端未明确声明 available=true，当前控制已禁用。');
  }

  function replaceCapabilityOptions(select, records, current, fallbackLabel) {
    if (!select) return;
    const wanted = String(current || '');
    select.innerHTML = '';
    records.forEach(raw => {
      const record = typeof raw === 'string' ? { id: raw } : plain(raw);
      const id = String(record.id || record.value || '').trim();
      if (!id) return;
      const option = document.createElement('option');
      option.value = id;
      option.textContent = labelOf(record, fallbackLabel ? fallbackLabel(id) : id);
      option.disabled = !capabilityAvailable(record);
      option.title = capabilityReason(record);
      option.setAttribute('data-capability-available', record.available === true ? 'true' : 'false');
      select.appendChild(option);
    });
    if (Array.from(select.options).some(option => option.value === wanted)) select.value = wanted;
    const anyAvailable = Array.from(select.options).some(option => !option.disabled);
    select.setAttribute('data-capability-available', anyAvailable ? 'true' : 'false');
    select.disabled = !anyAvailable;
  }

  function catalogCapability(records, id) {
    return catalogRecord(records).find(record =>
      String(record.id || record.value || '') === String(id || '')) || null;
  }

  function capabilitySummary(records, selected) {
    const current = capabilityReason(selected);
    const blocked = catalogRecord(records).filter(record => !capabilityAvailable(record));
    if (!blocked.length) return current;
    const details = blocked.map(record =>
      `${labelOf(record, record.id || '选项')}（${capabilityReason(record)}）`);
    return VCS.t('report.capability.unavailable_summary', {
      current, details: details.join('、'),
    }, '{current}；当前不可用：{details}');
  }

  function syncCapabilityControls() {
    const catalog = plain(State.catalog); const spec = plain(State.spec);
    const locale = catalogCapability(catalog.locales, spec.locale);
    const theme = catalogCapability(catalog.themes, spec.theme_id);
    const bilingualId = pathValue(spec, 'options.bilingual_mode') || 'none';
    const bilingual = catalogCapability(catalog.bilingual_modes, bilingualId);
    replaceCapabilityOptions($('rw-locale'), catalogRecord(catalog.locales), spec.locale);
    replaceCapabilityOptions($('rw-theme'), catalogRecord(catalog.themes), spec.theme_id);
    replaceCapabilityOptions($('rw-bilingual'), catalogRecord(catalog.bilingual_modes), bilingualId);
    [['rw-locale-capability', locale, catalog.locales],
      ['rw-theme-capability', theme, catalog.themes],
      ['rw-bilingual-capability', bilingual, catalog.bilingual_modes]]
      .forEach(([id, record, records]) => {
      const note = $(id); if (!note) return;
      note.textContent = capabilitySummary(records, record);
      note.classList.toggle('blocked', !capabilityAvailable(record));
      note.classList.toggle('limited', capabilityAvailable(record) &&
        catalogRecord(records).some(item => !capabilityAvailable(item)));
    });
    const precision = plain(catalog.precision); const precisionControl = $('rw-precision');
    if (precisionControl) {
      if (Number.isSafeInteger(Number(precision.minimum))) precisionControl.min = String(precision.minimum);
      if (Number.isSafeInteger(Number(precision.maximum))) precisionControl.max = String(precision.maximum);
      precisionControl.setAttribute('data-capability-available', precision.available === true ? 'true' : 'false');
      precisionControl.disabled = precision.available !== true;
    }
    const precisionNote = $('rw-precision-capability');
    if (precisionNote) {
      precisionNote.textContent = capabilityReason(precision);
      precisionNote.classList.toggle('blocked', precision.available !== true);
    }
  }

  function specCapabilitiesSatisfied() {
    const catalog = plain(State.catalog); const spec = plain(State.spec);
    const selected = [
      catalogCapability(catalog.locales, spec.locale),
      catalogCapability(catalog.themes, spec.theme_id),
      catalogCapability(catalog.bilingual_modes,
        pathValue(spec, 'options.bilingual_mode') || 'none'),
      plain(catalog.precision),
    ];
    return selected.every(capabilityAvailable);
  }

  function renderPresets() {
    const fieldset = $('rw-presets');
    if (!fieldset) return;
    const catalog = plain(State.catalog);
    const presets = catalogRecord(catalog.presets || State.bootstrap && State.bootstrap.presets);
    fieldset.innerHTML = '<legend>内置预设</legend>';
    fieldset.setAttribute('aria-busy', 'false');
    if (!presets.length) {
      const p = document.createElement('p');
      p.textContent = '服务端没有返回可用预设；已阻止预览和发布。';
      fieldset.appendChild(p);
      return;
    }
    const list = document.createElement('div');
    list.className = 'rw-preset-list';
    presets.forEach(record => {
      const id = String(record.id || '').trim();
      if (!id) return;
      const label = document.createElement('label');
      label.className = 'rw-preset';
      const input = document.createElement('input');
      input.type = 'radio'; input.name = 'rw-preset'; input.value = id;
      input.checked = id === String(State.spec && State.spec.preset_id || '');
      input.setAttribute('data-preset-id', id);
      const title = document.createElement('b'); title.textContent = labelOf(record, id);
      const description = document.createElement('small');
      description.textContent = String(uiIsEnglish()
        ? (record.description_en || record.description || record.description_zh || '')
        : (record.description_zh || record.description || record.description_en || ''));
      label.append(input, title, description); list.appendChild(label);
    });
    fieldset.appendChild(list);
  }

  function renderOutline() {
    const fieldset = $('rw-outline');
    if (!fieldset) return;
    const catalog = plain(State.catalog);
    const sections = catalogRecord(catalog.sections);
    const selected = new Set(Array.isArray(State.spec && State.spec.outline) ? State.spec.outline : []);
    fieldset.innerHTML = '<legend>选择并按预设顺序生成章节</legend>';
    fieldset.setAttribute('aria-busy', 'false');
    if (!sections.length) {
      const p = document.createElement('p'); p.textContent = '服务端没有返回章节目录。';
      fieldset.appendChild(p); return;
    }
    const list = document.createElement('div'); list.className = 'rw-outline-list';
    sections.forEach(record => {
      const id = String(record.id || '').trim(); if (!id) return;
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox'; input.value = id; input.checked = selected.has(id);
      input.setAttribute('data-outline-id', id);
      const span = document.createElement('span'); span.textContent = labelOf(record, id);
      label.append(input, span); list.appendChild(label);
    });
    fieldset.appendChild(list);
  }

  function renderFormats() {
    const fieldset = $('rw-formats');
    if (!fieldset) return;
    const catalog = plain(State.catalog);
    const records = plain(catalog.formats);
    const selected = new Set(Array.isArray(State.spec && State.spec.formats) ? State.spec.formats : []);
    fieldset.setAttribute('aria-busy', State.capabilityReady ? 'false' : 'true');
    let list = fieldset.querySelector('.rw-format-list');
    if (!list) {
      Array.from(fieldset.children).forEach(child => {
        if (child.tagName !== 'LEGEND') child.remove();
      });
      list = document.createElement('div'); list.className = 'rw-format-list';
      fieldset.appendChild(list);
    }
    FORMAT_ORDER.forEach(format => {
      const record = Object.assign({ id: format }, plain(records[format]));
      const capability = State.capabilities[format] || {
        available: false,
        reason: '能力状态未知。',
        accessibility: normalizeAccessibility(null),
      };
      let input = list.querySelector(`[data-format-id="${format}"]`);
      let label = input && input.closest('label');
      if (!label) {
        label = document.createElement('label');
        input = document.createElement('input');
        input.type = 'checkbox'; input.value = format;
        input.setAttribute('data-format-id', format);
        const body = document.createElement('span');
        const title = document.createElement('b'); title.setAttribute('data-format-title', format);
        const reason = document.createElement('small'); reason.setAttribute('data-format-reason', format);
        body.append(title, reason); label.append(input, body); list.appendChild(label);
      }
      label.classList.toggle('unavailable', capability.available !== true);
      input.checked = selected.has(format);
      input.disabled = capability.available !== true || State.previewBusy || State.publishBusy;
      input.setAttribute('aria-disabled', input.disabled ? 'true' : 'false');
      const title = label.querySelector(`[data-format-title="${format}"]`);
      const reason = label.querySelector(`[data-format-reason="${format}"]`);
      if (title) title.textContent = labelOf(record, format.toUpperCase());
      const renderStatus = capability.available === true
        ? (uiIsEnglish() ? 'Rendering available' : '生成可用')
        : `${uiIsEnglish() ? 'Rendering unavailable' : '生成不可用'}：${
          capability.reason || (uiIsEnglish()
            ? 'The server did not confirm availability.' : '服务端未明确确认可用')}`;
      const accessibility = normalizeAccessibility(capability.accessibility);
      label.setAttribute('data-accessibility-status', accessibility.status);
      reason.textContent = `${renderStatus}${uiIsEnglish() ? '; ' : '；'}${
        accessibilitySummary(accessibility)}`;
    });
  }

  function syncSimpleControls() {
    const spec = plain(State.spec);
    const values = {
      'rw-stable-only': !!pathValue(spec, 'scope.stable_only'),
      'rw-include-failed': !!pathValue(spec, 'scope.include_failed'),
      'rw-species': (pathValue(spec, 'scope.species') || []).join(', '),
      'rw-configurations': (pathValue(spec, 'scope.configuration_ids') || []).join(', '),
      'rw-requested-kind': spec.requested_kind || '',
      'rw-audience': spec.audience || '',
      'rw-include-thermo': !!pathValue(spec, 'options.include_thermochemistry'),
      'rw-precision': pathValue(spec, 'options.precision') || 4,
      'rw-locale': spec.locale || '',
      'rw-bilingual': pathValue(spec, 'options.bilingual_mode') || 'none',
      'rw-theme': spec.theme_id || '',
      'rw-version-policy': pathValue(spec, 'options.version_policy') || 'new_revision',
    };
    Object.entries(values).forEach(([id, value]) => {
      const control = $(id); if (!control) return;
      if (control.type === 'checkbox') control.checked = !!value;
      else control.value = String(value == null ? '' : value);
    });
    const catalog = plain(State.catalog);
    replaceOptions($('rw-audience'), catalogRecord(catalog.audiences), spec.audience);
    syncCapabilityControls();
    const scope = $('rw-scope-project');
    if (scope) scope.textContent = VCS.workspace?.projectLabels?.().get(State.projectId) ||
      State.projectName || State.projectId || '—';
    const project = $('rw-project-name');
    if (project) project.textContent = State.projectName
      ? `${State.projectName} · ${State.projectId}` : '当前项目无法解析。';
  }

  function renderSpec() {
    renderPresets(); syncSimpleControls(); renderOutline(); renderFormats();
    const preset = $('rw-meta-preset');
    if (preset) {
      const records = catalogRecord(plain(State.catalog).presets);
      const record = records.find(item => String(item.id || '') === String(State.spec && State.spec.preset_id || ''));
      preset.textContent = record ? labelOf(record, record.id) : safeText(State.spec && State.spec.preset_id);
    }
  }

  function stateTone(kind, value) {
    const text = String(value || '').toLowerCase();
    if (kind === 'artifact') {
      if (['generated', 'ready', 'complete', 'current', 'succeeded'].includes(text)) return 'ok';
      if (['failed', 'missing'].includes(text)) return 'bad';
      if (['stale', 'generated_unrecorded', 'pending'].includes(text)) return 'warn';
    }
    if (kind === 'science') {
      if (['verified', 'reviewed', 'final', 'human_scientific_reviewed'].includes(text)) return 'ok';
      if (['blocked'].includes(text)) return 'bad';
      if (['diagnostic', 'draft', 'machine_checked'].includes(text)) return 'warn';
    }
    if (kind === 'gate') {
      if (['eligible', 'verified', 'pass', 'passed'].includes(text)) return 'ok';
      if (['blocked', 'failed', 'fail'].includes(text)) return 'bad';
      if (['pending', 'unknown'].includes(text)) return 'warn';
    }
    return '';
  }

  function renderTopStatus(source) {
    const value = plain(source || State.preview || State.bootstrap);
    const status = plain(value.status);
    const records = {
      artifact: value.artifact_status || status.artifact_status || 'pending',
      science: value.scientific_qualification || value.scientific_status ||
        status.scientific_qualification || status.scientific_status || 'unknown',
      gate: value.publication_gate_status || status.publication_gate_status || 'unknown',
    };
    Object.entries(records).forEach(([kind, raw]) => {
      const item = document.querySelector(`[data-rw-state="${kind}"]`);
      if (!item) return;
      const label = item.querySelector('i'); if (label) label.textContent = safeText(raw, '未知');
      item.className = `rw-state ${stateTone(kind, raw)}`.trim();
    });
    const snapshot = $('rw-meta-snapshot');
    const preview = State.preview;
    const publicSnapshot = plain(preview && preview.public_snapshot);
    if (snapshot) snapshot.textContent = safeText(publicSnapshot.created_at_utc ||
      publicSnapshot.snapshot_at || publicSnapshotId(preview));
    const revision = $('rw-meta-revision');
    const rawRevision = revisionNumber(value.revision != null ? value.revision : value.base_revision);
    if (revision) revision.textContent = rawRevision == null ? '尚未发布' : `Rev. ${rawRevision}`;
    const model = $('rw-meta-model');
    const hash = String(value.report_model_sha256 || '');
    if (model) { model.textContent = hash ? hash.slice(0, 16) + '…' : '—'; model.title = hash; }
  }

  function gateMessages(value, key) {
    const raw = value && value[key];
    if (Array.isArray(raw)) return raw.map(item => typeof item === 'string' ? item :
      (item && (item.message || item.reason || item.code)) || JSON.stringify(item));
    return [];
  }

  function validationChecks(validation) {
    const value = plain(validation);
    const rows = value.checks || value.results || value.items || [];
    return Array.isArray(rows) ? rows : [];
  }

  function renderValidation(preview) {
    const box = $('rw-validation-summary'); if (!box) return;
    const validation = plain(preview && preview.validation);
    const blocking = gateMessages(preview, 'blocking');
    const warnings = gateMessages(preview, 'warnings');
    const checks = validationChecks(validation);
    box.innerHTML = '';
    if (!Object.keys(validation).length && !blocking.length && !warnings.length) {
      box.textContent = '服务端没有返回可核对的 ValidationResult；发布保持阻止。';
      return;
    }
    const summary = document.createElement('div'); summary.className = 'rw-gate-item';
    const heading = document.createElement('b'); heading.textContent = '验证结果';
    const detail = document.createElement('span');
    detail.textContent = safeText(validation.status || validation.verdict ||
      preview.publication_gate_status, '未知');
    summary.append(heading, detail); box.appendChild(summary);
    blocking.forEach(message => {
      const item = document.createElement('div'); item.className = 'rw-gate-item blocked';
      item.innerHTML = `<b>阻断</b><span>${VCS.esc(message)}</span>`; box.appendChild(item);
    });
    warnings.forEach(message => {
      const item = document.createElement('div'); item.className = 'rw-gate-item warning';
      item.innerHTML = `<b>提示</b><span>${VCS.esc(message)}</span>`; box.appendChild(item);
    });
    checks.slice(0, 20).forEach(check => {
      const row = plain(check); const item = document.createElement('div');
      const rawStatus = String(row.status || row.result || 'unknown').toLowerCase();
      item.className = 'rw-gate-item' + (['blocked', 'failed', 'fail'].includes(rawStatus)
        ? ' blocked' : ['warning', 'limited', 'unknown'].includes(rawStatus) ? ' warning' : '');
      const title = document.createElement('b'); title.textContent = safeText(row.label || row.code || row.id, '检查项');
      const description = document.createElement('span');
      description.textContent = safeText(row.message || row.reason || rawStatus);
      item.append(title, description); box.appendChild(item);
    });
  }

  function evidenceValue(value) {
    if (value === null || value === undefined || value === '') return '—';
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      return String(value);
    }
    try {
      const text = JSON.stringify(value);
      return text.length > 800 ? text.slice(0, 797) + '…' : text;
    } catch (_) { return '—'; }
  }

  function evidenceGroup(title, entries) {
    const section = document.createElement('section'); section.className = 'rw-evidence-group';
    const heading = document.createElement('h3'); heading.textContent = title; section.appendChild(heading);
    const dl = document.createElement('dl');
    entries.forEach(([label, value]) => {
      const dt = document.createElement('dt'); dt.textContent = label;
      const dd = document.createElement('dd'); dd.textContent = evidenceValue(value);
      dl.append(dt, dd);
    });
    section.appendChild(dl); return section;
  }

  function evidenceList(title, values, tone) {
    if (!values.length) return null;
    const section = document.createElement('section'); section.className = 'rw-evidence-group';
    const heading = document.createElement('h3'); heading.textContent = title; section.appendChild(heading);
    const list = document.createElement('ul'); list.className = `rw-evidence-list ${tone || ''}`.trim();
    values.forEach(value => { const li = document.createElement('li'); li.textContent = String(value); list.appendChild(li); });
    section.appendChild(list); return section;
  }

  function renderEvidence(preview) {
    const box = $('rw-evidence-body'); if (!box) return;
    box.innerHTML = '';
    if (!preview) {
      box.innerHTML = '<div class="rw-evidence-empty"><b>尚无可检查证据</b><span>预览完成后在这里核对公式、来源与哈希。</span></div>';
      return;
    }
    const snapshot = plain(preview.public_snapshot);
    const validation = plain(preview.validation);
    const refs = plain(preview.contract_refs);
    box.appendChild(evidenceGroup('冻结快照', [
      ['快照 ID', publicSnapshotId(preview)],
      ['项目 ID', preview.project_id],
      ['冻结时间', snapshot.created_at_utc || snapshot.snapshot_at],
      ['输入指纹', snapshot.input_fingerprint],
      ['解析范围', snapshot.resolved_scope || snapshot.scope],
    ]));
    box.appendChild(evidenceGroup('验证与合同', [
      ['Validation schema', validation.schema],
      ['Validation hash', validation.semantic_sha256 || validation.sha256],
      ['Report model hash', preview.report_model_sha256],
      ['ReportSpec', refs.report_spec || refs.spec],
      ['ReportSnapshot', refs.report_snapshot || refs.snapshot],
      ['ValidationResult', refs.validation_result || refs.validation],
      ['Operation ID', preview.operation_id],
    ]));
    const blocked = evidenceList('阻断项', gateMessages(preview, 'blocking'), 'blocked');
    const warnings = evidenceList('限制与提示', gateMessages(preview, 'warnings'), 'warning');
    if (blocked) box.appendChild(blocked); if (warnings) box.appendChild(warnings);
  }

  function sectionRecords() {
    const catalog = plain(State.catalog);
    const byId = Object.fromEntries(catalogRecord(catalog.sections).map(item => [item.id, item]));
    return (Array.isArray(State.spec && State.spec.outline) ? State.spec.outline : [])
      .map(id => byId[id] || { id, label_zh: id });
  }

  function renderSectionNav() {
    const nav = $('rw-section-nav'); if (!nav) return; nav.innerHTML = '';
    sectionRecords().forEach(record => {
      const item = document.createElement('li');
      item.textContent = labelOf(record, record.id); nav.appendChild(item);
    });
  }

  function renderPreview(preview) {
    const frame = $('rw-preview-frame'); const empty = $('rw-preview-empty');
    if (!frame || !empty) return;
    if (!preview || typeof preview.html !== 'string' || !preview.html.trim()) {
      frame.hidden = true; frame.removeAttribute('srcdoc'); empty.hidden = false;
    } else {
      // The report document runs with an opaque origin and no scripts/forms/popups.
      frame.setAttribute('sandbox', '');
      frame.srcdoc = preview.html; frame.hidden = false; empty.hidden = true;
    }
    const binding = $('rw-preview-binding');
    if (binding) binding.textContent = preview
      ? `preview ${String(preview.preview_id || '').slice(0, 12)} · base Rev. ${preview.base_revision == null ? '—' : preview.base_revision}`
      : '未绑定';
    renderSectionNav(); renderEvidence(preview); renderValidation(preview); renderTopStatus(preview);
  }

  function formatState(format, label, tone = '') {
    State.formatStates[format] = { label: String(label || ''), tone: String(tone || '') };
  }

  function renderFormatStates() {
    FORMAT_ORDER.forEach(format => {
      if (State.formatStates[format]) return;
      const capability = State.capabilities[format];
      if (!capability || capability.available !== true) {
        formatState(format, capability && capability.reason || '能力未确认', 'bad');
      } else if (State.preview && format === 'html') formatState(format, '预览完成', 'ok');
      else formatState(format, '未请求');
    });
    ['model_json', 'validation_json'].forEach(format => {
      if (!State.formatStates[format]) formatState(format, State.preview ? '预览已绑定' : '等待预览', State.preview ? 'ok' : '');
    });
    if (!State.formatStates.manifest) formatState('manifest', State.lastPublish ? '已登记' : '等待发布', State.lastPublish ? 'ok' : '');
    document.querySelectorAll('#rw-format-status [data-format]').forEach(item => {
      const record = State.formatStates[item.dataset.format] || { label: '未请求', tone: '' };
      item.className = record.tone;
      const text = item.querySelector('span'); if (text) text.textContent = record.label;
    });
  }

  function applyServerFormatStates(records) {
    const formats = plain(records);
    const toneByState = {
      ready_to_generate: '', not_requested: '', unavailable: 'bad',
      queued: 'busy', rendering: 'busy', generated: 'ok', complete: 'ok', failed: 'bad',
    };
    const labelByState = {
      ready_to_generate: '等待发布', not_requested: '未请求', unavailable: '不可用',
      queued: '排队中', rendering: '生成中', generated: '完成', complete: '完成', failed: '失败',
    };
    Object.entries(formats).forEach(([rawFormat, raw]) => {
      const format = rawFormat === 'model' ? 'model_json'
        : rawFormat === 'validation' ? 'validation_json' : rawFormat;
      if (!['html', 'docx', 'pdf', 'model_json', 'validation_json', 'manifest'].includes(format)) return;
      const record = plain(raw); const state = String(record.state || record.status || '');
      const label = labelByState[state] || state || (record.available === false ? '不可用' : '状态未知');
      const reason = String(record.reason || '');
      formatState(format, reason && (state === 'unavailable' || state === 'failed')
        ? `${label}：${reason}` : label, toneByState[state] || (record.available === false ? 'bad' : ''));
    });
  }

  // Filtering only changes visibility. The selectors and verification calls always
  // use the full, project-bound history, including a baseline hidden by a query.
  const historyView = { projectId: '', items: [], tools: null };

  function historyElement(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function historyStates() {
    return {
      current: tr('report.history.current', '记录当前有效', 'Current record'),
      stale: tr('report.history.stale', '记录已过期', 'Stale record'),
      unrecorded: tr('report.history.unrecorded', '已生成，未登记', 'Generated, unrecorded'),
      unavailable: tr('report.history.unavailable', '记录不可用', 'Unavailable record'),
    };
  }

  function filterHistory() {
    const tools = historyView.tools; if (!tools || tools.bar.hidden) return;
    const { search, status, count, reset, noMatches } = tools;
    const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let visible = 0;
    const numbers = terms.filter(term => /^#\d+$/.test(term)).map(term => Number(term.slice(1)));
    const words = terms.filter(term => !/^#\d+$/.test(term));
    historyView.items.forEach(({ row, card, text, state }) => {
      card.hidden = !!(status.value && state !== status.value) ||
        !numbers.every(number => revisionNumber(row) === number) ||
        !words.every(term => text.includes(term));
      if (!card.hidden) visible += 1;
    });
    reset.disabled = !search.value && !status.value;
    noMatches.hidden = visible > 0;
    count.textContent = tr('report.history.matches', '显示 {shown} / {total} 条',
      '{shown} of {total} shown', { shown: visible, total: historyView.items.length });
  }

  function resetHistoryFilters() {
    const { search, status } = historyView.tools;
    search.value = ''; status.value = ''; filterHistory();
  }

  function renderHistoryTools(box, labels) {
    if (!box.parentElement) return;
    if (!historyView.tools) {
      const bar = historyElement('div', 'rw-history-tools');
      const search = historyElement('input', 'ipt');
      search.type = 'search'; search.id = 'rw-history-search';
      search.autocomplete = 'off'; search.spellcheck = false;
      const status = historyElement('select', 'ipt'); status.id = 'rw-history-status';
      const reset = historyElement('button', 'btn quiet');
      reset.type = 'button'; reset.id = 'rw-history-reset';
      const count = historyElement('span', 'rw-history-count'); count.id = 'rw-history-count';
      const baseline = historyElement('span', 'rw-history-baseline'); baseline.id = 'rw-history-baseline';
      const inspect = historyElement('button', 'btn quiet');
      inspect.id = 'rw-history-inspect'; inspect.type = 'button';
      inspect.setAttribute('aria-controls', 'rw-insights');
      inspect.addEventListener('click', focusInsights);
      count.setAttribute('role', 'status'); baseline.setAttribute('role', 'status');
      [search, status].forEach(input => input.setAttribute('aria-controls', box.id));
      search.addEventListener('input', filterHistory);
      status.addEventListener('change', filterHistory);
      reset.addEventListener('click', () => {
        resetHistoryFilters(); search.focus();
      });
      bar.append(search, status, reset, count, baseline, inspect);
      box.before(bar);
      historyView.tools = { bar, search, status, reset, count, baseline, inspect };
    }
    const { bar, search, status, reset } = historyView.tools;
    const projectChanged = historyView.projectId !== State.projectId;
    historyView.projectId = State.projectId;
    if (projectChanged) { search.value = ''; status.value = ''; }
    bar.hidden = State.historyStatus !== 'ready' || !State.history.length;
    // Announce a short match count instead of reading the entire list after each keystroke.
    box.setAttribute('aria-live', bar.hidden ? 'polite' : 'off');
    if (bar.hidden) return;
    search.placeholder = tr('report.history.search', '搜索修订号（如 #12）、预设、ID、日期或哈希',
      'Search by #12, preset, ID, date or hash');
    search.setAttribute('aria-label', search.placeholder);
    status.setAttribute('aria-label', tr('report.history.filter', '冻结记录状态', 'Frozen record status'));
    const previous = status.value;
    status.innerHTML = '';
    const all = tr('report.history.all', '全部记录', 'All records');
    Object.entries({ '': all, ...labels }).forEach(([value, label]) => {
      const option = document.createElement('option');
      option.value = value; option.textContent = label; status.appendChild(option);
    });
    status.value = previous;
    reset.textContent = tr('report.history.reset', '清除筛选', 'Clear filters');
    historyView.tools.inspect.textContent = tr('report.history.inspect', '前往版本检查', 'Go to revision checks');
    historyView.tools.noMatches = historyElement('div', 'rw-history-empty',
      tr('report.history.no_matches', '没有匹配的修订记录。请调整搜索词或清除筛选。',
        'No matching revisions. Change your search or clear the filters.'));
    box.appendChild(historyView.tools.noMatches);
  }

  function historyCard(row, labels) {
    const card = historyElement('article', 'rw-history-item');
    const id = insightRevision(row); const state = revisionState(row);
    card.dataset.revisionId = id; card.dataset.recordState = state;
    const header = document.createElement('header');
    const title = historyElement('b', '', revisionTitle(row));
    const date = row.created_at_utc || row.created_at || row.timestamp;
    const time = historyElement('time', '', safeText(date,
      tr('report.history.no_date', '时间未知', 'Unknown date')));
    header.append(title, time);
    const evidence = historyElement('div', 'rw-history-evidence');
    const science = [row.scientific_status, row.scientific_qualification].filter(Boolean).join(' · ');
    const qualification = historyElement('span', 'rw-history-science', science ||
      tr('report.insights.unknown_scientific_status', '未知科学状态', 'Unknown scientific status'));
    if (science) qualification.setAttribute('data-i18n-raw', '');
    evidence.append(historyElement('span', 'rw-history-state', labels[state]), qualification);
    const details = historyElement('details', 'rw-history-details');
    const digest = safeText(row.manifest_sha256, '');
    details.appendChild(historyElement('summary', '', digest
      ? tr('report.history.manifest', '清单哈希 · {hash}…', 'Manifest · {hash}…', { hash: digest.slice(0, 12) })
      : tr('report.insights.missing_manifest_hash', '无 manifest 哈希', 'No manifest hash')));
    const fields = { report_id: row.report_id, revision_id: id, manifest_sha256: digest,
      report_model_sha256: row.report_model_sha256 || row.model_sha256,
      artifact_status: row.artifact_status, recovery_state: row.recovery_state, error: row.error };
    Object.entries(fields).forEach(([key, value]) => {
      if (value) details.appendChild(historyElement('code', '', `${key} = ${value}`));
    });
    evidence.appendChild(details);
    const actions = historyElement('div', 'rw-history-actions');
    const baseline = historyElement('button', 'btn quiet',
      tr('report.history.set_baseline', '设为基准', 'Set baseline'));
    const compare = historyElement('button', 'btn',
      tr('report.history.compare', '与基准比较', 'Compare to baseline'));
    baseline.type = compare.type = 'button';
    baseline.dataset.historyAction = 'baseline'; compare.dataset.historyAction = 'compare';
    [baseline, compare].forEach(button => {
      button.setAttribute('aria-label', `${button.textContent} · ${title.textContent} · ${id}`);
      button.addEventListener('click', () => {
        if (button.disabled || !sameProject(State.projectId) || !State.history.includes(row)) return;
        const select = button === baseline ? $('rw-diff-left') : $('rw-diff-right');
        if (select.value !== id) { select.value = id; changeInsightSelection(select.id); }
        if (button === compare) compareSelectedRevisions();
      });
    });
    compare.setAttribute('aria-describedby', 'rw-history-baseline');
    actions.append(baseline, compare);
    card.append(header, evidence, actions);
    const text = [title.textContent, date, id, row.report_id, row.spec_id, row.spec_sha256,
      science, row.artifact_status, row.recovery_state, digest, row.report_model_sha256, row.model_sha256]
      .join(' ').toLowerCase();
    historyView.items.push({ row, card, state, text, baseline, compare });
    return card;
  }

  function renderHistory() {
    const box = $('rw-history-list'); if (!box) return;
    if (historyView.source !== State.history) {
      historyView.source = State.history;
      clearInsights(); State.insightStatus = 'empty';
    }
    box.innerHTML = ''; historyView.items = [];
    const labels = historyStates();
    renderHistoryTools(box, labels);
    if (State.historyStatus === 'loading') {
      box.appendChild(historyElement('div', 'rw-history-empty',
        tr('report.history.loading', '正在读取版本历史…', 'Loading revision history…')));
    } else if (State.historyStatus === 'unavailable') {
      const unavailable = historyElement('div', 'rw-history-empty unavailable',
        tr('report.history.failed', '版本历史暂时不可用；不能据此判断当前项目没有 revision。',
          'History is unavailable. The project may still have registered revisions.'));
      if (State.historyError) unavailable.title = State.historyError;
      box.appendChild(unavailable);
    } else if (!State.history.length) {
      box.appendChild(historyElement('div', 'rw-history-empty',
        tr('report.history.empty', '当前项目还没有已登记的报告 revision。',
          'This project has no registered report revisions.')));
    } else {
      const wantedRevision = String(State.routeQuery.revision || '');
      const queriedSpec = safeId(State.routeQuery.spec);
      const publishedRevision = plain(State.lastPublish && State.lastPublish.revision);
      const boundReportId = safeId(publishedRevision.report_id ||
        State.lastPublish && State.lastPublish.report_id ||
        State.preview && State.preview.report_id || State.bootstrap && State.bootstrap.report_id);
      const activeSpec = queriedSpec || String(State.spec && State.spec.preset_id || '');
      const highlightCandidates = State.history.filter(raw => {
        const row = plain(raw); const revision = row.sequence != null ? row.sequence
          : row.revision != null ? revisionNumber(row.revision) : row.number;
        if (!wantedRevision || String(revision) !== wantedRevision) return false;
        if (boundReportId) return String(row.report_id || '') === boundReportId;
        if (!activeSpec) return false;
        return [row.report_id, row.spec_id, row.spec_sha256, row.preset_id]
          .some(value => String(value || '') === activeSpec);
      });
      const highlightedRevisionId = highlightCandidates.length === 1
        ? String(highlightCandidates[0].revision_id ||
          `${highlightCandidates[0].report_id || ''}:${highlightCandidates[0].sequence || ''}`)
        : '';
      State.history.forEach(row => {
        const card = historyCard(row, labels);
        const revisionIdentity = String(row.revision_id || `${row.report_id || ''}:${row.sequence || ''}`);
        if (highlightedRevisionId && revisionIdentity === highlightedRevisionId) {
          card.setAttribute('aria-current', 'true');
        }
        if (row.report_id) card.setAttribute('data-report-id', String(row.report_id));
        if (row.preset_id) card.setAttribute('data-spec-id', String(row.preset_id));
        box.appendChild(card);
      });
      filterHistory();
    }
    renderInsightOptions(labels);
    renderInsightControls(); renderArchiveControls();
  }

  function insightRevision(row) {
    const id = plain(row).revision_id;
    return typeof id === 'string' && CAPSULE_TOKEN_RE.test(id) ? id : '';
  }

  function revisionTitle(row) {
    const revision = revisionNumber(row) ?? revisionNumber(row.number) ?? '?';
    return [`Rev. ${revision}`, row.preset_id || row.report_id].filter(Boolean).join(' · ');
  }

  function insightRevisionLabel(row) {
    const scientific = safeText(row.scientific_qualification || row.scientific_status,
      tr('report.insights.unknown_scientific_status', '未知科学状态', 'Unknown scientific status'));
    const hash = String(row.manifest_sha256 || '').slice(0, 12) ||
      tr('report.insights.missing_manifest_hash', '无 manifest 哈希', 'No manifest hash');
    return `${revisionTitle(row)} · ${scientific} · ${hash}`;
  }

  function setInsightState(status, message) {
    const allowed = new Set(['loading', 'empty', 'unavailable', 'stale', 'blocked', 'ready']);
    State.insightStatus = allowed.has(status) ? status : 'unavailable';
    const badge = $('rw-insights-state');
    if (badge) {
      badge.dataset.state = State.insightStatus;
      badge.textContent = VCS.t(`report.insights.state.${State.insightStatus}`, {}, State.insightStatus);
    }
    const note = $('rw-insights-note');
    if (note && message !== undefined) {
      // The static empty-state key must not replace a live response on language change.
      note.removeAttribute('data-i18n');
      note.textContent = String(message || '');
    }
  }

  function publishInsightOperation(id, kind, label, status, error = '', route = 'publish-versions') {
    if (!VCS.operations || typeof VCS.operations.publish !== 'function') return;
    VCS.operations.publish({ id, kind, label, status, count: 1, error, route });
  }

  function insightResponseError(result, fallback) {
    const error = new Error(result && result.error || fallback);
    const status = String(result && result.status || 'unavailable');
    error.insightStatus = ['unavailable', 'stale', 'blocked'].includes(status)
      ? status : 'unavailable';
    return error;
  }

  function selectedInsightRow(selectId) {
    const select = $(selectId);
    const revisionId = String(select && select.value || '');
    return revisionId && State.history.find(row => insightRevision(row) === revisionId) || null;
  }

  function revisionState(row) {
    const record = plain(row);
    if (record.current === true && record.artifact_status !== 'stale' && insightRevision(record)) {
      if (record.artifact_status === 'ready') return 'current';
      if (record.artifact_status === 'generated_unrecorded') return 'unrecorded';
    }
    return record.artifact_status === 'stale' ? 'stale' : 'unavailable';
  }

  function revisionIsUsable(row) {
    // A frozen bundle can pass its audit while its publication marker is pending.
    // Only the service can revalidate it for a specific operation.
    return ['current', 'unrecorded'].includes(revisionState(row));
  }

  function clearInsights({ diff = true, graph = true } = {}) {
    if (diff) {
      State.insightDiff = null;
      const box = $('rw-diff-result'); if (box) box.textContent = '';
    }
    if (graph) {
      State.insightGraph = null;
      const box = $('rw-graph-result'); if (box) box.textContent = '';
    }
    const results = $('rw-insights-results');
    if (results) results.hidden = !State.insightDiff && !State.insightGraph;
  }

  function changeInsightSelection(id) {
    const rightChanged = id === 'rw-diff-right';
    clearInsights({ graph: rightChanged });
    State.insightStatus = 'empty';
    renderInsightControls();
  }

  function renderInsightOptions(labels) {
    const left = $('rw-diff-left'); const right = $('rw-diff-right');
    if (!left || !right) return;
    const previousLeft = left.value; const previousRight = right.value;
    [left, right].forEach(select => { select.innerHTML = ''; });
    const rows = State.history.filter(row => insightRevision(row));
    rows.forEach(row => {
      const label = `${labels[revisionState(row)]} · ${insightRevisionLabel(row)}`;
      [left, right].forEach(select => {
        const option = document.createElement('option');
        option.value = insightRevision(row); option.textContent = label;
        select.appendChild(option);
      });
    });
    const eligible = rows.filter(revisionIsUsable);
    const target = rows.find(row => insightRevision(row) === previousRight) || eligible[0] || rows[0];
    const others = eligible.filter(row => row !== target);
    const baseline = rows.find(row => insightRevision(row) === previousLeft) ||
      others.find(row => row.report_id === target.report_id) || others[0] || target;
    left.value = insightRevision(baseline);
    right.value = insightRevision(target);
  }

  function syncHistoryActions(left, right, locked) {
    const compare = $('rw-compare-revision');
    if (compare) {
      compare.disabled = locked || !revisionIsUsable(left) || !revisionIsUsable(right) || left === right;
      compare.textContent = tr('report.history.compare_selected', '比较所选版本', 'Compare selected revisions');
      compare.title = tr('report.insights.compare_title', '选择两个 revision 并重新校验科学差异',
        'Select two revisions and revalidate their scientific differences');
    }
    if (!historyView.tools) return;
    const { baseline } = historyView.tools;
    baseline.textContent = revisionIsUsable(left)
      ? tr('report.history.baseline', '基准 · {revision}', 'Baseline · {revision}',
        { revision: insightRevisionLabel(left) })
      : tr('report.history.pick_baseline', '请选一条可重新校验的记录作为基准。',
        'Select a record that can be revalidated as the baseline.');
    historyView.items.forEach(item => {
      const selected = item.row === left && revisionIsUsable(left);
      item.baseline.setAttribute('aria-pressed', String(selected));
      item.baseline.disabled = locked || !revisionIsUsable(item.row);
      item.compare.disabled = item.baseline.disabled || !revisionIsUsable(left) || selected;
    });
  }

  function renderInsightControls() {
    const left = $('rw-diff-left'); const right = $('rw-diff-right');
    if (!left || !right) return;
    const locked = State.historyStatus !== 'ready' || State.insightBusy;
    const leftRow = selectedInsightRow('rw-diff-left');
    const rightRow = selectedInsightRow('rw-diff-right');
    left.title = leftRow ? [insightRevision(leftRow), leftRow.manifest_sha256].filter(Boolean).join(' · ') : '';
    right.title = rightRow ? [insightRevision(rightRow), rightRow.manifest_sha256].filter(Boolean).join(' · ') : '';
    left.disabled = right.disabled = locked || !State.history.some(row => insightRevision(row));
    syncHistoryActions(leftRow, rightRow, locked);
    const compare = $('rw-load-diff'); const graph = $('rw-load-graph'); const capsule = $('rw-export-capsule');
    if (compare) compare.disabled = locked || !revisionIsUsable(leftRow) || !revisionIsUsable(rightRow) ||
      leftRow === rightRow;
    if (graph) graph.disabled = locked || !revisionIsUsable(rightRow);
    if (capsule) capsule.disabled = locked || !revisionIsUsable(rightRow);
    if (State.insightBusy || State.historyStatus === 'loading') {
      setInsightState('loading', VCS.t('report.insights.loading', {}, '正在重新校验冻结 revision…'));
    } else if (State.historyStatus !== 'ready') {
      setInsightState('unavailable', State.historyError ||
        VCS.t('report.insights.unavailable', {}, '版本历史不可用；不能推断为没有 revision。'));
    } else if (!State.history.length) {
      setInsightState('empty', VCS.t('report.insights.empty', {}, '至少需要一个已登记 revision；科学差异需要两个。'));
    } else if (State.insightStatus !== 'empty' && State.insightStatus !== 'loading') {
      // Preserve the service response. A graph only binds the right revision.
      setInsightState(State.insightStatus);
      return;
    } else if ([leftRow, rightRow].some(row => revisionState(row) === 'unavailable')) {
      setInsightState('unavailable', tr('report.history.cannot_compare',
        '所选记录不可用，无法比较。', 'A selected record is unavailable for comparison.'));
    } else if (!revisionIsUsable(leftRow) || !revisionIsUsable(rightRow)) {
      setInsightState('stale', VCS.t('report.insights.stale', {}, '所选 revision 已过期或校验失败，检查功能保持阻止。'));
    } else {
      setInsightState('ready', leftRow === rightRow
        ? tr('report.history.choose_two', '请选择两个不同的修订版本进行比较。', 'Select two different revisions to compare.')
        : VCS.t('report.insights.ready', {}, '所选 revision 可重新校验。'));
    }
  }

  function focusInsights() {
    const panel = $('rw-insights'); const heading = $('rw-insights-heading');
    if (heading) { heading.tabIndex = -1; heading.focus({ preventScroll: true }); }
    if (panel) panel.scrollIntoView({ block: 'start' });
  }

  function compareSelectedRevisions() {
    focusInsights();
    return loadScientificDiff();
  }

  function insightResultList(container, rows, emptyText) {
    container.innerHTML = '';
    if (!rows.length) {
      const empty = document.createElement('p'); empty.className = 'rw-insight-empty';
      empty.textContent = emptyText; container.appendChild(empty); return;
    }
    const list = document.createElement('ul'); list.className = 'rw-insight-list';
    rows.forEach(row => {
      const item = document.createElement('li');
      const title = document.createElement(row.route ? 'button' : 'b');
      title.textContent = String(row.title || row.key || row.id || 'item');
      if (row.route) {
        title.type = 'button'; title.className = 'btn quiet rw-insight-link';
        title.dataset.insightRoute = String(row.route);
        title.dataset.insightNode = String(row.nodeId || '');
      }
      const detail = document.createElement('code'); detail.textContent = String(row.detail || '');
      item.append(title, detail); list.appendChild(item);
    });
    container.appendChild(list);
  }

  function renderScientificDiff(result) {
    const box = $('rw-diff-result'); if (!box) return;
    const rows = [];
    if (result.scope && result.scope.changed) rows.push({ title: 'ReportSpec scope', detail: 'changed' });
    (result.hashes || []).forEach(item => rows.push({ title: `hash · ${item.key}`, detail: `${safeText(item.left)} → ${safeText(item.right)}` }));
    (result.numeric_values || []).forEach(item => rows.push({ title: `numeric · ${item.key}`, detail: `${safeText(item.left)} → ${safeText(item.right)}` }));
    (result.method_matrix || []).forEach(item => rows.push({ title: `method · ${item.key}`, detail: `${safeText(item.left)} → ${safeText(item.right)}` }));
    (result.figures || []).forEach(item => rows.push({ title: `figure · ${item.key}`, detail: 'metadata/hash changed' }));
    Object.entries(plain(result.validation)).forEach(([key, value]) => {
      if (value && value.changed) rows.push({ title: `validation · ${key}`, detail: 'changed' });
    });
    Object.entries(plain(result.scientific)).forEach(([key, value]) => {
      if (value && value.changed) rows.push({ title: `scientific · ${key}`, detail: `${safeText(value.left)} → ${safeText(value.right)}` });
    });
    insightResultList(box, rows, VCS.t('report.insights.diff_none', {}, '未发现科学内容或文件哈希差异。'));
  }

  function renderEvidenceGraph(result) {
    const box = $('rw-graph-result'); if (!box) return;
    const nodes = Array.isArray(result.nodes) ? result.nodes : [];
    const edges = Array.isArray(result.edges) ? result.edges : [];
    const missing = Array.isArray(result.missing_links) ? result.missing_links : [];
    const rows = nodes.map(node => ({
      title: `${safeText(node.type, 'node')} · ${safeText(node.label, node.id)}`,
      detail: `${edges.filter(edge => edge.source === node.id || edge.target === node.id).length} links`,
      route: safeText(node.route), nodeId: safeText(node.id),
    }));
    missing.forEach(link => rows.push({
      title: `missing · ${safeText(link.expected)}`,
      detail: safeText(link.reason, 'unresolved frozen link'),
    }));
    insightResultList(box, rows, VCS.t('report.insights.graph_empty', {}, '冻结 revision 中没有可显示的节点。'));
  }

  function matchesRevision(binding, row, projectId) {
    return binding && binding.project_id === projectId &&
      !!row.report_id && binding.report_id === row.report_id &&
      binding.revision_id === insightRevision(row) &&
      Number.isSafeInteger(row.sequence) && binding.sequence === row.sequence &&
      SHA256_RE.test(row.manifest_sha256) && binding.manifest_sha256 === row.manifest_sha256;
  }

  async function loadRevisionInsight(kind) {
    const diff = kind === 'diff';
    const left = selectedInsightRow('rw-diff-left'); const right = selectedInsightRow('rw-diff-right');
    const projectId = State.projectId; const generation = State.bootstrapGeneration;
    if (State.insightBusy || State.historyStatus !== 'ready' || !sameProject(projectId) ||
        !revisionIsUsable(right) || (diff && (!revisionIsUsable(left) || left === right))) return false;
    const current = () => generation === State.bootstrapGeneration && projectId === State.projectId &&
      sameProject(projectId) && right === selectedInsightRow('rw-diff-right') &&
      (!diff || left === selectedInsightRow('rw-diff-left'));
    const operationId = `report-${kind}-${Date.now()}`;
    const publish = (status, error) => publishInsightOperation(operationId,
      diff ? 'report-scientific-diff' : 'report-evidence-graph',
      diff ? 'Report revision scientific diff' : 'Report evidence graph', status, error);
    publish('running');
    clearInsights({ diff, graph: !diff });
    State.insightBusy = true; renderInsightControls();
    try {
      const result = diff
        ? await VCS.call('report_revision_scientific_diff', projectId, insightRevision(left), insightRevision(right))
        : await VCS.call('report_evidence_graph', projectId, insightRevision(right));
      if (!current()) { publish('cancelled'); return false; }
      if (!result || result.ok !== true || result.error) {
        throw insightResponseError(result, tr('report.history.check_failed',
          '无法重新校验所选记录。', 'Could not revalidate the selected records.'));
      }
      const bound = diff
        ? result.schema === 'vcstudio.report-scientific-diff/v1' && result.status === 'ready' &&
          typeof result.changed === 'boolean' && matchesRevision(result.left, left, projectId) &&
          matchesRevision(result.right, right, projectId)
        : result.schema === 'vcstudio.report-evidence-graph/v1' && ['ready', 'blocked'].includes(result.status) &&
          matchesRevision(result.revision, right, projectId);
      if (!bound || result.project_id !== projectId) {
        throw insightResponseError(null, tr('report.history.binding_changed',
          '无法核对项目或修订绑定，已丢弃检查结果。', 'Could not verify the project or revision. Result discarded.'));
      }
      if (diff) {
        renderScientificDiff(result); State.insightDiff = result;
        setInsightState('ready', result.changed
          ? VCS.t('report.insights.diff_changed', {}, '已发现内容或哈希差异。')
          : VCS.t('report.insights.diff_unchanged', {}, '两版冻结科学内容一致。'));
      } else {
        renderEvidenceGraph(result); State.insightGraph = result;
        setInsightState(result.status === 'blocked' ? 'blocked' : 'ready', result.status === 'blocked'
          ? VCS.t('report.insights.graph_blocked', { count: (result.missing_links || []).length }, '证据图存在 {count} 个缺失链接。')
          : VCS.t('report.insights.graph_ready', {}, '证据关系已从冻结记录重建。'));
      }
      const results = $('rw-insights-results'); if (results) results.hidden = false;
      publish('succeeded'); return true;
    } catch (error) {
      if (!current()) { publish('cancelled'); return false; }
      const message = error && error.message || String(error);
      setInsightState(error && error.insightStatus || 'unavailable', message);
      publish('failed', message); return false;
    } finally {
      if (generation === State.bootstrapGeneration) {
        State.insightBusy = false; renderInsightControls();
      }
    }
  }

  function loadScientificDiff() { return loadRevisionInsight('diff'); }
  function loadEvidenceGraph() { return loadRevisionInsight('graph'); }

  function capsuleToken(value) {
    const text = String(value || '').trim();
    return CAPSULE_TOKEN_RE.test(text) ? text : '';
  }

  function capsuleDisplayName(value) {
    const text = String(value || '').trim();
    return text && text.length <= 160 && !/[\\/\r\n]/.test(text)
      && !/^file:/i.test(text) ? text : 'selected directory';
  }

  function capsuleArchiveName(value) {
    const text = String(value || '').trim();
    return text && text.length <= 180 && text.toLowerCase().endsWith('.zip')
      && text !== '.' && text !== '..' && !/[\\/\r\n]/.test(text)
      && !/^file:/i.test(text) ? text : '';
  }

  function newCapsuleOperationKey() {
    const cryptoApi = window.crypto;
    if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
      return `capsule-operation.${cryptoApi.randomUUID()}`;
    }
    capsuleNonce += 1;
    return `capsule-operation.${Date.now().toString(36)}-${capsuleNonce.toString(36)}`;
  }

  function capsuleNotebookBinding(value) {
    const notebook = plain(value);
    const revision = notebook.ledger_revision;
    const head = notebook.ledger_head_digest == null
      ? null : String(notebook.ledger_head_digest);
    const snapshot = String(notebook.snapshot_sha256 || '');
    if (!Number.isInteger(revision) || revision < 0
        || notebook.integrity_status !== 'current'
        || !SHA256_RE.test(snapshot)
        || (revision === 0 && head !== null)
        || (revision > 0 && !SHA256_RE.test(String(head || '')))) return null;
    return {
      ledgerRevision: revision, ledgerHeadDigest: head,
      snapshotSha256: snapshot, integrityStatus: 'current',
    };
  }

  function capsuleRevisionBinding(value, projectId, revisionId) {
    const revision = plain(value);
    const sequence = revision.sequence;
    if (safeId(revision.project_id) !== projectId
        || capsuleToken(revision.revision_id) !== revisionId
        || !capsuleToken(revision.report_id)
        || !Number.isInteger(sequence) || sequence < 1
        || !SHA256_RE.test(String(revision.manifest_sha256 || ''))) return null;
    return {
      projectId, revisionId, reportId: String(revision.report_id), sequence,
      manifestSha256: String(revision.manifest_sha256),
    };
  }

  function freezeCapsuleReceipt(result, context) {
    if (!result || result.ok !== true
        || !['awaiting_confirmation', 'complete'].includes(String(result.status || ''))
        || safeId(result.project_id) !== context.projectId
        || typeof result.replayed !== 'boolean') return null;
    const revision = capsuleRevisionBinding(
      result.revision, context.projectId, context.revisionId);
    const notebook = capsuleNotebookBinding(result.notebook);
    const archive = plain(result.archive);
    const archiveName = capsuleArchiveName(archive.name);
    const receiptId = capsuleToken(result.receipt_id);
    const receiptToken = capsuleToken(result.receipt_token);
    const destinationBinding = String(result.destination_binding_sha256 || '');
    if (!revision || !notebook || !archiveName || !receiptId || !receiptToken
        || !SHA256_RE.test(String(archive.sha256 || ''))
        || !Number.isInteger(archive.size) || archive.size <= 0
        || !Number.isInteger(archive.member_count) || archive.member_count <= 0
        || !SHA256_RE.test(destinationBinding)
        || typeof result.ttl_seconds !== 'number'
        || !Number.isFinite(result.ttl_seconds) || result.ttl_seconds <= 0) return null;
    return Object.freeze({
      receiptId, receiptToken, destinationBinding,
      archiveName, archiveSha256: String(archive.sha256),
      archiveSize: archive.size, memberCount: archive.member_count,
      revision, notebook,
    });
  }

  function capsuleReceiptFingerprint(receipt) {
    if (!receipt) return '';
    return [
      receipt.receiptId, receipt.receiptToken, receipt.destinationBinding,
      receipt.archiveName, receipt.archiveSha256, receipt.archiveSize,
      receipt.memberCount, receipt.revision.projectId,
      receipt.revision.revisionId, receipt.revision.reportId,
      receipt.revision.sequence, receipt.revision.manifestSha256,
      receipt.notebook.ledgerRevision, receipt.notebook.ledgerHeadDigest || '',
      receipt.notebook.snapshotSha256,
    ].join('|');
  }

  function clearCapsuleTransaction() {
    State.capsuleDestinationToken = ''; State.capsuleDestinationName = '';
    State.capsuleProjectId = ''; State.capsuleRevisionId = '';
    State.capsuleOperationKey = ''; State.capsuleReceipt = null;
    State.capsuleReceiptFingerprint = '';
  }

  function beginCapsuleTransaction(projectId, revisionId) {
    const reusable = State.capsuleProjectId === projectId
      && State.capsuleRevisionId === revisionId
      && !!capsuleToken(State.capsuleOperationKey)
      && (!State.capsuleDestinationToken
        || !!capsuleToken(State.capsuleDestinationToken))
      && (!State.capsuleReceipt
        || State.capsuleReceiptFingerprint
          === capsuleReceiptFingerprint(State.capsuleReceipt));
    if (!reusable) {
      clearCapsuleTransaction();
      State.capsuleProjectId = projectId;
      State.capsuleRevisionId = revisionId;
      State.capsuleOperationKey = newCapsuleOperationKey();
    }
    const generation = ++State.capsuleGeneration;
    return {
      generation, projectId, revisionId,
      idempotencyKey: State.capsuleOperationKey,
      destinationToken: State.capsuleDestinationToken,
      receiptFingerprint: State.capsuleReceiptFingerprint,
    };
  }

  function capsuleContextCurrent(context, { receipt = false } = {}) {
    if (!context || context.generation !== State.capsuleGeneration
        || context.projectId !== State.projectId
        || !sameProject(context.projectId)
        || insightRevision(selectedInsightRow('rw-diff-right')) !== context.revisionId
        || context.idempotencyKey !== State.capsuleOperationKey
        || context.destinationToken !== State.capsuleDestinationToken) return false;
    return !receipt || (context.receiptFingerprint
      && context.receiptFingerprint === State.capsuleReceiptFingerprint
      && context.receiptFingerprint === capsuleReceiptFingerprint(State.capsuleReceipt));
  }

  function capsuleResponseError(result, message) {
    const error = new Error(message);
    const status = String(result && result.status || 'blocked');
    error.insightStatus = ['unavailable', 'stale', 'blocked'].includes(status)
      ? status : 'blocked';
    error.capsuleDefinitive = true;
    return error;
  }

  function validatedCapsuleFile(result, context, receipt) {
    const revision = capsuleRevisionBinding(
      result && result.revision, context.projectId, context.revisionId);
    if (!result || result.ok !== true || result.status !== 'ready'
        || safeId(result.project_id) !== context.projectId
        || capsuleToken(result.receipt_id) !== receipt.receiptId
        || typeof result.replayed !== 'boolean'
        || !revision
        || revision.reportId !== receipt.revision.reportId
        || revision.sequence !== receipt.revision.sequence
        || revision.manifestSha256 !== receipt.revision.manifestSha256) return null;
    const notebook = capsuleNotebookBinding(result.notebook);
    const file = plain(result.file);
    const name = capsuleArchiveName(file.name);
    if (!notebook || capsuleReceiptFingerprint({
      ...receipt, notebook,
    }) !== capsuleReceiptFingerprint(receipt)
        || name !== receipt.archiveName
        || String(file.sha256 || '') !== receipt.archiveSha256
        || file.size !== receipt.archiveSize) return null;
    return { name, sha256: receipt.archiveSha256, size: receipt.archiveSize };
  }

  async function exportInsightCapsule() {
    if (State.insightBusy) return false;
    const row = selectedInsightRow('rw-diff-right'); if (!revisionIsUsable(row)) return false;
    const projectId = State.projectId; const revisionId = insightRevision(row);
    const context = beginCapsuleTransaction(projectId, revisionId);
    const operationId = `report-capsule-${Date.now()}`;
    let phase = context.receiptFingerprint ? 'confirm'
      : context.destinationToken ? 'preview' : 'pick';
    publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'pending', '', 'publish-export');
    State.insightBusy = true; setInsightState('loading'); renderInsightControls();
    try {
      if (!context.destinationToken) {
        const selected = await VCS.call('report_capsule_pick_destination');
        if (!capsuleContextCurrent(context)) {
          publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
          return false;
        }
        if (!selected || selected.cancelled) {
          clearCapsuleTransaction();
          publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
          return false;
        }
        const destinationToken = selected.ok === true
          ? capsuleToken(selected.destination_token) : '';
        if (!destinationToken) throw capsuleResponseError(
          selected, VCS.t('report.insights.capsule_destination_failed', {},
            'Capsule destination selection failed.'));
        State.capsuleDestinationToken = destinationToken;
        State.capsuleDestinationName = capsuleDisplayName(selected.display_name);
        context.destinationToken = destinationToken;
      }

      if (!context.receiptFingerprint) {
        phase = 'preview';
        publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'running', '', 'publish-export');
        const preview = await VCS.call(
          'report_capsule_preview', projectId, revisionId,
          context.destinationToken, context.idempotencyKey);
        if (!capsuleContextCurrent(context)) {
          publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
          return false;
        }
        if (!preview || preview.ok !== true) throw capsuleResponseError(
          preview, VCS.t('report.insights.capsule_preview_failed', {},
            'Capsule preview failed; no archive was published.'));
        const receipt = freezeCapsuleReceipt(preview, context);
        if (!receipt) throw capsuleResponseError(
          preview, VCS.t('report.insights.capsule_binding_changed', {},
            'Capsule preview binding was invalid or changed; confirmation stopped.'));
        State.capsuleReceipt = receipt;
        State.capsuleReceiptFingerprint = capsuleReceiptFingerprint(receipt);
        context.receiptFingerprint = State.capsuleReceiptFingerprint;
        if (!capsuleContextCurrent(context, { receipt: true })) {
          publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
          return false;
        }
      }

      phase = 'confirm';
      const receipt = State.capsuleReceipt;
      const confirm = typeof VCS.confirm === 'function' ? VCS.confirm : null;
      if (!receipt || !confirm) throw capsuleResponseError(
        null, VCS.t('report.insights.capsule_confirmation_unavailable', {},
          'Explicit capsule confirmation is unavailable; export stopped.'));
      const accepted = await confirm(VCS.t('report.insights.capsule_confirm_prompt', {
        file: receipt.archiveName,
        size: receipt.archiveSize,
        hash: receipt.archiveSha256.slice(0, 16),
        revision: context.revisionId,
      }, 'Confirm export of frozen {file} ({size} bytes, SHA-256 {hash}…, revision {revision})?'));
      if (!capsuleContextCurrent(context, { receipt: true })) {
        publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
        return false;
      }
      if (!accepted) {
        clearCapsuleTransaction();
        setInsightState('ready', VCS.t('report.insights.capsule_cancelled', {},
          'Capsule confirmation was cancelled; no archive was published.'));
        publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
        return false;
      }
      const result = await VCS.call(
        'report_capsule_export', projectId, receipt.receiptId,
        receipt.receiptToken, context.idempotencyKey);
      if (!capsuleContextCurrent(context, { receipt: true })) {
        publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'cancelled', '', 'publish-export');
        return false;
      }
      if (!result || result.ok !== true) throw capsuleResponseError(
        result, VCS.t('report.insights.capsule_confirm_failed', {},
          'Capsule confirmation failed; no result was adopted.'));
      const file = validatedCapsuleFile(result, context, receipt);
      if (!file) throw capsuleResponseError(
        result, VCS.t('report.insights.capsule_binding_changed', {},
          'Capsule confirmation binding was invalid or changed; the result was discarded.'));
      setInsightState('ready', VCS.t('report.insights.capsule_ready', {
        file: file.name, destination: State.capsuleDestinationName,
      }, '已导出 {file} 到 {destination}；不会覆盖同名文件。'));
      clearCapsuleTransaction();
      publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'succeeded', '', 'publish-export');
      return true;
    } catch (error) {
      if (!capsuleContextCurrent(context, {
        receipt: phase === 'confirm' && !!context.receiptFingerprint,
      })) return false;
      if (phase === 'pick' || error && error.capsuleDefinitive) {
        clearCapsuleTransaction();
      }
      const message = error && error.capsuleDefinitive && error.message
        ? error.message : VCS.t(
          phase === 'confirm' ? 'report.insights.capsule_confirm_failed'
            : 'report.insights.capsule_preview_failed', {},
          'Capsule transaction failed; no result was adopted.');
      setInsightState(error && error.insightStatus || 'blocked', message);
      publishInsightOperation(operationId, 'report-si-capsule', 'Reproducibility / SI capsule', 'failed', message, 'publish-export');
      return false;
    } finally {
      if (context.generation === State.capsuleGeneration) {
        State.insightBusy = false; renderInsightControls();
      }
    }
  }

  function archiveState(status, message) {
    const allowed = new Set([
      'idle', 'planning', 'planned', 'blocked', 'exporting', 'verified', 'stale', 'failed',
    ]);
    State.archiveStatus = allowed.has(status) ? status : 'failed';
    const badge = $('rw-archive-state');
    if (badge) {
      badge.dataset.state = State.archiveStatus;
      badge.textContent = VCS.t(`report.archive.state.${State.archiveStatus}`, {}, State.archiveStatus);
    }
    if (message !== undefined) {
      const summary = $('rw-archive-summary'); if (summary) summary.textContent = String(message || '');
    }
  }

  function resetArchiveState({ keepRevision = false } = {}) {
    State.archiveGeneration += 1;
    State.archiveBusy = false;
    State.archiveStatus = 'idle';
    if (!keepRevision) State.archiveRevisionId = '';
    State.archivePlan = null;
    State.archiveOperationKey = '';
    State.archivePreviewToken = '';
    State.archiveConfirmationToken = '';
    State.archiveDestinationToken = '';
    State.archiveDestinationBinding = '';
    State.archiveEnvelope = null;
    State.archiveEnvelopeFingerprint = '';
    State.archiveResult = null;
    const inventory = $('rw-archive-inventory'); if (inventory) inventory.hidden = true;
    const table = $('rw-archive-inventory-table'); if (table) table.innerHTML = '';
    const gaps = $('rw-archive-gaps'); if (gaps) { gaps.hidden = true; gaps.innerHTML = ''; }
    const result = $('rw-archive-result'); if (result) result.hidden = true;
    const resultBody = $('rw-archive-result-body'); if (resultBody) resultBody.innerHTML = '';
    archiveState('idle', VCS.t('report.archive.idle', {},
      '选择一个 current revision 后先运行 dry-run。'));
  }

  function selectedArchiveRow() {
    const select = $('rw-archive-revision');
    const revisionId = String(select && select.value || '');
    return State.history.find(row => insightRevision(row) === revisionId) || null;
  }

  function archiveCapability(value, kind) {
    const text = String(value || '').trim();
    const prefix = `archive-${kind}.`;
    return text.startsWith(prefix) && CAPSULE_TOKEN_RE.test(text) ? text : '';
  }

  function archiveName(value) {
    const text = String(value || '').trim();
    return text && text.length <= 180 && text.toLowerCase().endsWith('.zip')
      && !/[\\/\r\n]/.test(text) && !/^file:/i.test(text) ? text : '';
  }

  function newArchiveOperationKey() {
    const cryptoApi = window.crypto;
    if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
      return `archive-operation.${cryptoApi.randomUUID()}`;
    }
    archiveNonce += 1;
    return `archive-operation.${Date.now().toString(36)}-${archiveNonce.toString(36)}`;
  }

  function archiveFingerprint(value) {
    try { return JSON.stringify(value); } catch (_) { return ''; }
  }

  function freezeArchivePlan(result, context) {
    const revision = plain(result && result.revision); const archive = plain(result && result.archive);
    const denominator = plain(result && result.denominator);
    const previewToken = archiveCapability(result && result.preview_token, 'preview');
    if (!result || result.ok !== true || result.status !== 'dry_run_ready'
        || result.project_id !== context.projectId || revision.revision_id !== context.revisionId
        || !CAPSULE_TOKEN_RE.test(context.operationKey)
        || !context.operationKey.startsWith('archive-operation.')
        || !previewToken || result.confirmation_token
        || !capsuleToken(revision.report_id) || !SHA256_RE.test(String(revision.manifest_sha256 || ''))
        || !SHA256_RE.test(String(result.plan_sha256 || ''))
        || !SHA256_RE.test(String(result.rights_sha256 || ''))
        || !SHA256_RE.test(String(result.inventory_sha256 || ''))
        || !archiveName(archive.name) || !SHA256_RE.test(String(archive.sha256 || ''))
        || !Number.isInteger(archive.size) || archive.size <= 0
        || !Number.isInteger(archive.version) || archive.version < 1
        || !Number.isInteger(denominator.decisions) || denominator.decisions < 0
        || !Number.isInteger(denominator.included) || denominator.included < 0
        || !Number.isInteger(denominator.excluded) || denominator.excluded < 0
        || denominator.included + denominator.excluded !== denominator.decisions
        || !Array.isArray(result.decisions) || result.decisions.length !== denominator.decisions
        || typeof result.replayed !== 'boolean'
        || !Number.isFinite(Number(result.ttl_seconds)) || Number(result.ttl_seconds) <= 0) return null;
    const frozen = clone(result);
    if (!frozen) return null;
    frozen.preview_token = previewToken;
    return Object.freeze(frozen);
  }

  function archiveDestinationRequest(plan, operationKey) {
    const revision = plain(plan.revision); const archive = plain(plan.archive);
    return {
      schema: 'vcstudio.vcs-archive-destination-request/v1',
      preview_token: plan.preview_token,
      project_id: plan.project_id,
      revision: {
        report_id: revision.report_id, revision_id: revision.revision_id,
        manifest_sha256: revision.manifest_sha256,
      },
      plan_sha256: plan.plan_sha256,
      rights_sha256: plan.rights_sha256,
      inventory_sha256: plan.inventory_sha256,
      archive: {
        name: archive.name, sha256: archive.sha256,
        size: archive.size, version: archive.version,
      },
      idempotency_key: operationKey,
    };
  }

  function freezeArchiveEnvelope(selected, context) {
    const challenge = plain(selected && selected.confirmation);
    const plan = plain(State.archivePlan); const revision = plain(plan.revision);
    const archive = plain(plan.archive);
    const challengeKeys = [
      'schema', 'phase', 'confirmation_token', 'project_id', 'report_id',
      'revision_id', 'source_manifest_sha256', 'plan_sha256', 'rights_sha256',
      'inventory_sha256', 'archive_name', 'archive_sha256', 'archive_size',
      'destination_identity_sha256', 'nonce', 'created_at', 'expires_at', 'ttl_seconds',
    ].sort();
    const destinationToken = archiveCapability(
      selected && selected.destination_token, 'destination');
    const destinationBinding = String(
      selected && selected.destination_identity_sha256 || '');
    const confirmationToken = archiveCapability(
      challenge.confirmation_token, 'confirm');
    const nonce = String(challenge.nonce || '');
    if (!selected || selected.ok !== true || selected.cancelled !== false
        || typeof selected.replayed !== 'boolean' || !destinationToken
        || !SHA256_RE.test(destinationBinding)
        || challenge.schema !== 'vcstudio.vcs-archive-confirmation/v1'
        || challenge.phase !== 'confirmation'
        || Object.keys(challenge).sort().join('|') !== challengeKeys.join('|')
        || !confirmationToken || challenge.project_id !== context.projectId
        || challenge.report_id !== revision.report_id
        || challenge.revision_id !== context.revisionId
        || challenge.source_manifest_sha256 !== revision.manifest_sha256
        || challenge.plan_sha256 !== plan.plan_sha256
        || challenge.rights_sha256 !== plan.rights_sha256
        || challenge.inventory_sha256 !== plan.inventory_sha256
        || challenge.archive_name !== archive.name || challenge.archive_sha256 !== archive.sha256
        || challenge.archive_size !== archive.size
        || challenge.destination_identity_sha256 !== destinationBinding
        || !capsuleToken(nonce) || !Number.isFinite(Number(challenge.ttl_seconds))
        || Number(challenge.ttl_seconds) <= 0
        || challenge.expires_at === undefined || challenge.created_at === undefined) return null;
    return {
      destinationToken, destinationBinding, confirmationToken,
      envelope: Object.freeze(clone(challenge)),
    };
  }

  function beginArchiveContext(projectId, revisionId) {
    const generation = ++State.archiveGeneration;
    return {
      generation, projectId, revisionId,
      operationKey: State.archiveOperationKey,
      planFingerprint: archiveFingerprint(State.archivePlan),
      destinationToken: State.archiveDestinationToken,
      destinationBinding: State.archiveDestinationBinding,
      envelopeFingerprint: State.archiveEnvelopeFingerprint,
    };
  }

  function archiveContextCurrent(context, { plan = true, destination = false,
    envelope = false } = {}) {
    if (!context || context.generation !== State.archiveGeneration
        || context.projectId !== State.projectId || !sameProject(context.projectId)
        || insightRevision(selectedArchiveRow()) !== context.revisionId
        || context.operationKey !== State.archiveOperationKey) return false;
    if (plan && (!context.planFingerprint
        || context.planFingerprint !== archiveFingerprint(State.archivePlan))) return false;
    if (destination && (context.destinationToken !== State.archiveDestinationToken
        || context.destinationBinding !== State.archiveDestinationBinding)) return false;
    return !envelope || (context.envelopeFingerprint
      && context.envelopeFingerprint === State.archiveEnvelopeFingerprint
      && context.envelopeFingerprint === archiveFingerprint(State.archiveEnvelope));
  }

  function archiveResponseError(result, fallback) {
    const error = new Error(fallback);
    const status = String(result && result.status || 'blocked');
    error.insightStatus = ['unavailable', 'stale', 'blocked'].includes(status)
      ? status : 'blocked';
    error.archiveDefinitive = !!result;
    return error;
  }

  function archiveBytes(value) {
    const size = Number(value);
    if (!Number.isFinite(size) || size < 0) return '—';
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KiB`;
    return `${(size / (1024 * 1024)).toFixed(2)} MiB`;
  }

  function appendArchiveCell(row, value, { code = false, className = '' } = {}) {
    const cell = document.createElement('td');
    const content = code ? document.createElement('code') : document.createElement('span');
    content.textContent = safeText(value);
    if (className) content.className = className;
    cell.appendChild(content); row.appendChild(cell);
  }

  function renderArchivePlan() {
    const plan = plain(State.archivePlan);
    const decisions = Array.isArray(plan.decisions) ? plan.decisions : [];
    const inventory = $('rw-archive-inventory'); const target = $('rw-archive-inventory-table');
    if (inventory && target) {
      target.innerHTML = '';
      inventory.hidden = !decisions.length;
      if (decisions.length) {
        const table = document.createElement('table');
        const head = document.createElement('thead'); const headRow = document.createElement('tr');
        [
          ['report.archive.file', '文件'], ['report.archive.role', '逻辑角色'],
          ['report.archive.size', '大小'], ['report.archive.license', 'License / attribution'],
          ['report.archive.risk', '敏感风险'], ['report.archive.decision', '决定'],
          ['report.archive.reason', '排除理由'],
        ].forEach(([key, fallback]) => {
          const th = document.createElement('th'); th.scope = 'col';
          th.textContent = VCS.t(key, {}, fallback); headRow.appendChild(th);
        });
        head.appendChild(headRow); table.appendChild(head);
        const body = document.createElement('tbody');
        decisions.forEach(raw => {
          const item = plain(raw); const row = document.createElement('tr');
          appendArchiveCell(row, item.archive_path, { code: true });
          appendArchiveCell(row, item.logical_role);
          appendArchiveCell(row, archiveBytes(item.size));
          appendArchiveCell(row, `${safeText(item.license)} · ${safeText(item.attribution,
            VCS.t('report.archive.attribution_missing', {}, 'attribution missing'))}`);
          appendArchiveCell(row, item.sensitive_risk);
          appendArchiveCell(row, item.decision, {
            className: `rw-archive-decision-${String(item.decision || '')}`,
          });
          appendArchiveCell(row, item.exclusion_reason || '—');
          body.appendChild(row);
        });
        table.appendChild(body); target.appendChild(table);
      }
    }
    const readiness = plain(plan.readiness); const denominator = plain(plan.denominator);
    const summary = $('rw-archive-summary');
    if (summary && plan.ok === true) {
      summary.textContent = VCS.t('report.archive.plan_summary', {
        included: denominator.included || 0,
        excluded: denominator.excluded || 0,
        status: safeText(readiness.status, 'unknown'),
        file: safeText(plain(plan.archive).name),
      }, 'Dry-run：包含 {included}，排除 {excluded}；可提交准备度 {status}；目标 {file}。');
    }
    const gapsBox = $('rw-archive-gaps'); const gaps = Array.isArray(readiness.gaps)
      ? readiness.gaps : [];
    if (gapsBox) {
      gapsBox.innerHTML = ''; gapsBox.hidden = false;
      const title = document.createElement('b');
      title.textContent = gaps.length
        ? VCS.t('report.archive.gaps', {}, '可提交缺口')
        : VCS.t('report.archive.no_gaps', {}, '未发现机器缺口；仍需人工提交者复核。');
      gapsBox.appendChild(title);
      if (gaps.length) {
        const list = document.createElement('ul');
        gaps.forEach(raw => {
          const gap = plain(raw); const item = document.createElement('li');
          item.textContent = `${safeText(gap.code)} · ${safeText(gap.message)}`;
          list.appendChild(item);
        });
        gapsBox.appendChild(list);
      }
    }
  }

  function renderArchiveResult() {
    const result = plain(State.archiveResult); const panel = $('rw-archive-result');
    const target = $('rw-archive-result-body'); if (!panel || !target) return;
    target.innerHTML = ''; panel.hidden = !result.ok;
    if (!result.ok) return;
    const file = plain(result.file); const verification = plain(result.verification);
    const readiness = plain(result.readiness); const dl = document.createElement('dl');
    [
      [VCS.t('report.archive.file', {}, '文件'), file.name],
      [VCS.t('report.archive.size', {}, '大小'), archiveBytes(file.size)],
      ['SHA-256', file.sha256],
      [VCS.t('report.archive.verification', {}, '自动校验'),
        `${safeText(verification.status)} · ${safeText(verification.checksums)}`],
      [VCS.t('report.archive.readiness', {}, '可提交准备度'), readiness.status],
      [VCS.t('report.archive.release_boundary', {}, '发行边界'),
        VCS.t('report.archive.local_only', {}, '仅本地；未上传、未申请 DOI、未发布')],
    ].forEach(([label, value]) => {
      const dt = document.createElement('dt'); dt.textContent = label;
      const dd = document.createElement('dd'); dd.textContent = safeText(value);
      dl.append(dt, dd);
    });
    target.appendChild(dl);
  }

  function renderArchiveControls() {
    const select = $('rw-archive-revision'); if (!select) return;
    const previous = select.value; select.innerHTML = '';
    const rows = State.history.filter(revisionIsUsable);
    rows.forEach(row => {
      const option = document.createElement('option'); option.value = insightRevision(row);
      option.textContent = insightRevisionLabel(row); select.appendChild(option);
    });
    const ids = rows.map(insightRevision);
    const preferred = State.archiveRevisionId || previous;
    select.value = ids.includes(preferred) ? preferred : (ids[0] || '');
    select.disabled = State.archiveBusy || State.historyStatus !== 'ready' || !ids.length;
    const planButton = $('rw-archive-plan'); const exportButton = $('rw-archive-export');
    if (planButton) planButton.disabled = select.disabled || State.archiveBusy;
    const planRevision = String(plain(State.archivePlan).revision &&
      plain(State.archivePlan).revision.revision_id || '');
    if (exportButton) exportButton.disabled = State.archiveBusy ||
      !State.archivePreviewToken || !State.archiveOperationKey || !select.value
      || planRevision !== select.value;
    if (State.archivePlan) renderArchivePlan();
    if (State.archiveResult) renderArchiveResult();
  }

  async function planReproducibilityArchive() {
    if (State.archiveBusy) return false;
    const row = selectedArchiveRow(); if (!revisionIsUsable(row)) return false;
    const projectId = State.projectId; const revisionId = insightRevision(row);
    resetArchiveState({ keepRevision: true }); State.archiveRevisionId = revisionId;
    State.archiveOperationKey = newArchiveOperationKey();
    const context = beginArchiveContext(projectId, revisionId); State.archiveBusy = true;
    archiveState('planning', VCS.t('report.archive.planning', {},
      '正在重新校验 revision 并生成文件、许可、风险与排除清单…'));
    renderArchiveControls();
    publishInsightOperation(`vcs-archive-plan-${Date.now()}`, 'vcs-archive-plan',
      'VCS archive dry-run', 'running', '', 'publish-export');
    try {
      const result = await VCS.call(
        'report_archive_dry_run', projectId, revisionId, context.operationKey);
      if (!archiveContextCurrent(context, { plan: false })) return false;
      const plan = freezeArchivePlan(result, context);
      if (!plan) throw archiveResponseError(
        result, VCS.t('report.archive.plan_invalid', {},
          'Archive dry-run binding was invalid or changed; no confirmation was issued.'));
      State.archivePlan = plan;
      State.archivePreviewToken = plan.preview_token;
      context.planFingerprint = archiveFingerprint(plan);
      archiveState('planned'); renderArchivePlan(); renderArchiveControls();
      const heading = $('rw-archive-heading'); if (heading) heading.focus({ preventScroll: true });
      publishInsightOperation(`vcs-archive-plan-${context.generation}`, 'vcs-archive-plan',
        'VCS archive dry-run', 'succeeded', '', 'publish-export');
      return true;
    } catch (error) {
      if (!archiveContextCurrent(context, { plan: false })) return false;
      State.archivePreviewToken = ''; State.archiveConfirmationToken = '';
      const status = error && error.insightStatus === 'stale' ? 'stale' : 'failed';
      archiveState(status, error && error.message || String(error));
      publishInsightOperation(`vcs-archive-plan-${context.generation}`, 'vcs-archive-plan',
        'VCS archive dry-run', 'failed', error && error.message || String(error), 'publish-export');
      return false;
    } finally {
      if (context.generation === State.archiveGeneration) {
        State.archiveBusy = false; renderArchiveControls();
      }
    }
  }

  async function exportReproducibilityArchive() {
    if (State.archiveBusy || !State.archivePreviewToken || !State.archiveOperationKey
        || !State.archivePlan) return false;
    const row = selectedArchiveRow(); const revisionId = insightRevision(row);
    const plan = plain(State.archivePlan); const archive = plain(plan.archive);
    if (!revisionIsUsable(row) || revisionId !== plain(plan.revision).revision_id) return false;
    const denominator = plain(plan.denominator); const projectId = State.projectId;
    const context = beginArchiveContext(projectId, revisionId); State.archiveBusy = true;
    archiveState('exporting', VCS.t('report.archive.selecting_destination', {},
      '请先选择本地目录；其不可逆 identity digest 将进入随后显示的人工确认 envelope。'));
    renderArchiveControls();
    let phase = State.archiveEnvelope ? 'confirm' : 'destination';
    try {
      if (!State.archiveEnvelope) {
        const destinationRequest = archiveDestinationRequest(plan, context.operationKey);
        const selected = await VCS.call(
          'report_archive_pick_destination', projectId, destinationRequest);
        if (!archiveContextCurrent(context)) return false;
        if (!selected || selected.cancelled) return false;
        const frozen = freezeArchiveEnvelope(selected, context);
        if (!frozen) throw archiveResponseError(
          selected, VCS.t('report.archive.destination_invalid', {},
            'Archive destination or confirmation challenge was invalid; export stopped.'));
        State.archiveDestinationToken = frozen.destinationToken;
        State.archiveDestinationBinding = frozen.destinationBinding;
        State.archiveConfirmationToken = frozen.confirmationToken;
        State.archiveEnvelope = frozen.envelope;
        State.archiveEnvelopeFingerprint = archiveFingerprint(frozen.envelope);
        context.destinationToken = State.archiveDestinationToken;
        context.destinationBinding = State.archiveDestinationBinding;
        context.envelopeFingerprint = State.archiveEnvelopeFingerprint;
      }
      phase = 'confirm';
      const confirm = typeof VCS.confirm === 'function' ? VCS.confirm : null;
      if (!confirm) throw archiveResponseError(
        null, VCS.t('report.archive.confirm_unavailable', {},
          'Explicit browser confirmation is unavailable; export stopped.'));
      const accepted = await confirm(VCS.t('report.archive.confirm_message', {
        revision: revisionId,
        manifest: String(plain(plan.revision).manifest_sha256 || '').slice(0, 12),
        plan: String(plan.plan_sha256 || '').slice(0, 12),
        rights: String(plan.rights_sha256 || '').slice(0, 12),
        inventory: String(plan.inventory_sha256 || '').slice(0, 12),
        destination: State.archiveDestinationBinding.slice(0, 12),
        included: denominator.included || 0,
        excluded: denominator.excluded || 0,
        file: safeText(archive.name),
      }, '确认从 revision {revision} 生成 {file}？\nmanifest {manifest} · plan {plan}\n' +
        'rights {rights} · inventory {inventory} · destination {destination}\n' +
        '包含 {included}，排除 {excluded}。仅本地生成，不上传、不申请 DOI。'));
      if (!archiveContextCurrent(context, { destination: true, envelope: true })) return false;
      if (!accepted) {
        resetArchiveState({ keepRevision: true }); State.archiveRevisionId = revisionId;
        renderArchiveControls(); return false;
      }
      const confirmation = {
        ...clone(State.archiveEnvelope), confirmed: true,
        idempotency_key: context.operationKey,
        destination_token: context.destinationToken,
      };
      archiveState('exporting', VCS.t('report.archive.exporting', {},
        '正在生成并自动校验本地 archive…'));
      const result = await VCS.call('report_archive_export', projectId, confirmation);
      if (!archiveContextCurrent(context, { destination: true, envelope: true })) return false;
      if (!result || result.ok !== true || plain(result.verification).ok !== true) {
        throw archiveResponseError(result, VCS.t('report.archive.export_failed', {},
          'Archive export or verification failed; no result was adopted.'));
      }
      const resultRevision = plain(result.revision); const file = plain(result.file);
      const receipt = plain(result.receipt);
      if (result.project_id !== projectId || result.plan_sha256 !== plan.plan_sha256
          || result.rights_sha256 !== plan.rights_sha256
          || result.inventory_sha256 !== plan.inventory_sha256
          || resultRevision.report_id !== plain(plan.revision).report_id
          || resultRevision.revision_id !== revisionId
          || resultRevision.manifest_sha256 !== plain(plan.revision).manifest_sha256
          || file.name !== archive.name || file.sha256 !== archive.sha256
          || file.size !== archive.size
          || receipt.schema !== 'vcstudio.vcs-archive-export-receipt/v1'
          || receipt.nonce !== plain(State.archiveEnvelope).nonce
          || receipt.idempotency_key !== context.operationKey
          || !SHA256_RE.test(String(receipt.confirmation_sha256 || ''))
          || typeof result.replayed !== 'boolean') {
        throw archiveResponseError(result, VCS.t('report.archive.result_invalid', {},
          'Archive result or receipt binding changed; the response was discarded.'));
      }
      State.archiveResult = result; archiveState('verified', VCS.t('report.archive.verified', {
        file: safeText(plain(result.file).name),
      }, '本地 archive {file} 已生成并通过 SHA256SUMS/manifest 自动校验；未上传、未申请 DOI。'));
      renderArchiveResult();
      const heading = $('rw-archive-result-heading'); if (heading) heading.focus({ preventScroll: true });
      State.archivePreviewToken = ''; State.archiveConfirmationToken = '';
      State.archiveDestinationToken = ''; State.archiveDestinationBinding = '';
      State.archiveEnvelope = null; State.archiveEnvelopeFingerprint = '';
      publishInsightOperation(`vcs-archive-export-${context.generation}`, 'vcs-archive-export',
        'Verified local VCS archive', 'succeeded', '', 'publish-export');
      return true;
    } catch (error) {
      if (!archiveContextCurrent(context, {
        destination: phase === 'confirm', envelope: phase === 'confirm',
      })) return false;
      if (error && error.archiveDefinitive) {
        State.archivePreviewToken = ''; State.archiveConfirmationToken = '';
        State.archiveDestinationToken = ''; State.archiveDestinationBinding = '';
        State.archiveEnvelope = null; State.archiveEnvelopeFingerprint = '';
      }
      const insightStatus = error && error.insightStatus;
      const status = insightStatus === 'stale' ? 'stale'
        : insightStatus === 'blocked' ? 'blocked' : 'failed';
      archiveState(status, error && error.message || String(error));
      publishInsightOperation(`vcs-archive-export-${context.generation}`, 'vcs-archive-export',
        'Verified local VCS archive', 'failed', error && error.message || String(error),
        'publish-export');
      return false;
    } finally {
      if (context.generation === State.archiveGeneration) {
        State.archiveBusy = false; renderArchiveControls();
      }
    }
  }

  function renderActions() {
    const previewButton = $('rw-preview'); const publishButton = $('rw-publish');
    const pick = $('rw-pick-output'); const open = $('rw-open-output');
    const canPreview = !!State.spec && State.capabilityReady && selectedFormatsAreAvailable() &&
      specCapabilitiesSatisfied() &&
      !State.bootstrapBusy && !State.previewBusy && !State.publishBusy;
    if (previewButton) previewButton.disabled = !canPreview;
    const bound = !!State.preview && !!State.preview.preview_id &&
      hasCompletePreviewToken(State.preview) && !State.dirty &&
      State.preview.project_id === State.projectId &&
      State.publishedPreviewId !== State.preview.preview_id;
    if (publishButton) {
      publishButton.disabled = !bound || !selectedFormatsAreAvailable() ||
        !specCapabilitiesSatisfied() || State.publishBusy;
      publishButton.textContent = State.publishBusy ? '正在生成…' : '生成所选格式';
    }
    if (pick) pick.disabled = State.publishBusy || State.bootstrapBusy || !State.spec;
    if (open) open.disabled = true;
    const discard = $('rw-discard-draft'); const key = draftKey();
    const hasDraft = !!(key && VCS.workspace && VCS.workspace.drafts &&
      VCS.workspace.drafts.load(key));
    if (discard) discard.disabled = State.publishBusy || State.bootstrapBusy || !hasDraft;
    const form = $('rw-spec-form');
    if (form) {
      form.hidden = !State.spec || State.bootstrapBusy;
      form.setAttribute('aria-busy', State.bootstrapBusy || State.previewBusy || State.publishBusy ? 'true' : 'false');
      form.querySelectorAll('input, select, textarea').forEach(control => {
        if (State.publishBusy) control.disabled = true;
        else if (control.hasAttribute('data-capability-available')) {
          control.disabled = control.getAttribute('data-capability-available') !== 'true';
        } else control.disabled = false;
      });
    }
    renderFormats(); renderFormatStates();
  }

  function persistDraft() {
    const key = draftKey();
    if (!key || !State.spec || !VCS.workspace || !VCS.workspace.drafts) return;
    try {
      VCS.workspace.drafts.save(key, JSON.stringify({
        schema: 'vcstudio.report-workbench-draft/v1',
        project_id: State.projectId,
        mode: State.mode,
        report_spec: requestFromSpec(),
      }), { label: '报告配置尚未绑定新预览' });
    } catch (error) {
      setOperation(VCS.t('report.draft.save_failed', {
        error: error && error.message || error,
      }, '报告配置草稿未能保存：{error}'), 'bad');
    }
  }

  function recoveredDraft() {
    const key = draftKey();
    if (!key || !VCS.workspace || !VCS.workspace.drafts) return null;
    const record = VCS.workspace.drafts.load(key);
    if (!record || String(record.project_id || '') !== State.projectId) return null;
    try {
      const value = JSON.parse(String(record.text || ''));
      if (value && value.project_id === State.projectId && value.mode === State.mode &&
          plain(value.report_spec)) return value;
    } catch (_) { /* 无效本地草稿不能覆盖服务端默认 */ }
    return null;
  }

  async function discardDraft({ reload = true } = {}) {
    if (State.publishBusy) return false;
    const projectId = State.projectId;
    const mode = State.mode; const key = draftKey(projectId, mode);
    if (!key || !VCS.workspace || !VCS.workspace.drafts) return false;
    VCS.workspace.drafts.remove(key);
    if (!reload) { renderActions(); return true; }
    setOperation('已丢弃当前项目与工作台模式的本地报告草稿，正在恢复服务端配置。', 'busy');
    const explicitSpec = safeId(State.routeQuery.spec);
    const loaded = await loadBootstrap(explicitSpec || null, {
      recoverDraft: false,
      explicitSpecQuery: explicitSpec,
    });
    return loaded !== false && sameProject(projectId) && State.mode === mode;
  }

  function markSpecDirty({ schedule = true } = {}) {
    if (!State.spec) return;
    State.dirty = true; State.publishedPreviewId = '';
    const binding = $('rw-preview-binding'); if (binding) binding.textContent = '配置已变化，等待新预览';
    persistDraft();
    if (schedule) {
      if (State.previewTimer) clearTimeout(State.previewTimer);
      State.previewTimer = setTimeout(() => {
        State.previewTimer = null; previewCurrentSpec({ automatic: true });
      }, 450);
    }
    setOperation('配置已修改；发布已锁定，正在等待新的绑定预览。', 'busy');
    renderActions();
  }

  function applyPendingIntent() {
    const intent = State.pendingIntent;
    if (!intent || !State.spec) return false;
    State.pendingIntent = null;
    if (intent.projectId && intent.projectId !== State.projectId) return false;
    let changed = false;
    if (Array.isArray(intent.formats) && intent.formats.length) {
      const formats = intent.formats.filter(format => FORMAT_ORDER.includes(format) &&
        State.capabilities[format] && State.capabilities[format].available === true);
      if (formats.length) { State.spec.formats = formats; changed = true; }
    }
    if (intent.mode === 'comparison' && Array.isArray(intent.comparisonProjectIds) &&
        intent.comparisonProjectIds.length > 1) {
      showAlert(VCS.t('report.comparison.single_project_boundary', {
        count: intent.comparisonProjectIds.length,
      }, '已从多项目入口进入并保留 {count} 个选择。当前 Phase C ReportSpec 只允许服务端冻结当前主项目；' +
        '不会把其它项目路径或身份静默写入单项目快照。'));
    }
    return changed;
  }

  function presetForMode(mode, catalog) {
    const presets = catalogRecord(plain(catalog).presets);
    const wanted = mode === 'si' ? 'supporting-information'
      : mode === 'draftpack' ? 'manuscript-materials' : '';
    return wanted && presets.some(record => record.id === wanted) ? wanted : null;
  }

  async function fetchHistory(projectId, generation) {
    try {
      const result = await VCS.call('report_workbench_history', projectId);
      if (generation !== State.bootstrapGeneration || !sameProject(projectId)) {
        return { status: 'stale', revisions: [], error: '' };
      }
      const revisions = normalizeHistory(result, projectId);
      if (!revisions || result.ok === false || result.error) {
        return { status: 'unavailable', revisions: [],
          error: String(result && result.error || tr('report.history.invalid',
            '版本历史接口没有返回有效结果', 'Invalid revision history response.')) };
      }
      return { status: 'ready', revisions, error: '' };
    } catch (error) {
      return { status: 'unavailable', revisions: [],
        error: String(error && error.message || error) };
    }
  }

  async function loadBootstrap(presetId = null, options = {}) {
    const project = currentProject();
    const projectId = projectIdentity(project);
    const projectChanged = projectId !== State.projectId;
    if (projectChanged || !projectId) {
      State.outputDestinationToken = ''; State.outputDisplayName = ''; State.outputProjectId = '';
      const output = $('rw-output-path');
      if (output) output.textContent = '发布时尚未选择目录';
    }
    if (State.previewTimer) clearTimeout(State.previewTimer);
    State.previewTimer = null;
    State.projectId = projectId;
    State.projectName = String(project?.name || project?.display_name || projectId);
    const generation = ++State.bootstrapGeneration;
    State.previewGeneration += 1; State.publishGeneration += 1;
    State.bootstrapBusy = !!projectId; State.previewBusy = false; State.publishBusy = false;
    State.spec = null; State.bootstrap = null; State.catalog = null;
    State.capabilityReady = false; State.capabilities = Object.create(null);
    State.preview = null; State.lastPublish = null; State.publishedPreviewId = '';
    State.history = []; State.historyStatus = 'loading'; State.historyError = '';
    State.formatStates = Object.create(null); State.dirty = true;
    State.insightBusy = false; State.insightStatus = 'empty';
    State.insightDiff = null; State.insightGraph = null;
    State.capsuleGeneration += 1; clearCapsuleTransaction();
    resetArchiveState();
    // 异步请求发出前先撤下旧项目的全部预览和状态。失败时也不能留下可见的旧证据。
    const heading = $('rw-project-name');
    if (heading) heading.textContent = projectId
      ? `${State.projectName} · ${projectId}` : '当前项目无法解析。';
    const scope = $('rw-scope-project');
    if (scope) scope.textContent = State.projectName || '—';
    const preset = $('rw-meta-preset');
    if (preset) preset.textContent = '—';
    renderPreview(null);
    if (!projectId) {
      State.historyStatus = 'unavailable';
      State.historyError = '当前报告路由没有可解析的项目上下文';
      showAlert(tr('legacy.dynamic.report_workbench.0012', '当前项目无法解析。', 'Cannot resolve the current project.'));
      setOperation('无法加载报告工作台。', 'bad'); renderHistory(); renderActions(); return false;
    }
    showAlert(''); setOperation('正在读取版本化预设、格式能力与报告状态…', 'busy');
    renderHistory(); renderActions();
    try {
      const bootstrapPromise = VCS.call('report_workbench_bootstrap', projectId, presetId || null);
      const capabilityPromise = VCS.call('proj_report_capabilities');
      const historyPromise = fetchHistory(projectId, generation);
      const [bootstrap, capabilities, history] = await Promise.all(
        [bootstrapPromise, capabilityPromise, historyPromise]);
      if (generation !== State.bootstrapGeneration || !sameProject(projectId)) return false;
      if (!bootstrap || bootstrap.ok === false || bootstrap.error) {
        throw new Error(bootstrap && bootstrap.error || '报告工作台 bootstrap 没有返回有效结果');
      }
      const returnedProjectId = safeId(bootstrap.project_id || projectId);
      if (returnedProjectId !== projectId) {
        throw new Error('bootstrap 返回的项目 ID 与当前项目不一致，已丢弃响应');
      }
      State.bootstrap = bootstrap;
      State.catalog = plain(bootstrap.catalog || bootstrap.report_catalog);
      State.capabilities = explicitCapabilities(bootstrap, capabilities);
      State.capabilityReady = FORMAT_ORDER.every(format =>
        State.capabilities[format] && typeof State.capabilities[format].available === 'boolean');
      const spec = clone(bootstrap.report_spec || bootstrap.spec);
      if (!plain(spec) || !spec.preset_id) throw new Error('bootstrap 缺少 ReportSpec');
      State.spec = spec;
      if (history && history.status === 'ready') {
        State.history = history.revisions; State.historyStatus = 'ready'; State.historyError = '';
      } else {
        State.history = []; State.historyStatus = 'unavailable';
        State.historyError = String(history && history.error || '版本历史不可用');
      }
      const modePreset = !presetId ? presetForMode(State.mode, State.catalog) : null;
      if (modePreset && modePreset !== State.spec.preset_id && options.applyModePreset !== false) {
        State.bootstrapBusy = false;
        return loadBootstrap(modePreset, { applyModePreset: false, recoverDraft: false });
      }
      const draft = options.recoverDraft !== false && !presetId && recoveredDraft();
      if (draft && plain(draft.report_spec)) State.spec = clone(draft.report_spec);
      const intentChanged = applyPendingIntent();
      State.spec.formats = (Array.isArray(State.spec.formats) ? State.spec.formats : [])
        .filter(format => FORMAT_ORDER.includes(format) && State.capabilities[format] &&
          State.capabilities[format].available === true);
      renderSpec(); renderHistory(); renderPreview(null); renderTopStatus(bootstrap);
      State.appliedMode = ['si', 'draftpack'].includes(State.mode) ? State.mode : 'report';
      State.loadedSpecQuery = String(options.explicitSpecQuery || '');
      State.bootstrapBusy = false;
      renderActions();
      if (!selectedFormatsAreAvailable()) {
        showAlert('没有至少一种经服务端明确确认可用的输出格式；预览和发布保持阻止。');
        setOperation('格式能力检查未通过。', 'bad'); renderActions(); return false;
      }
      if (!specCapabilitiesSatisfied()) {
        showAlert('当前语言、主题、双语或精度设置没有得到服务端 available=true 的能力确认；预览和发布保持阻止。');
        setOperation('报告配置能力检查未通过。', 'bad'); renderActions(); return false;
      }
      State.dirty = true;
      if (draft || intentChanged) persistDraft();
      setOperation('工作台已加载，正在生成与当前配置绑定的 HTML 预览。', 'busy');
      renderActions();
      await previewCurrentSpec({ automatic: true });
      return true;
    } catch (error) {
      if (generation !== State.bootstrapGeneration) return false;
      State.bootstrapBusy = false; State.spec = null; State.capabilityReady = false;
      State.bootstrap = null; State.catalog = null;
      State.capabilities = Object.create(null);
      renderPreview(null);
      State.history = []; State.historyStatus = 'unavailable';
      State.historyError = String(error && error.message || error);
      showAlert(error && error.message || String(error));
      setOperation('报告工作台加载失败；没有进行任何发布。', 'bad');
      renderHistory(); renderActions(); return false;
    }
  }

  async function selectPreset(presetId) {
    const id = safeId(presetId);
    if (!id || State.bootstrapBusy || State.previewBusy || State.publishBusy) return;
      await loadBootstrap(id, {
        recoverDraft: false, applyModePreset: false, explicitSpecQuery: '',
      });
  }

  async function previewCurrentSpec({ automatic = false } = {}) {
    if (!State.spec || State.bootstrapBusy || State.publishBusy) return false;
    if (!selectedFormatsAreAvailable()) {
      showAlert('请至少选择一种服务端明确可用的格式。');
      activateStep('export'); renderActions(); return false;
    }
    if (!specCapabilitiesSatisfied()) {
      showAlert('当前语言、主题、双语或精度能力未得到服务端明确确认。');
      activateStep('language'); renderActions(); return false;
    }
    const request = requestFromSpec(); const fingerprint = JSON.stringify(request);
    const projectId = State.projectId;
    const generation = ++State.previewGeneration;
    State.previewBusy = true; State.dirty = true; showAlert('');
    setOperation(automatic ? '配置已保存，正在刷新绑定预览…' : '正在生成绑定 HTML 预览…', 'busy');
    FORMAT_ORDER.forEach(format => {
      if (request.formats.includes(format)) formatState(format, format === 'html' ? '生成预览中' : '等待发布', format === 'html' ? 'busy' : '');
    });
    renderActions();
    try {
      const result = await VCS.call('report_workbench_preview', projectId, request);
      if (generation !== State.previewGeneration || !sameProject(projectId) ||
          fingerprint !== specFingerprint()) return false;
      if (!result || result.ok === false || result.error) {
        throw new Error(result && result.error || '报告预览没有返回有效结果');
      }
      if (safeId(result.project_id) !== projectId) {
        throw new Error('预览项目 ID 与当前项目不一致，已丢弃响应');
      }
      if (!result.preview_id || typeof result.html !== 'string') {
        throw new Error('预览缺少 preview_id 或 sandbox HTML');
      }
      if (!hasCompletePreviewToken(result)) {
        throw new Error('预览缺少完整、可核对的发布绑定 token');
      }
      if (plain(result.report_spec).preset_id) State.spec = clone(result.report_spec);
      State.preview = result; State.dirty = false; State.publishedPreviewId = '';
      applyServerFormatStates(result.format_status);
      formatState('html', '预览完成', 'ok');
      formatState('model_json', result.report_model_sha256 ? '预览已绑定' : '模型绑定未知', result.report_model_sha256 ? 'ok' : 'bad');
      formatState('validation_json', plain(result.validation).schema ? '预览已绑定' : '验证绑定未知', plain(result.validation).schema ? 'ok' : 'bad');
      const key = draftKey();
      if (key && VCS.unsaved) VCS.unsaved.clear('draft-' + key);
      renderSpec(); renderPreview(result);
      setOperation('HTML 预览已与当前 ReportSpec、快照和 ValidationResult 绑定。');
      renderActions(); return true;
    } catch (error) {
      if (generation !== State.previewGeneration) return false;
      State.preview = null; State.dirty = true;
      formatState('html', '预览失败', 'bad');
      showAlert(error && error.message || String(error));
      setOperation('预览失败；发布保持阻止。', 'bad'); renderPreview(null); renderActions();
      return false;
    } finally {
      if (generation === State.previewGeneration) { State.previewBusy = false; renderActions(); }
    }
  }

  function expectedBindings(preview) {
    const token = plain(preview && preview.preview_token);
    const keys = [
      'schema', 'preview_id', 'project_id', 'spec_sha256', 'snapshot_sha256',
      'validation_sha256', 'report_model_sha256', 'base_revision',
      'base_manifest_sha256',
    ];
    const expected = {};
    keys.forEach(key => {
      if (Object.prototype.hasOwnProperty.call(token, key)) expected[key] = clone(token[key]);
    });
    return expected;
  }

  async function pickOutputDirectory(expectedProjectId = State.projectId) {
    if (State.publishBusy) return '';
    const result = await VCS.call('report_workbench_pick_destination', expectedProjectId);
    if (!sameProject(expectedProjectId) || State.projectId !== expectedProjectId) return '';
    if (!result || result.cancelled || !result.destination_token) return '';
    if (result.error) { showAlert(result.error); return ''; }
    State.outputDestinationToken = String(result.destination_token);
    State.outputDisplayName = String(result.display_name || 'selected directory');
    State.outputProjectId = expectedProjectId;
    const output = $('rw-output-path'); if (output) output.textContent = State.outputDisplayName;
    renderActions(); return State.outputDestinationToken;
  }

  function collectPublishedFiles(value, output) {
    if (typeof value === 'string') {
      const match = value.match(/\.([A-Za-z0-9]+)$/);
      if (match) output[match[1].toLowerCase()] = value;
      return;
    }
    if (Array.isArray(value)) { value.forEach(item => collectPublishedFiles(item, output)); return; }
    Object.values(plain(value)).forEach(item => collectPublishedFiles(item, output));
  }

  function applyPublishResult(result) {
    applyServerFormatStates(result && result.format_status);
    const files = Object.create(null); collectPublishedFiles(result && result.files, files);
    FORMAT_ORDER.forEach(format => {
      if (files[format]) formatState(format, '完成', 'ok');
      else if (State.spec.formats.includes(format)) formatState(format, '未返回已登记产物', 'bad');
    });
    const modelFile = plain(result && result.model_file);
    if (modelFile.available === true) formatState('model_json', '完成', 'ok');
    const contractFiles = plain(result && result.contract_files);
    const validationFile = plain(contractFiles.validation || contractFiles.validation_result);
    if (validationFile.available === true) formatState('validation_json', '完成', 'ok');
    formatState('manifest', result && (result.manifest || result.manifest_path || result.revision != null)
      ? '已登记' : '登记状态未知', result && (result.manifest || result.manifest_path || result.revision != null) ? 'ok' : 'bad');
    renderFormatStates();
  }

  async function publishBoundPreview() {
    if (State.publishBusy || State.dirty || !State.preview || !State.preview.preview_id ||
        !hasCompletePreviewToken(State.preview) ||
        State.preview.project_id !== State.projectId || !selectedFormatsAreAvailable()) {
      showAlert('当前配置没有可发布的绑定预览。请先刷新预览。'); renderActions(); return false;
    }
    const projectId = State.projectId;
    const destinationToken = State.outputProjectId === projectId && State.outputDestinationToken
      ? State.outputDestinationToken : await pickOutputDirectory(projectId);
    if (!destinationToken) return false;
    const previewId = String(State.preview.preview_id); const generation = ++State.publishGeneration;
    const expected = expectedBindings(State.preview);
    const publishFingerprint = specFingerprint(); const publishDraftKey = draftKey();
    const publishMode = State.mode;
    State.publishBusy = true; showAlert(''); setOperation('正在发布绑定预览；不会重建门禁或 ValidationResult。', 'busy');
    State.spec.formats.forEach(format => formatState(format, '生成中', 'busy'));
    renderActions();
    let result = null;
    try {
      // Security boundary: publish receives only preview_id plus optimistic bindings;
      // no editable or server-owned scientific contracts are resubmitted.
      State.outputDestinationToken = '';
      result = await VCS.call(
        'report_workbench_publish', projectId, destinationToken, previewId, expected);
      if (generation !== State.publishGeneration || !sameProject(projectId)) return false;
      if (!result || result.ok === false || result.error) {
        throw new Error(result && result.error || '报告发布没有返回有效结果');
      }
      const specUnchanged = publishFingerprint === specFingerprint() &&
        publishDraftKey === draftKey() && State.mode === publishMode;
      State.lastPublish = result; State.publishedPreviewId = previewId;
      State.dirty = !specUnchanged;
      applyPublishResult(result); renderTopStatus(result);
      if (specUnchanged && publishDraftKey && VCS.workspace && VCS.workspace.drafts) {
        VCS.workspace.drafts.remove(publishDraftKey);
      } else if (!specUnchanged) persistDraft();
      const revision = revisionNumber(result.revision);
      const revisionText = revision != null ? VCS.t('report.publish.revision_suffix', {
        revision,
      }, '为 Rev. {revision}') : '';
      const statusText = specUnchanged
        ? VCS.t('report.publish.formats_below', {}, '各格式状态见下方。')
        : VCS.t('report.publish.preview_stale', {}, '编辑内容已变化，仍需生成新的绑定预览。');
      setOperation(VCS.t('report.publish.completed', {
        revision: revisionText, status: statusText,
      }, '报告已发布{revision}；{status}'));
      VCS.toast('报告 revision 已生成');
      const history = await fetchHistory(projectId, State.bootstrapGeneration);
      if (generation === State.publishGeneration && sameProject(projectId) && history.status !== 'stale') {
        State.history = history.revisions; State.historyStatus = history.status;
        State.historyError = history.error;
        renderHistory();
      }
      renderActions(); return true;
    } catch (error) {
      if (generation !== State.publishGeneration) return false;
      const publishedFiles = Object.create(null);
      collectPublishedFiles(result && result.files, publishedFiles);
      if (Object.keys(publishedFiles).length) {
        applyPublishResult(result);
        State.lastPublish = result;
        State.publishedPreviewId = previewId;
        renderTopStatus(result);
      } else {
        State.spec.formats.forEach(format => formatState(format, '生成失败', 'bad'));
      }
      if (result && (result.stale_preview || result.revision_conflict)) State.dirty = true;
      showAlert(error && error.message || String(error));
      setOperation(Object.keys(publishedFiles).length
        ? '部分产物已经生成，但发布登记失败；请保留文件并按提示刷新，不要重复发布。'
        : '发布失败；已有成功 revision 和预览未被覆盖。', 'bad');
      renderActions();
      return false;
    } finally {
      if (generation === State.publishGeneration) { State.publishBusy = false; renderActions(); }
    }
  }

  function handleFormChange(event) {
    const target = event.target; if (!target || !State.spec) return;
    if (target.matches('[data-preset-id]')) { selectPreset(target.value); return; }
    if (target.matches('[data-outline-id]')) {
      const checked = Array.from(document.querySelectorAll('#rw-outline [data-outline-id]:checked'))
        .map(input => input.value);
      State.spec.outline = checked; markSpecDirty(); return;
    }
    if (target.matches('[data-format-id]')) {
      State.spec.formats = FORMAT_ORDER.filter(format => {
        const input = document.querySelector(`#rw-formats [data-format-id="${format}"]`);
        return input && input.checked && !input.disabled;
      });
      markSpecDirty(); return;
    }
    const listPath = target.getAttribute('data-spec-list');
    if (listPath) {
      const values = String(target.value || '').split(',').map(item => item.trim()).filter(Boolean);
      setPath(State.spec, listPath, values); markSpecDirty(); return;
    }
    const path = target.getAttribute('data-spec-path'); if (!path) return;
    let value = target.type === 'checkbox' ? target.checked : target.value;
    if (target.type === 'number') value = Number.parseInt(target.value, 10);
    setPath(State.spec, path, value); markSpecDirty();
  }

  function modeFromRoute(routeId) {
    const modes = {
      'publish-report': 'report', 'publish-si': 'si', 'publish-draftpack': 'draftpack',
      'publish-versions': 'versions', 'publish-export': 'export',
    };
    return modes[String(routeId || '')] || 'report';
  }

  function applyModeFocus() {
    if (State.mode === 'versions') {
      const target = historyView.items.find(item => item.card.getAttribute('aria-current') === 'true');
      if (target) {
        if (target.card.hidden) resetHistoryFilters();
        target.card.scrollIntoView({ block: 'nearest' });
      }
      const heading = $('rw-history-heading');
      if (heading) {
        heading.focus({ preventScroll: true });
        heading.scrollIntoView({ block: 'start' });
      }
    } else if (State.mode === 'export' || State.mode === 'draftpack') activateStep('export');
    else if (State.mode === 'si') activateStep('outline');
  }

  async function enterWorkbench(routeDetail) {
    const routeGeneration = ++State.routeGeneration;
    const route = routeDetail || VCS.workspace && VCS.workspace.current || {};
    State.mode = modeFromRoute(route.id);
    State.routeQuery = plain(route.query);
    const project = currentProject();
    if (!project || !projectIdentity(project)) {
      if (window.Project && typeof window.Project.reload === 'function') await window.Project.reload();
    }
    if (routeGeneration !== State.routeGeneration) return false;
    const refreshed = currentProject(); const id = projectIdentity(refreshed);
    if (!id || !refreshed) {
      await loadBootstrap();
      showAlert('当前项目尚未加载。请从全局项目栏选择项目后重试。');
      setOperation('等待项目上下文。', 'bad'); return;
    }
    const requestedSpec = safeId(State.routeQuery.spec);
    const requestedRevision = /^[1-9][0-9]{0,8}$/.test(String(State.routeQuery.revision || ''))
      ? String(State.routeQuery.revision) : '';
    const configMode = ['si', 'draftpack'].includes(State.mode) ? State.mode : 'report';
    if (id !== State.projectId || !State.spec ||
        requestedSpec !== State.loadedSpecQuery || configMode !== State.appliedMode ||
        !!State.pendingIntent) {
      const loaded = await loadBootstrap(requestedSpec || null, {
        recoverDraft: !requestedSpec,
        explicitSpecQuery: requestedSpec,
      });
      if (loaded === false && routeGeneration === State.routeGeneration) return false;
    }
    if (routeGeneration !== State.routeGeneration) return false;
    State.routeQuery = Object.assign({}, State.routeQuery,
      requestedRevision ? { revision: requestedRevision } : { revision: '' });
    renderHistory();
    applyModeFocus();
    return true;
  }

  function open(intent = {}) {
    const project = currentProject();
    const projectId = safeId(intent.projectId || projectIdentity(project));
    if (!projectId || !VCS.workspace || typeof VCS.workspace.navigateRoute !== 'function') {
      VCS.toast('报告工作台需要有效项目上下文', 'fail');
      return Promise.resolve({ ok: false, missingProject: true });
    }
    State.pendingIntent = {
      projectId,
      mode: String(intent.mode || 'report'),
      formats: Array.isArray(intent.formats) ? intent.formats.slice() : [],
      comparisonProjectIds: Array.isArray(intent.comparisonProjectIds)
        ? intent.comparisonProjectIds.map(safeId).filter(Boolean) : [],
    };
    const route = State.pendingIntent.mode === 'draftpack' ? 'publish-draftpack' : 'publish-report';
    return VCS.workspace.navigateRoute(route, {
      projectId,
      query: { project: projectId },
      source: String(intent.source || 'report-workbench-open'),
    });
  }

  let pendingWorkbenchEntry = null;
  let workbenchEntryTimer = null;
  function scheduleWorkbenchEntry(intent = {}) {
    // VCS.activatePage emits vcs:page and the semantic router emits vcs:route in the same
    // navigation. Coalesce both notifications so one user entry creates one bootstrap/preview.
    // 工作区在下一帧发出含完整查询的路由。页面事件先到，不能先用默认预设另建预览。
    if (VCS.workspace?.navigateRoute && (intent.route || intent.source === 'workspace-project')) {
      return;
    }
    pendingWorkbenchEntry = Object.assign({}, pendingWorkbenchEntry || {}, plain(intent));
    if (workbenchEntryTimer !== null) return;
    workbenchEntryTimer = setTimeout(() => {
      const entry = pendingWorkbenchEntry || {};
      pendingWorkbenchEntry = null;
      workbenchEntryTimer = null;
      if ($('page-report-workbench')?.hidden) return;
      enterWorkbench(entry);
    }, 0);
  }

  function wire() {
    const steps = $('rw-step-list');
    if (steps) {
      steps.addEventListener('click', event => {
        const button = event.target.closest('[data-rw-step]');
        if (button) activateStep(button.dataset.rwStep, { focus: false });
      });
      steps.addEventListener('keydown', event => {
        const button = event.target.closest('[data-rw-step]'); if (!button) return;
        const index = STEP_ORDER.indexOf(button.dataset.rwStep); let next = index;
        if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % STEP_ORDER.length;
        else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + STEP_ORDER.length) % STEP_ORDER.length;
        else if (event.key === 'Home') next = 0; else if (event.key === 'End') next = STEP_ORDER.length - 1;
        else return;
        event.preventDefault(); activateStep(STEP_ORDER[next]);
        const target = $(`rw-step-button-${STEP_ORDER[next]}`); if (target) target.focus();
      });
    }
    const form = $('rw-spec-form'); if (form) form.addEventListener('change', handleFormChange);
    const preview = $('rw-preview'); if (preview) preview.addEventListener('click', () => previewCurrentSpec());
    const publish = $('rw-publish'); if (publish) publish.addEventListener('click', publishBoundPreview);
    const pick = $('rw-pick-output'); if (pick) pick.addEventListener('click', () =>
      pickOutputDirectory(State.projectId));
    const discard = $('rw-discard-draft');
    if (discard) discard.addEventListener('click', () => discardDraft({ reload: true }));
    const openOutput = $('rw-open-output'); if (openOutput) openOutput.disabled = true;
    const compare = $('rw-compare-revision');
    if (compare) compare.addEventListener('click', compareSelectedRevisions);
    const diffButton = $('rw-load-diff'); if (diffButton) diffButton.addEventListener('click', loadScientificDiff);
    const graphButton = $('rw-load-graph'); if (graphButton) graphButton.addEventListener('click', loadEvidenceGraph);
    const capsuleButton = $('rw-export-capsule'); if (capsuleButton) capsuleButton.addEventListener('click', exportInsightCapsule);
    const archivePlanButton = $('rw-archive-plan');
    if (archivePlanButton) archivePlanButton.addEventListener('click', planReproducibilityArchive);
    const archiveExportButton = $('rw-archive-export');
    if (archiveExportButton) archiveExportButton.addEventListener('click', exportReproducibilityArchive);
    const archiveRevision = $('rw-archive-revision');
    if (archiveRevision) archiveRevision.addEventListener('change', () => {
      const revisionId = String(archiveRevision.value || '');
      resetArchiveState({ keepRevision: true }); State.archiveRevisionId = revisionId;
      renderArchiveControls();
    });
    const insightResults = $('rw-insights-results');
    if (insightResults) insightResults.addEventListener('click', event => {
      const target = event.target.closest && event.target.closest('[data-insight-route]');
      if (!target || !target.dataset.insightRoute || typeof VCS.navigate !== 'function') return;
      VCS.navigate(target.dataset.insightRoute, { source: 'report-evidence-graph' });
    });
    ['rw-diff-left', 'rw-diff-right'].forEach(id => {
      const select = $(id);
      if (select) select.addEventListener('change', () => changeInsightSelection(id));
    });
    document.addEventListener('vcs:page', event => {
      if (event.detail && event.detail.page === 'report-workbench') {
        scheduleWorkbenchEntry(event.detail);
      }
    });
    document.addEventListener('vcs:route', event => {
      if (event.detail && event.detail.page === 'report-workbench') {
        scheduleWorkbenchEntry(event.detail);
      }
    });
    document.addEventListener('vcs:workspace-project', () => {
      const page = $('page-report-workbench');
      if (page && !page.hidden) scheduleWorkbenchEntry({ source: 'workspace-project' });
    });
    document.addEventListener('vcs:language', () => {
      if (State.spec) renderSpec();
      renderPreview(State.preview); renderHistory(); renderFormatStates();
    });
    document.addEventListener('vcs:report-workbench-discard-draft', event => {
      const detail = plain(event.detail);
      if (detail.project_id && safeId(detail.project_id) !== State.projectId) return;
      if (detail.mode && String(detail.mode) !== State.mode) return;
      discardDraft({ reload: detail.reload !== false });
    });
  }

  window.ReportWorkbench = {
    open,
    refresh: () => loadBootstrap(null, { recoverDraft: true }),
    preview: previewCurrentSpec,
    publish: publishBoundPreview,
    discardDraft,
    get state() {
      return {
        project_id: State.projectId,
        mode: State.mode,
        dirty: State.dirty,
        preview_id: State.preview && State.preview.preview_id || null,
        output_destination_selected: State.outputProjectId === State.projectId &&
          !!State.outputDestinationToken,
        history_status: State.historyStatus,
      };
    },
  };

  if (window.__VCS_TEST__ === true) {
    window.__VCS_REPORT_WORKBENCH_TEST__ = {
      state: State,
      sameProject,
      fetchHistory,
      loadBootstrap,
      previewCurrentSpec,
      pickOutputDirectory,
      publishBoundPreview,
      exportInsightCapsule,
      beginCapsuleTransaction,
      capsuleContextCurrent,
      freezeCapsuleReceipt,
      validatedCapsuleFile,
      capsuleReceiptFingerprint,
      clearCapsuleTransaction,
      planReproducibilityArchive,
      exportReproducibilityArchive,
      resetArchiveState,
      renderArchiveControls,
      freezeArchivePlan,
      archiveDestinationRequest,
      freezeArchiveEnvelope,
      beginArchiveContext,
      archiveContextCurrent,
      archiveFingerprint,
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire, { once: true });
  else wire();
})();
