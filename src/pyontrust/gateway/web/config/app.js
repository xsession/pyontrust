(() => {
  'use strict';

  const categories = ['profiles', 'benches', 'limits'];
  const state = {category: 'profiles', files: {}, selected: '', original: '', creating: false, dirty: false};
  const list = document.getElementById('config-list');
  const editor = document.getElementById('json-editor');
  const nameInput = document.getElementById('config-name');
  const message = document.getElementById('app-message');
  const editorState = document.getElementById('editor-state');
  const editorEmpty = document.getElementById('editor-empty');
  const editorContent = document.getElementById('editor-content');
  const confirmDialog = document.getElementById('confirm-dialog');

  categories.forEach(category => { state.files[category] = []; });

  function setMessage(text = '', type = '') {
    message.textContent = text;
    message.className = `ui-message${type ? ` is-${type}` : ''}`;
  }

  async function api(path, options = {}) {
    const headers = {'Accept': 'application/json', ...(options.headers || {})};
    const response = await fetch(path, {...options, headers});
    let body = null;
    try { body = await response.json(); } catch { body = null; }
    if (!response.ok) throw new Error(body?.error || `Request failed (${response.status})`);
    return body;
  }

  function baseName(value) {
    return String(value || '').trim().replace(/\.json$/i, '').replace(/[^a-zA-Z0-9_.-]+/g, '_').replace(/^\.+/, '');
  }

  function formatSize(bytes) {
    const value = Number(bytes) || 0;
    return value < 1024 ? `${value} B` : `${(value / 1024).toFixed(1)} KB`;
  }

  function formatDate(timestamp) {
    const numeric = Number(timestamp);
    if (!Number.isFinite(numeric) || numeric <= 0) return 'Unknown';
    return new Intl.DateTimeFormat(undefined, {dateStyle: 'medium'}).format(new Date(numeric * 1000));
  }

  function normaliseFile(file) {
    if (typeof file === 'string') return {name: file, size: 0, mtime: 0};
    return {
      name: String(file?.name || ''),
      size: Number(file?.size) || 0,
      mtime: Number(file?.mtime) || 0,
    };
  }

  function activeFiles() {
    const query = document.getElementById('config-search').value.trim().toLowerCase();
    return state.files[state.category].filter(file => !query || file.name.toLowerCase().includes(query));
  }

  function renderCounts() {
    categories.forEach(category => {
      document.getElementById(`${category}-count`).textContent = state.files[category].length;
    });
  }

  function renderList() {
    list.replaceChildren();
    list.setAttribute('aria-busy', 'false');
    const files = activeFiles();
    if (!files.length) {
      const hasAny = state.files[state.category].length > 0;
      list.innerHTML = `<div class="empty-state"><div><strong>${hasAny ? 'No matching files' : 'No configurations yet'}</strong><p>${hasAny ? 'Clear or change the filter.' : 'Create the first configuration in this category.'}</p></div></div>`;
      return;
    }
    files.forEach(file => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `config-item${file.name === state.selected ? ' active' : ''}`;
      button.setAttribute('aria-pressed', file.name === state.selected ? 'true' : 'false');
      const copy = document.createElement('span');
      const title = document.createElement('strong');
      title.textContent = file.name;
      const meta = document.createElement('small');
      meta.textContent = formatSize(file.size);
      copy.append(title, meta);
      const time = document.createElement('time');
      if (file.mtime > 0) time.dateTime = new Date(file.mtime * 1000).toISOString();
      time.textContent = formatDate(file.mtime);
      button.append(copy, time);
      button.addEventListener('click', () => openFile(file.name));
      list.append(button);
    });
  }

  async function loadCategory(category, {announce = false} = {}) {
    list.setAttribute('aria-busy', 'true');
    list.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
    try {
      const files = await api(`/config/api/${category}`);
      state.files[category] = Array.isArray(files)
        ? files.map(normaliseFile).filter(file => file.name)
        : [];
      renderCounts();
      if (state.category === category) renderList();
      if (announce) setMessage(`Loaded ${state.files[category].length} ${category} configuration${state.files[category].length === 1 ? '' : 's'}.`, 'success');
    } catch (error) {
      state.files[category] = [];
      renderCounts();
      if (state.category === category) {
        list.setAttribute('aria-busy', 'false');
        list.innerHTML = `<div class="empty-state"><div><strong>Configuration unavailable</strong><p>${escapeText(error.message)}</p></div></div>`;
      }
      setMessage(error.message, 'error');
    }
  }

  function escapeText(text) {
    const div = document.createElement('div');
    div.textContent = String(text || '');
    return div.innerHTML;
  }

  async function switchCategory(category) {
    if (!categories.includes(category) || category === state.category) return;
    if (!confirmDiscard()) return;
    state.category = category;
    state.selected = '';
    state.creating = false;
    clearEditor();
    document.querySelectorAll('.category-tab').forEach(tab => {
      const active = tab.dataset.category === category;
      tab.classList.toggle('active', active);
      if (active) tab.setAttribute('aria-current', 'page');
      else tab.removeAttribute('aria-current');
    });
    renderList();
    if (!state.files[category].length) await loadCategory(category);
  }

  function clearEditor() {
    editorEmpty.hidden = false;
    editorContent.hidden = true;
    state.original = '';
    state.dirty = false;
  }

  async function openFile(filename) {
    if (filename === state.selected && !state.creating) return;
    if (!confirmDiscard()) return;
    state.selected = filename;
    state.creating = false;
    renderList();
    editorEmpty.hidden = true;
    editorContent.hidden = false;
    nameInput.value = filename.replace(/\.json$/i, '');
    nameInput.disabled = true;
    editor.value = 'Loading…';
    editor.disabled = true;
    setMessage(`Loading ${filename}…`);
    try {
      const data = await api(`/config/api/${state.category}/${encodeURIComponent(filename)}`);
      const text = JSON.stringify(data, null, 2);
      editor.value = text;
      editor.disabled = false;
      state.original = text;
      state.dirty = false;
      updateEditorState();
      setMessage(`Loaded ${filename}.`, 'success');
    } catch (error) {
      clearEditor();
      state.selected = '';
      renderList();
      setMessage(error.message, 'error');
    }
  }

  function startNew() {
    if (!confirmDiscard()) return;
    state.selected = '';
    state.creating = true;
    renderList();
    editorEmpty.hidden = true;
    editorContent.hidden = false;
    nameInput.disabled = false;
    const singular = state.category === 'profiles' ? 'profile' : state.category === 'benches' ? 'bench' : 'limits';
    nameInput.value = `new_${singular}`;
    editor.disabled = false;
    editor.value = JSON.stringify(TEMPLATES[state.category](), null, 2);
    state.original = '';
    state.dirty = true;
    updateEditorState();
    nameInput.focus();
    nameInput.select();
    setMessage(`Creating a new ${singular} configuration.`);
  }

  // ── A new file begins as one that works, and every file says in words what it holds ──────────────────────────
  const TEMPLATES = {
    profiles: () => ({
      name: 'new_profile', description: 'What this test finds out',
      instruments: {power_meter: {type: 'simulated', params: {}}},
      recorders: [],
      // its own limit, for its own step: a limits file of another profile names other steps
      limits: {steps: {step_1: {limits: [{metric: 'avg_current_a', op: '<=', value: 0.00001, description: 'Mean current at most 10 µA'}]}}},
      steps: [{name: 'step_1', duration_s: 5.0, description: 'What the board does in this step', actions: [{type: 'mark', label: 'test_start'}]}],
    }),
    benches: () => ({
      name: 'new_bench', description: 'The instruments on this bench',
      instruments: [{type: 'simulated', enabled: true, params: {sample_rate_hz: 1000, base_current_a: 0.00001, noise_amplitude_a: 0.000001, voltage_v: 3.3}}],
    }),
    limits: () => ({
      name: 'new_limits', description: 'What counts as PASS',
      steps: {step_1: {limits: [{metric: 'avg_current_a', op: '<=', value: 0.00001, description: 'Mean current at most 10 µA'}]}},
    }),
  };
  let instrumentTypes = null;                                   // the drivers that are installed; null until known
  api('/bench/api/types').then(types => { instrumentTypes = Array.isArray(types) ? types : Object.keys(types || {}); updateSummary(); }).catch(() => {});

  function si(value, unit) {
    const v = Number(value);
    if (!Number.isFinite(v)) return String(value);
    if (v === 0 || !unit) return `${+v.toPrecision(4)} ${unit}`.trim();
    const steps = [[1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n']];
    const [scale, prefix] = steps.find(([s]) => Math.abs(v) >= s) || steps[steps.length - 1];
    return `${+(v / scale).toPrecision(4)} ${prefix}${unit}`;
  }
  const unitOf = metric => /_a$/.test(metric) ? 'A' : /_v$/.test(metric) ? 'V' : /_w$/.test(metric) ? 'W' : /_j$/.test(metric) ? 'J' : /_s$/.test(metric) ? 's' : '';

  /** The limits of one step (or of the whole run) as lines, in both forms the loader takes:
   *  {"limits": [{metric, op, value}]} and {metric: {min, max, warn_min, warn_max}}. */
  function limitLines(where, spec) {
    const lines = [];
    const name = metric => String(metric || '?').replace(/_(a|v|w|j|s)$/, '').replace(/_/g, ' ');
    if (spec && typeof spec === 'object' && Array.isArray(spec.limits)) spec = spec.limits;
    if (Array.isArray(spec)) {
      spec.forEach(limit => { if (limit && typeof limit === 'object') lines.push(`${where}: ${name(limit.metric)} ${limit.op || '?'} ${si(limit.value, unitOf(String(limit.metric || '')))}`); });
    } else if (spec && typeof spec === 'object') {
      Object.entries(spec).forEach(([metric, bound]) => {
        if (!bound || typeof bound !== 'object') return;
        const parts = [['min', '≥'], ['max', '≤'], ['warn_min', 'warns under'], ['warn_max', 'warns over']]
          .filter(([key]) => bound[key] !== undefined && bound[key] !== null).map(([key, sign]) => `${sign} ${si(bound[key], unitOf(metric))}`);
        if (parts.length) lines.push(`${where}: ${name(metric)} ${parts.join(', ')}`);
      });
    }
    return lines;
  }

  /** What the file says, and what is wrong with it though it is valid JSON. Any shape may come: a field of another
   *  kind than expected is passed over, never an error (the editor must open every file, to repair it). */
  function describe(category, data) {
    const facts = [], problems = [];
    const object = value => (value && typeof value === 'object' && !Array.isArray(value) ? value : {});
    const list = value => (Array.isArray(value) ? value.filter(item => item && typeof item === 'object') : []);
    const knownType = type => { if (instrumentTypes && type && !instrumentTypes.includes(type)) problems.push(`No driver named "${type}" is installed (there are: ${instrumentTypes.join(', ')})`); };
    if (category === 'profiles') {
      const steps = Array.isArray(data.steps) ? list(data.steps) : list(data.actions).filter(action => action.type === 'run');
      const seconds = steps.reduce((sum, step) => sum + (Number(step.duration_s) || 0), 0);
      facts.push(['Steps', steps.length ? steps.map(step => `${step.name || '?'} ${+(Number(step.duration_s) || 0).toFixed(2)} s`).join(' → ') + `  (${+seconds.toFixed(2)} s in all)` : 'none']);
      const instruments = Object.entries(object(data.instruments)).filter(([, instrument]) => instrument && typeof instrument === 'object');
      facts.push(['Measures with', instruments.length ? instruments.map(([role, instrument]) => `${role}: ${instrument.type || '?'}`).join(', ') : 'the instruments of the bench']);
      instruments.forEach(([, instrument]) => knownType(instrument.type));
      if (!steps.length) problems.push('No step of type "run": the test would measure nothing');
      steps.forEach(step => { if (!(Number(step.duration_s) > 0)) problems.push(`Step ${step.name || '?'} has no duration_s above 0`); });
      const names = steps.map(step => step.name);
      [...new Set(names.filter((name, i) => names.indexOf(name) !== i))].forEach(name => problems.push(`Two steps are named ${name}: limits could not tell them apart`));
      if (typeof data.limits === 'string' && data.limits) {
        const file = data.limits.split('/').pop();
        facts.push(['Limits', file]);
        if (state.files.limits.length && !state.files.limits.some(known => known.name === file)) problems.push(`The limits file ${file} is not among the limits`);
      } else if (data.limits && typeof data.limits === 'object') {
        const inline = [...Object.entries(object(data.limits.steps)).flatMap(([step, spec]) => limitLines(step, spec)), ...limitLines('whole run', data.limits.overall)];
        facts.push(['Limits', inline.length ? inline.join(' · ') : 'written here, but they name nothing to check']);
      } else facts.push(['Limits', 'none: a run gets no PASS or FAIL']);
    } else if (category === 'benches') {
      const instruments = list(data.instruments);
      facts.push(['Instruments', instruments.length ? instruments.map(instrument => `${instrument.type || '?'}${instrument.enabled === false ? ' (off)' : ''}`).join(', ') : 'none']);
      instruments.forEach(instrument => knownType(instrument.type));
      if (!instruments.length) problems.push('No instrument: Connect all would open nothing');
    } else {
      const rows = [...Object.entries(object(data.steps)).flatMap(([step, spec]) => limitLines(step, spec)), ...limitLines('whole run', data.overall)];
      facts.push(['Passes when', rows.length ? rows.join(' · ') : 'nothing is checked']);
      if (!rows.length) problems.push('No limit is named under "steps" or "overall": the bench refuses such a file');
      if (Object.keys(object(data.steps)).length) facts.push(['Step names must match', 'those of the profile that names this file under "limits"']);
    }
    return {facts, problems};
  }

  function updateSummary() {
    const target = document.getElementById('config-summary');
    if (!target || editorContent.hidden) return;
    let data;
    try { data = parseEditor(); }
    catch (error) {
      // where in the text it breaks, as line and column
      const at = /position (\d+)/.exec(error.message);
      let where = '';
      if (at) { const before = editor.value.slice(0, Number(at[1])).split('\n'); where = ` Line ${before.length}, column ${before[before.length - 1].length + 1}.`; }
      target.innerHTML = `<p class="summary-problem">${escapeText(error.message)}${where}</p>`;
      const stuck = document.getElementById('run-button');
      stuck.disabled = true;
      stuck.title = 'The JSON is not valid: it cannot be run';
      return;
    }
    let facts = [], problems = [];
    try { ({facts, problems} = describe(state.category, data)); }
    catch (error) { problems = [`This file has a shape the summary does not read (${error.message}); the JSON below is what counts.`]; }
    target.innerHTML = (data.description ? `<p class="summary-lead">${escapeText(data.description)}</p>` : '')
      + `<dl>${facts.map(([key, value]) => `<dt>${escapeText(key)}</dt><dd>${escapeText(value)}</dd>`).join('')}</dl>`
      + problems.map(problem => `<p class="summary-problem">⚠ ${escapeText(problem)}</p>`).join('');
    const run = document.getElementById('run-button');
    run.hidden = state.category !== 'profiles' || state.creating;
    run.disabled = state.dirty;
    run.title = state.dirty ? 'Save first: the dashboard runs the saved file' : 'Open this profile in the HIL Dashboard, ready to start';
  }

  function duplicate() {
    let data;
    try { data = parseEditor(); } catch (error) { setMessage(error.message, 'error'); return; }
    const from = nameInput.value;
    state.selected = ''; state.creating = true;
    renderList();
    nameInput.disabled = false;
    nameInput.value = `${baseName(from)}_copy`;
    if (typeof data.name === 'string') data.name = `${data.name}_copy`;
    editor.value = JSON.stringify(data, null, 2);
    state.original = ''; state.dirty = true;
    updateEditorState();
    nameInput.focus(); nameInput.select();
    setMessage(`A copy of ${from}: give it a name and save.`);
  }

  function runProfile() {
    if (state.category !== 'profiles' || !state.selected) return;
    if (state.dirty) { setMessage('Save first: the dashboard runs the saved file.', 'error'); return; }
    localStorage.setItem('pyontrust.hil.profile', `data/profiles/${state.selected}`);
    location.href = '/hil/';                                     // in the shell this is the tool's frame; its list follows
  }

  function confirmDiscard() {
    return !state.dirty || window.confirm('Discard unsaved configuration changes?');
  }

  function parseEditor() {
    let data;
    try { data = JSON.parse(editor.value); }
    catch (error) { throw new Error(`Invalid JSON: ${error.message}`); }
    if (!data || Array.isArray(data) || typeof data !== 'object') throw new Error('The top-level JSON value must be an object.');
    return data;
  }

  function updateEditorState() {
    const lines = editor.value.split('\n').length;
    const bytes = new Blob([editor.value]).size;
    document.getElementById('editor-stats').textContent = `${lines} line${lines === 1 ? '' : 's'} · ${bytes.toLocaleString()} bytes`;
    state.dirty = state.creating || editor.value !== state.original;
    editorState.className = `editor-state${state.dirty ? ' is-dirty' : ''}`;
    editorState.textContent = state.dirty ? 'Unsaved changes' : 'Saved';
    updateSummary();
    window.ConfigVisual?.sync(state.category);                  // the same file as a form (visual.js)
    try {
      parseEditor();
      editor.setAttribute('aria-invalid', 'false');
      if (!state.dirty) editorState.className = 'editor-state is-valid';
    } catch {
      editor.setAttribute('aria-invalid', 'true');
      editorState.className = 'editor-state is-invalid';
      editorState.textContent = 'Invalid JSON';
    }
  }

  async function save() {
    let data;
    try { data = parseEditor(); }
    catch (error) { setMessage(error.message, 'error'); editor.focus(); return; }
    const name = baseName(nameInput.value);
    if (!name) { setMessage('Enter a valid file name.', 'error'); nameInput.focus(); return; }
    const filename = `${name}.json`;
    if (state.creating && state.files[state.category].some(file => file.name.toLowerCase() === filename.toLowerCase())) {
      setMessage(`${filename} already exists. Choose another name.`, 'error');
      nameInput.focus();
      return;
    }
    const button = document.getElementById('save-button');
    button.disabled = true;
    setMessage(`Saving ${filename}…`);
    try {
      const result = await api(`/config/api/${state.category}/${encodeURIComponent(filename)}`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
      });
      state.selected = result.name || filename;
      state.creating = false;
      nameInput.value = state.selected.replace(/\.json$/i, '');
      nameInput.disabled = true;
      editor.value = JSON.stringify(data, null, 2);
      state.original = editor.value;
      state.dirty = false;
      await loadCategory(state.category);
      updateEditorState();
      setMessage(`Saved ${state.selected}.`, 'success');
    } catch (error) { setMessage(error.message, 'error'); }
    finally { button.disabled = false; }
  }

  function formatJson() {
    try {
      editor.value = JSON.stringify(parseEditor(), null, 2);
      updateEditorState();
      setMessage('JSON formatted.', 'success');
    } catch (error) { setMessage(error.message, 'error'); editor.focus(); }
  }

  async function deleteSelected() {
    if (!state.selected || state.creating) return;
    const filename = state.selected;
    setMessage(`Deleting ${filename}…`);
    try {
      const result = await api(`/config/api/${state.category}/${encodeURIComponent(filename)}`, {method: 'DELETE'});
      if (!result.deleted) throw new Error('The configuration could not be deleted.');
      state.selected = '';
      clearEditor();
      await loadCategory(state.category);
      setMessage(`Deleted ${filename}.`, 'success');
    } catch (error) { setMessage(error.message, 'error'); }
  }

  document.querySelectorAll('.category-tab').forEach(tab => tab.addEventListener('click', () => switchCategory(tab.dataset.category)));
  document.getElementById('config-search').addEventListener('input', renderList);
  document.getElementById('refresh-button').addEventListener('click', () => loadCategory(state.category, {announce: true}));
  document.getElementById('new-button').addEventListener('click', startNew);
  document.getElementById('save-button').addEventListener('click', save);
  document.getElementById('format-button').addEventListener('click', formatJson);
  document.getElementById('copy-button').addEventListener('click', duplicate);
  document.getElementById('run-button').addEventListener('click', runProfile);
  document.getElementById('delete-button').addEventListener('click', () => {
    if (state.creating) { clearEditor(); return; }
    if (!state.selected) return;
    document.getElementById('confirm-name').textContent = state.selected;
    if (typeof confirmDialog.showModal === 'function') confirmDialog.showModal();
    else if (window.confirm(`Delete ${state.selected}?`)) deleteSelected();
  });
  confirmDialog.addEventListener('close', () => { if (confirmDialog.returnValue === 'confirm') deleteSelected(); });
  editor.addEventListener('input', updateEditorState);
  nameInput.addEventListener('input', updateEditorState);
  editor.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); save(); return; }
    if (event.key === 'Tab') {
      event.preventDefault();
      const start = editor.selectionStart;
      editor.setRangeText('  ', start, editor.selectionEnd, 'end');
      updateEditorState();
    }
  });
  window.addEventListener('beforeunload', event => {
    if (!state.dirty) return;
    event.preventDefault();
    event.returnValue = '';
  });

  Promise.all(categories.map(category => loadCategory(category))).then(async () => {
    renderList();
    // Another page asked for a file to be opened here ("Edit…" of the HIL Dashboard and of Lab Bench).
    const wanted = (localStorage.getItem('pyontrust.config.open') || '').split('/');
    localStorage.removeItem('pyontrust.config.open');
    if (wanted.length !== 2 || !categories.includes(wanted[0])) return;
    await switchCategory(wanted[0]);
    if (state.files[wanted[0]].some(file => file.name === wanted[1])) openFile(wanted[1]);
  });
})();
