// The visual editor of the Configuration page: a test profile (the script the HIL Dashboard runs), a bench definition and
// a set of limits as forms, lists and a timeline instead of JSON text.
//
// The JSON text stays the one thing that is saved. This view reads it, and every change here is written back into it
// at once, so "Unsaved changes", Save, Duplicate and the summary of app.js go on working, and switching to the JSON
// view shows exactly what the form made. Keys this view does not know are kept as they are.
(() => {
  'use strict';

  const editor = document.getElementById('json-editor');
  const pane = document.getElementById('visual-editor');
  const tabs = [...document.querySelectorAll('#view-tabs button')];
  if (!editor || !pane) return;

  let view = localStorage.getItem('pyontrust.config.view') === 'json' ? 'json' : 'visual';
  let category = 'profiles';
  let model = null;                                            // the parsed text; changed in place
  let writing = false;                                         // a change of the text that came from here
  let instrumentTypes = [];
  const RECORDER_TYPES = ['process', 'hackrf_iq', 'ffmpeg_webcam', 'pcan_can', 'nrf52840_dongle', 'wireshark_tshark', 'aoi', 'thermal'];
  fetch('/bench/api/types').then(r => r.json()).then(types => {
    instrumentTypes = (Array.isArray(types) ? types : Object.keys(types || {})).sort();
    if (view === 'visual') render();
  }).catch(() => {});

  // What an action does and which fields it has: [key, label, kind, default, hint]. Kinds: text, number, bool,
  // instrument (the name of one of the profile's instruments), lines (a list, one entry per line), zones.
  const ACTIONS = {
    mark: {label: 'Mark', icon: '🏷', help: 'Put a named mark into the recording',
      fields: [['label', 'Label', 'text', '', 'the name of the mark; empty: the name of the step']]},
    set_voltage: {label: 'Set voltage', icon: '🔋', help: 'Set the output voltage of a supply',
      fields: [['instrument', 'Supply', 'instrument', 'psu'], ['voltage_v', 'Voltage, V', 'number', 3.3]]},
    enable_output: {label: 'Output on / off', icon: '⏻', help: 'Switch the output of a supply',
      fields: [['instrument', 'Supply', 'instrument', 'psu'], ['on', 'Output on', 'bool', true]]},
    set_power_mode: {label: 'Power meter mode', icon: '⚙', help: 'Switch the mode of the power meter (PPK2: source or ampere)',
      fields: [['mode', 'Mode', 'text', 'source']]},
    flash: {label: 'Flash firmware', icon: '⬇', help: 'Program the board through the debug probe',
      fields: [['instrument', 'Probe', 'instrument', 'jlink'], ['firmware', 'Firmware file', 'text', 'build/firmware.hex'],
               ['erase', 'Erase first', 'bool', true], ['reset', 'Reset afterwards', 'bool', true]]},
    reset_target: {label: 'Reset the board', icon: '↺', help: 'Reset the board through the debug probe',
      fields: [['instrument', 'Probe', 'instrument', 'jlink'], ['halt', 'Halt after reset', 'bool', false]]},
    sleep: {label: 'Wait', icon: '⏱', help: 'Wait before the step goes on (on top of its duration)',
      fields: [['seconds', 'Seconds', 'number', 1]]},
    run: {label: 'Run a command', icon: '❯', help: 'Run a program on this computer; a return code other than 0 fails the test',
      fields: [['command', 'Command, one argument per line', 'lines', ['python', 'scripts/do_something.py']], ['timeout_s', 'Timeout, s', 'number', 30]]},
    snapshot: {label: 'Camera picture', icon: '📷', help: 'Save a picture of a camera',
      fields: [['instrument', 'Camera', 'instrument', 'webcam'], ['filename', 'File name', 'text', '', 'empty: snapshot_<step>.jpg']]},
    rf_sweep: {label: 'RF sweep', icon: '📡', help: 'Record the power over a band (HackRF)',
      fields: [['instrument', 'Radio', 'instrument', 'hackrf'], ['freq_start_mhz', 'From, MHz', 'number', 700], ['freq_stop_mhz', 'To, MHz', 'number', 6000]]},
    inspect: {label: 'Optical inspection', icon: '🔍', help: 'Take a picture of the board and inspect it (AOI)',
      fields: [['instrument', 'Camera', 'instrument', 'aoi_camera'], ['board_id', 'Board id', 'text', '']]},
    thermal_capture: {label: 'Thermal picture', icon: '🌡', help: 'Take a thermal picture and check the zones against their temperatures',
      fields: [['instrument', 'Camera', 'instrument', 'seek_thermal'], ['zones', 'Zones', 'zones', []]]},
  };
  const METRICS = ['avg_current_a', 'max_current_a', 'min_current_a', 'energy_j', 'charge_c', 'avg_power_w', 'duration_s'];
  const OPS = ['<=', '<', '>=', '>', '==', '!='];

  // ── small helpers ──────────────────────────────────────────────────────────────────────────────────────────

  function h(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key === 'value') node.value = value;
      else if (key === 'checked') node.checked = !!value;
      else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? '' : value);
    }
    node.append(...children.flat().filter(child => child !== null && child !== undefined && child !== false));
    return node;
  }
  let uid = 0;
  const isObject = value => !!value && typeof value === 'object' && !Array.isArray(value);
  const list = (owner, key) => { if (!Array.isArray(owner[key])) owner[key] = []; return owner[key]; };
  const seconds = value => (value >= 60 ? `${Math.floor(value / 60)} min ${+(value % 60).toFixed(1)} s` : `${+Number(value).toFixed(3)} s`);

  /** Write the model into the JSON text; with *redraw* the form is built again (rows were added, removed or moved). */
  function commit(redraw = false) {
    writing = true;
    editor.value = JSON.stringify(model, null, 2);
    editor.dispatchEvent(new Event('input', {bubbles: true}));
    writing = false;
    if (redraw) render(); else refreshDerived();
  }

  /** A value typed into a free field: a number, true, false, null, a list or an object if it reads as one, text otherwise. */
  function parseValue(text) {
    const trimmed = text.trim();
    if (trimmed === '') return '';
    if (/^(true|false|null|-?\d[\d.eE+-]*|\[.*\]|\{.*\})$/s.test(trimmed)) { try { return JSON.parse(trimmed); } catch { /* text */ } }
    return text;
  }
  const showValue = value => (typeof value === 'string' ? value : JSON.stringify(value));

  function labelled(label, control, hint) {
    const id = control.id || (control.id = `vf-${++uid}`);
    return h('div', {class: 'vf-field'}, h('label', {for: id}, label), control, hint && h('small', {}, hint));
  }
  function textField(owner, key, label, {hint, placeholder, redraw, number} = {}) {
    const input = h('input', {type: number ? 'number' : 'text', step: number ? 'any' : null, value: owner[key] ?? '', placeholder, spellcheck: 'false',
      oninput: () => {
        if (number) { if (input.value.trim() === '' || !Number.isFinite(Number(input.value))) { input.setAttribute('aria-invalid', 'true'); return; } owner[key] = Number(input.value); }
        else if (input.value === '' && hint && hint.startsWith('empty')) delete owner[key];
        else owner[key] = input.value;
        input.removeAttribute('aria-invalid');
        commit(false);
      },
      onchange: () => { if (redraw) render(); }});
    return labelled(label, input, hint);
  }
  function selectField(value, options, onchange, label) {
    const all = options.includes(value) || value === undefined || value === '' ? options : [value, ...options];
    const select = h('select', {'aria-label': label, onchange: () => onchange(select.value)}, all.map(option => h('option', {value: option, selected: option === value}, option)));
    return select;
  }
  function rowButtons(items, index, {duplicate} = {}) {
    const move = by => { const [item] = items.splice(index, 1); items.splice(index + by, 0, item); commit(true); };
    return h('span', {class: 'vf-row-buttons'},
      h('button', {type: 'button', class: 'vf-icon', title: 'Move up', 'aria-label': 'Move up', disabled: index === 0, onclick: () => move(-1)}, '↑'),
      h('button', {type: 'button', class: 'vf-icon', title: 'Move down', 'aria-label': 'Move down', disabled: index === items.length - 1, onclick: () => move(1)}, '↓'),
      duplicate && h('button', {type: 'button', class: 'vf-icon', title: 'Duplicate', 'aria-label': 'Duplicate', onclick: () => { items.splice(index + 1, 0, duplicate(structuredClone(items[index]))); commit(true); }}, '⧉'),
      h('button', {type: 'button', class: 'vf-icon vf-danger', title: 'Remove', 'aria-label': 'Remove', onclick: () => { items.splice(index, 1); commit(true); }}, '✕'));
  }

  /** The settings of an instrument or a recorder: name and value rows. */
  function paramsEditor(owner, key, title) {
    if (!isObject(owner[key])) owner[key] = {};
    const params = owner[key];
    const rows = Object.keys(params).map(name => {
      const nameInput = h('input', {type: 'text', value: name, 'aria-label': 'Setting', spellcheck: 'false', class: 'vf-key',
        onchange: () => {
          const next = nameInput.value.trim();
          if (!next || next === name || next in params) { nameInput.value = name; return; }
          const entries = Object.entries(params).map(([k, v]) => [k === name ? next : k, v]);
          for (const k of Object.keys(params)) delete params[k];
          Object.assign(params, Object.fromEntries(entries));
          commit(true);
        }});
      const valueInput = h('input', {type: 'text', value: showValue(params[name]), 'aria-label': `Value of ${name}`, spellcheck: 'false',
        oninput: () => { params[name] = parseValue(valueInput.value); commit(false); }});
      return h('div', {class: 'vf-param'}, nameInput, valueInput,
        h('button', {type: 'button', class: 'vf-icon vf-danger', title: 'Remove this setting', 'aria-label': `Remove ${name}`, onclick: () => { delete params[name]; commit(true); }}, '✕'));
    });
    return h('div', {class: 'vf-params'}, h('div', {class: 'vf-params-title'}, title),
      rows.length ? rows : h('small', {}, 'none'),
      h('button', {type: 'button', class: 'vf-add vf-small', onclick: () => {
        let name = 'setting', n = 1;
        while (name in params) name = `setting_${++n}`;
        params[name] = '';
        commit(true);
        const added = pane.querySelectorAll('.vf-key');
        [...added].find(input => input.value === name)?.select();
      }}, '+ setting'));
  }

  function section(title, hint, ...content) {
    return h('section', {class: 'vf-section'}, h('header', {}, h('h3', {}, title), hint && h('p', {}, hint)), ...content);
  }
  function general() {
    return h('div', {class: 'vf-grid'}, textField(model, 'name', 'Name', {redraw: false}), textField(model, 'description', 'Description'));
  }

  // ── a test profile ─────────────────────────────────────────────────────────────────────────────────────────

  /** The older flat list of actions as steps, the way core/profiles.py reads it. */
  function legacySteps(actions) {
    const steps = [];
    let before = [];
    for (const item of actions) {
      if (isObject(item) && item.type === 'run' && !('command' in item)) {
        const step = {name: item.name || `step_${steps.length + 1}`, duration_s: Number(item.duration_s) || 0};
        if (item.description) step.description = item.description;
        step.actions = before;
        steps.push(step);
        before = [];
      } else before.push(item);
    }
    if (before.length && steps.length) steps.push({name: 'end', duration_s: 0, actions: before});
    return steps;
  }

  function instrumentNames() {
    return isObject(model.instruments) ? Object.keys(model.instruments) : [];
  }

  function profileInstruments() {
    if (!isObject(model.instruments)) model.instruments = {};
    const instruments = model.instruments;
    const cards = Object.keys(instruments).map(name => {
      const cfg = isObject(instruments[name]) ? instruments[name] : (instruments[name] = {type: 'simulated', params: {}});
      const nameInput = h('input', {type: 'text', value: name, spellcheck: 'false',
        onchange: () => {
          const next = nameInput.value.trim();
          if (!next || next === name || next in instruments) { nameInput.value = name; return; }
          const entries = Object.entries(instruments).map(([k, v]) => [k === name ? next : k, v]);
          for (const k of Object.keys(instruments)) delete instruments[k];
          Object.assign(instruments, Object.fromEntries(entries));
          commit(true);
        }});
      return h('div', {class: 'vf-card'},
        h('div', {class: 'vf-card-head'},
          labelled('Name in the script', nameInput), labelled('Driver', selectField(cfg.type, instrumentTypes, value => { cfg.type = value; commit(false); }, 'Driver')),
          h('button', {type: 'button', class: 'vf-icon vf-danger', title: 'Remove this instrument', 'aria-label': `Remove ${name}`, onclick: () => { delete instruments[name]; commit(true); }}, '✕')),
        paramsEditor(cfg, 'params', 'Settings'));
    });
    return section('Instruments', 'What measures and drives the board. "power_meter" is the one whose current is recorded; actions name the others.',
      h('div', {class: 'vf-cards'}, cards),
      h('button', {type: 'button', class: 'vf-add', onclick: () => {
        let name = 'power_meter', n = 1;
        while (name in instruments) name = `instrument_${++n}`;
        instruments[name] = {type: instrumentTypes.includes('simulated') ? 'simulated' : instrumentTypes[0] || 'simulated', params: {}};
        commit(true);
      }}, '+ Instrument'));
  }

  function profileRecorders() {
    const recorders = list(model, 'recorders');
    const cards = recorders.map((cfg, index) => {
      if (!isObject(cfg)) recorders[index] = cfg = {type: 'process'};
      return h('div', {class: 'vf-card'},
        h('div', {class: 'vf-card-head'}, labelled('Recorder', selectField(cfg.type, RECORDER_TYPES, value => { cfg.type = value; commit(false); }, 'Recorder')), rowButtons(recorders, index)),
        paramsEditor(cfg, 'params', 'Settings'));
    });
    return section('Recorders', 'What runs beside the whole test and writes a file: a camera, a CAN or radio capture, any program.',
      h('div', {class: 'vf-cards'}, cards),
      h('button', {type: 'button', class: 'vf-add', onclick: () => { recorders.push({type: 'process', params: {}}); commit(true); }}, '+ Recorder'));
  }

  function zonesEditor(action) {
    const zones = list(action, 'zones');
    const columns = [['name', 'Zone', 'text'], ['x', 'x', 'number'], ['y', 'y', 'number'], ['width', 'width', 'number'], ['height', 'height', 'number'], ['warn_temp_c', 'warn °C', 'number'], ['max_temp_c', 'max °C', 'number']];
    return h('div', {class: 'vf-zones'},
      zones.length ? h('table', {}, h('thead', {}, h('tr', {}, columns.map(c => h('th', {scope: 'col'}, c[1])), h('th', {}))),
        h('tbody', {}, zones.map((zone, index) => h('tr', {}, columns.map(([key, label, kind]) => {
          const input = h('input', {type: kind, step: 'any', value: zone[key] ?? '', 'aria-label': `${label} of zone ${index + 1}`,
            oninput: () => { zone[key] = kind === 'number' ? Number(input.value) : input.value; commit(false); }});
          return h('td', {}, input);
        }), h('td', {}, h('button', {type: 'button', class: 'vf-icon vf-danger', 'aria-label': 'Remove zone', title: 'Remove zone', onclick: () => { zones.splice(index, 1); commit(true); }}, '✕')))))) : null,
      h('button', {type: 'button', class: 'vf-add vf-small', onclick: () => { zones.push({name: `zone_${zones.length + 1}`, x: 0, y: 0, width: 30, height: 30, warn_temp_c: 60, max_temp_c: 85}); commit(true); }}, '+ zone'));
  }

  function actionRow(actions, index) {
    const action = isObject(actions[index]) ? actions[index] : (actions[index] = {type: 'mark'});
    const spec = ACTIONS[action.type];
    const names = Object.keys(ACTIONS);
    const kind = h('select', {'aria-label': 'Action', class: 'vf-action-kind', onchange: () => {
      const next = {type: kind.value};
      for (const [key, , , fallback] of ACTIONS[kind.value].fields) next[key] = key in action ? action[key] : structuredClone(fallback);
      for (const key of Object.keys(next)) if (next[key] === '') delete next[key];
      actions[index] = next;
      commit(true);
    }}, (spec ? names : [action.type, ...names]).map(name => h('option', {value: name, selected: name === action.type}, ACTIONS[name] ? `${ACTIONS[name].icon} ${ACTIONS[name].label}` : `${name} (unknown)`)));
    const fields = (spec ? spec.fields : []).map(([key, label, type, fallback, hint]) => {
      if (type === 'bool') {
        const box = h('input', {type: 'checkbox', checked: key in action ? action[key] === true : fallback, onchange: () => { action[key] = box.checked; commit(false); }});
        return h('label', {class: 'vf-check'}, box, label);
      }
      if (type === 'number') return textField(action, key, label, {number: true});
      if (type === 'lines') {
        const area = h('textarea', {rows: Math.max(2, (action[key] || []).length), spellcheck: 'false', oninput: () => { action[key] = area.value.split('\n').filter(line => line !== ''); commit(false); }});
        area.value = (Array.isArray(action[key]) ? action[key] : []).join('\n');
        return labelled(label, area);
      }
      if (type === 'zones') return labelled(label, zonesEditor(action));
      if (type === 'instrument') {
        const input = h('input', {type: 'text', list: 'vf-instruments', value: action[key] ?? '', placeholder: fallback, spellcheck: 'false',
          oninput: () => { if (input.value.trim()) action[key] = input.value.trim(); else delete action[key]; commit(false); }});
        const missing = () => { const name = input.value.trim() || fallback; return instrumentNames().includes(name) ? '' : `no instrument is called "${name}"`; };
        const note = h('small', {class: 'vf-warn'}, missing());
        input.addEventListener('input', () => { note.textContent = missing(); });
        const field = labelled(label, input);
        field.append(note);
        return field;
      }
      return textField(action, key, label, {hint, placeholder: hint});
    });
    return h('li', {class: 'vf-action'},
      h('div', {class: 'vf-action-head'}, kind, h('span', {class: 'vf-action-help'}, spec ? spec.help : 'An action this editor does not know: edit it in the JSON view.'), rowButtons(actions, index, {duplicate: copy => copy})),
      fields.length ? h('div', {class: 'vf-grid vf-action-fields'}, fields) : null);
  }

  function stepCard(steps, index) {
    const step = isObject(steps[index]) ? steps[index] : (steps[index] = {name: `step_${index + 1}`, duration_s: 1});
    const actions = list(step, 'actions');
    const twin = steps.some((other, at) => at !== index && isObject(other) && other.name === step.name);
    return h('article', {class: `vf-step${twin ? ' vf-invalid' : ''}`, 'data-step': index},
      h('div', {class: 'vf-step-head'},
        h('span', {class: 'vf-step-number'}, String(index + 1)),
        textField(step, 'name', 'Step', {redraw: true}), textField(step, 'duration_s', 'Measure for, s', {number: true}),
        textField(step, 'description', 'What the board does'),
        rowButtons(steps, index, {duplicate: copy => { copy.name = `${copy.name}_copy`; return copy; }})),
      twin && h('p', {class: 'vf-warn'}, 'Another step has this name: their results could not be told apart.'),
      h('div', {class: 'vf-actions-title'}, actions.length ? 'As the step starts, in this order:' : 'Nothing is done as the step starts: the board is only measured.'),
      h('ol', {class: 'vf-actions'}, actions.map((_, at) => actionRow(actions, at))),
      h('button', {type: 'button', class: 'vf-add vf-small', onclick: () => { actions.push({type: 'mark', label: step.name}); commit(true); }}, '+ Action'));
  }

  function timeline(steps) {
    const total = steps.reduce((sum, step) => sum + (Number(step?.duration_s) || 0), 0);
    const bar = h('div', {class: 'vf-timeline', role: 'img', 'aria-label': `Timeline of ${steps.length} steps, ${seconds(total)} in all`},
      steps.map((step, index) => {
        const duration = Number(step?.duration_s) || 0;
        return h('button', {type: 'button', class: `vf-tl-step${duration ? '' : ' vf-tl-instant'}`, style: `flex: ${duration || 0} 1 ${duration ? '0' : '6px'}`,
          title: `${step?.name || index + 1}: ${seconds(duration)}, ${(step?.actions || []).length} action(s)`,
          onclick: () => pane.querySelector(`[data-step="${index}"]`)?.scrollIntoView({behavior: 'smooth', block: 'center'})},
          h('span', {}, step?.name || ''), duration ? h('small', {}, seconds(duration)) : null);
      }));
    return h('div', {class: 'vf-timeline-box'}, bar, h('div', {class: 'vf-total', id: 'vf-total'}, `${steps.length} step${steps.length === 1 ? '' : 's'} · ${seconds(total)} measured`));
  }

  function profileSteps() {
    if (!Array.isArray(model.steps) && Array.isArray(model.actions) && model.actions.length) {
      const converted = legacySteps(model.actions);
      return section('Steps', null,
        h('div', {class: 'vf-notice'},
          h('p', {}, `This profile is written in the older form: one flat list of ${model.actions.length} actions, where each "run" with a duration is a step. As steps it reads:`),
          timeline(converted),
          h('p', {}, 'Convert it to edit it here. It runs the same afterwards; only the way it is written changes.'),
          h('button', {type: 'button', class: 'btn btn-primary', onclick: () => {
            const entries = Object.entries(model).flatMap(([key, value]) => (key === 'actions' ? [['steps', converted]] : [[key, value]]));
            for (const key of Object.keys(model)) delete model[key];
            Object.assign(model, Object.fromEntries(entries));
            commit(true);
          }}, 'Convert to steps')));
    }
    const steps = list(model, 'steps');
    return section('Steps', 'The script: the steps run one after the other. Each does its actions, then the board is measured for the time of the step. Limits are checked per step, by its name.',
      timeline(steps),
      h('div', {class: 'vf-steps'}, steps.map((_, index) => stepCard(steps, index))),
      !steps.some(step => Number(step?.duration_s) > 0) && h('p', {class: 'vf-warn'}, 'No step has a duration, so the test would measure nothing.'),
      h('button', {type: 'button', class: 'vf-add', onclick: () => {
        let name = `step_${steps.length + 1}`, n = steps.length + 1;
        while (steps.some(step => step?.name === name)) name = `step_${++n}`;
        steps.push({name, duration_s: 5, actions: []});
        commit(true);
        pane.querySelector(`[data-step="${steps.length - 1}"]`)?.scrollIntoView({behavior: 'smooth', block: 'center'});
      }}, '+ Step'));
  }

  function profileLimits() {
    const inline = isObject(model.limits);
    const input = h('input', {type: 'text', list: 'vf-limit-files', value: typeof model.limits === 'string' ? model.limits : '', placeholder: 'none: the test gives no verdict', spellcheck: 'false', disabled: inline,
      oninput: () => { if (input.value.trim()) model.limits = input.value.trim(); else delete model.limits; commit(false); }});
    const files = h('datalist', {id: 'vf-limit-files'});
    fetch('/config/api/limits').then(r => r.json()).then(found => files.replaceChildren(...found.map(file => h('option', {value: `../limits/${file.name}`})))).catch(() => {});
    return section('Limits', 'What counts as PASS: a file of the Limits tab, by its path from this profile.',
      h('div', {class: 'vf-grid'}, labelled('Limits file', input, inline ? 'This profile holds its limits itself: edit them in the JSON view.' : null)), files);
  }

  function renderProfile() {
    return [section('Test profile', 'A test the HIL Dashboard runs: instruments, steps with their actions, and the limits that give the verdict.', general()),
      profileInstruments(), profileSteps(), profileLimits(), profileRecorders(),
      h('datalist', {id: 'vf-instruments'}, instrumentNames().map(name => h('option', {value: name})))];
  }

  // ── a bench definition ─────────────────────────────────────────────────────────────────────────────────────

  function renderBench() {
    const instruments = list(model, 'instruments');
    const cards = instruments.map((cfg, index) => {
      if (!isObject(cfg)) instruments[index] = cfg = {type: 'simulated', enabled: true, params: {}};
      const known = !instrumentTypes.length || instrumentTypes.includes(cfg.type);
      const enabled = h('input', {type: 'checkbox', checked: cfg.enabled !== false, onchange: () => { cfg.enabled = enabled.checked; commit(true); }});
      return h('div', {class: `vf-card${cfg.enabled === false ? ' vf-off' : ''}`},
        h('div', {class: 'vf-card-head'},
          labelled('Driver', selectField(cfg.type, instrumentTypes, value => { cfg.type = value; commit(true); }, 'Driver')),
          h('label', {class: 'vf-check'}, enabled, 'In use'), rowButtons(instruments, index, {duplicate: copy => copy})),
        !known && h('p', {class: 'vf-warn'}, `No driver "${cfg.type}" is installed.`),
        paramsEditor(cfg, 'params', 'Settings'),
        isObject(cfg.calibration) ? paramsEditor(cfg, 'calibration', 'Calibration')
          : h('button', {type: 'button', class: 'vf-add vf-small', onclick: () => { cfg.calibration = {offset_a: 0, gain: 1, date: new Date().toISOString().slice(0, 10)}; commit(true); }}, '+ calibration'));
    });
    return [section('Bench definition', 'The instruments that stand on the bench. Lab Bench loads this file and connects those in use.', general()),
      section('Instruments', `${instruments.filter(i => i?.enabled !== false).length} of ${instruments.length} in use.`,
        h('div', {class: 'vf-cards'}, cards),
        h('button', {type: 'button', class: 'vf-add', onclick: () => { instruments.push({type: instrumentTypes.includes('simulated') ? 'simulated' : instrumentTypes[0] || 'simulated', enabled: true, params: {}}); commit(true); }}, '+ Instrument'))];
  }

  // ── limits ─────────────────────────────────────────────────────────────────────────────────────────────────

  function renderLimits() {
    if (!isObject(model.steps)) model.steps = {};
    const steps = model.steps;
    const cards = Object.keys(steps).map(name => {
      const step = isObject(steps[name]) ? steps[name] : (steps[name] = {limits: []});
      const limits = list(step, 'limits');
      const nameInput = h('input', {type: 'text', value: name, spellcheck: 'false',
        onchange: () => {
          const next = nameInput.value.trim();
          if (!next || next === name || next in steps) { nameInput.value = name; return; }
          const entries = Object.entries(steps).map(([k, v]) => [k === name ? next : k, v]);
          for (const k of Object.keys(steps)) delete steps[k];
          Object.assign(steps, Object.fromEntries(entries));
          commit(true);
        }});
      return h('div', {class: 'vf-card'},
        h('div', {class: 'vf-card-head'}, labelled('Step of the profile', nameInput),
          h('button', {type: 'button', class: 'vf-icon vf-danger', title: 'Remove the limits of this step', 'aria-label': `Remove ${name}`, onclick: () => { delete steps[name]; commit(true); }}, '✕')),
        h('table', {class: 'vf-limits'}, h('thead', {}, h('tr', {}, ['Measured value', '', 'Limit', 'In words', ''].map(t => h('th', {scope: 'col'}, t)))),
          h('tbody', {}, limits.map((limit, index) => {
            if (!isObject(limit)) limits[index] = limit = {metric: 'avg_current_a', op: '<=', value: 0};
            const metric = h('input', {type: 'text', list: 'vf-metrics', value: limit.metric ?? '', 'aria-label': 'Measured value', spellcheck: 'false', oninput: () => { limit.metric = metric.value.trim(); commit(false); }});
            const value = h('input', {type: 'number', step: 'any', value: limit.value ?? '', 'aria-label': 'Limit', oninput: () => { if (value.value !== '' && Number.isFinite(Number(value.value))) { limit.value = Number(value.value); commit(false); } }});
            const words = h('input', {type: 'text', value: limit.description ?? '', 'aria-label': 'In words', oninput: () => { if (words.value) limit.description = words.value; else delete limit.description; commit(false); }});
            return h('tr', {}, h('td', {}, metric), h('td', {}, selectField(limit.op || '<=', OPS, op => { limit.op = op; commit(false); }, 'Comparison')), h('td', {}, value), h('td', {}, words), h('td', {}, rowButtons(limits, index)));
          }))),
        h('button', {type: 'button', class: 'vf-add vf-small', onclick: () => { limits.push({metric: 'avg_current_a', op: '<=', value: 0.001, description: ''}); commit(true); }}, '+ Limit'));
    });
    return [section('Limits', 'What a test must measure to PASS. A profile names this file; each block here belongs to the step of that name.', general()),
      section('Per step', null, h('div', {class: 'vf-cards'}, cards),
        h('button', {type: 'button', class: 'vf-add', onclick: () => {
          let name = 'step_1', n = 1;
          while (name in steps) name = `step_${++n}`;
          steps[name] = {limits: [{metric: 'avg_current_a', op: '<=', value: 0.001, description: ''}]};
          commit(true);
        }}, '+ Step'), h('datalist', {id: 'vf-metrics'}, METRICS.map(metric => h('option', {value: metric}))))];
  }

  // ── the view ───────────────────────────────────────────────────────────────────────────────────────────────

  /** What depends on the values but needs no new form: the total time under the timeline. */
  function refreshDerived() {
    const total = document.getElementById('vf-total');
    if (!total || category !== 'profiles' || !Array.isArray(model?.steps)) return;
    const sum = model.steps.reduce((all, step) => all + (Number(step?.duration_s) || 0), 0);
    total.textContent = `${model.steps.length} step${model.steps.length === 1 ? '' : 's'} · ${seconds(sum)} measured`;
  }

  function render() {
    const visual = view === 'visual';
    tabs.forEach(tab => { const on = tab.dataset.view === view; tab.setAttribute('aria-pressed', String(on)); tab.classList.toggle('active', on); });
    pane.hidden = !visual;
    editor.hidden = visual;
    document.getElementById('json-help').hidden = visual;
    document.getElementById('format-button').hidden = visual;
    if (!visual) return;
    const keep = pane.scrollTop;
    try {
      model = JSON.parse(editor.value);
      if (!isObject(model)) throw new Error('not an object');
    } catch (error) {
      model = null;
      pane.replaceChildren(h('div', {class: 'vf-notice'}, h('p', {}, editor.disabled ? 'Loading…' : 'The JSON text cannot be read, so there is nothing to show as a form. Mend it in the JSON view.')));
      return;
    }
    pane.replaceChildren(...(category === 'profiles' ? renderProfile() : category === 'benches' ? renderBench() : renderLimits()));
    pane.scrollTop = keep;
  }

  tabs.forEach(tab => tab.addEventListener('click', () => {
    view = tab.dataset.view;
    localStorage.setItem('pyontrust.config.view', view);
    render();
  }));

  // app.js calls this whenever the text or the kind of file changed
  window.ConfigVisual = {
    sync(nextCategory) {
      if (writing) return;
      category = nextCategory;
      render();
    },
  };
  render();
})();
