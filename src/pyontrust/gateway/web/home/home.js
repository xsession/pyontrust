// Home. Everything comes from /home/api/overview, which touches no instrument; the self-test runs on its button only.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const PROFILE = 'pyontrust.hil.profile';                    // the HIL Dashboard opens with this profile chosen
  let profiles = [], testing = false;

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) key in node ? node[key] = value : node.setAttribute(key, value);
    node.append(...children.filter(child => child !== null && child !== ''));
    return node;
  }
  async function api(path, options) {
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }
  function problem(text) { $('home-message').hidden = !text; $('home-message').textContent = text || ''; }
  const many = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

  function showSession(session) {
    for (const [id, value] of [['home-operator', session.operator], ['home-dut', session.dut]]) {
      if (document.activeElement !== $(id)) $(id).value = value || '';
    }
    $('step-who').dataset.state = session.operator && session.dut ? 'done' : '';
    $('who-note').textContent = session.operator && session.dut ? 'Written into every run and action.'
      : 'Without them a result cannot be traced to a person and a device.';
  }

  function showReadiness(r) {
    if (testing) return;
    const state = $('ready-state');
    state.className = `step-state ${r.state === 'ready' ? 'ok' : r.state === 'not_ready' ? 'bad' : ''}`;
    state.textContent = { ready: 'Ready', not_ready: `Not ready: ${many(r.reasons.length, 'problem')}`, unchecked: 'Not checked yet' }[r.state];
    $('step-ready').dataset.state = { ready: 'done', not_ready: 'problem', unchecked: '' }[r.state];
    const rows = r.reasons.map(text => el('li', {}, text));
    if (r.warnings.length) rows.push(el('li', { className: 'warn', title: r.warnings.join('\n') }, `${many(r.warnings.length, 'note')} that may matter to a tool you use`));
    if (r.checked_at) rows.push(el('li', { className: 'warn' }, `Checked at ${new Date(r.checked_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`));
    $('ready-list').replaceChildren(...rows);
    $('selftest').textContent = r.checked_at ? 'Test again' : 'Run self-test';
  }

  function showProfiles(list) {
    const select = $('home-profile');
    if (document.activeElement === select) return;
    const wanted = select.value || localStorage.getItem(PROFILE);
    profiles = list;
    select.replaceChildren(...list.map(p => el('option', { value: p.path }, p.title || p.name)));
    select.disabled = !list.length;
    if (list.some(p => p.path === wanted)) select.value = wanted;
    describeProfile();
  }
  function describeProfile() {
    const profile = profiles.find(p => p.path === $('home-profile').value);
    $('step-test').dataset.state = profile ? 'done' : '';
    $('profile-note').textContent = profile ? profile.description : 'There is no test profile yet: make one in Configuration.';
    const meters = profile?.instruments || [], simulated = meters.every(type => type === 'simulated');
    $('profile-facts').replaceChildren(...(profile ? [
      el('li', {}, simulated ? 'Simulated meter: nothing real is measured' : `Opens by itself: ${meters.join(', ')}`),
      el('li', {}, `${many(profile.steps, 'step')}, ${profile.limits ? 'with limits: PASS or FAIL' : 'no limits: no verdict'}`)] : []));
    $('open-hil').textContent = profile ? 'Go to the test' : 'Make a profile';
    $('open-hil').href = profile ? '/hil/' : '/config/';
  }

  /** The last test of the device that is set, or of any. */
  function showLast(runs, dut) {
    const tests = runs.filter(run => run.tool === 'hil'), last = tests.find(run => !dut || run.dut === dut);
    const state = $('last-state');
    state.className = `step-state ${last?.outcome === 'pass' ? 'ok' : ['fail', 'error'].includes(last?.outcome) ? 'bad' : ''}`;
    state.textContent = last ? OUTCOME[last.outcome] || last.outcome : 'Not tested yet';
    $('step-run').dataset.state = last?.outcome === 'pass' ? 'done' : ['fail', 'error'].includes(last?.outcome) ? 'problem' : '';
    $('last-note').textContent = last ? [`${last.title}, ${when(last.started_at)}`, last.simulated ? 'simulated' : '', last.note].filter(Boolean).join(' · ')
      : dut ? `No recent test of ${dut}.` : 'The result of the last test is shown here.';
  }

  function showRunning(activity) {
    const box = $('running');
    box.hidden = !activity.length;
    box.replaceChildren(...activity.map(a => el('a', { href: a.url }, `${a.state === 'error' ? 'Needs attention' : 'Running now'}: ${a.label}`)));
  }

  function when(iso) {
    const date = new Date(iso), today = new Date().toDateString() === date.toDateString();
    return today ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : date.toLocaleDateString([], { month: 'short', day: 'numeric' });
  }
  const OUTCOME = { pass: 'PASS', fail: 'FAIL', error: 'ERROR', aborted: 'Stopped', done: 'No verdict', running: 'Running' };
  function showRuns(runs) {
    if (!runs.length) {
      $('runs').replaceChildren(el('p', { className: 'home-empty' }, 'No run yet. The runs of the tests, of FlowLab and of the thermal camera are listed here with their result.'));
      return;
    }
    const rows = runs.map(run => el('tr', {},
      el('td', {}, el('span', { className: `outcome ${run.outcome}` }, OUTCOME[run.outcome] || run.outcome)),
      el('td', {}, run.url ? el('a', { href: run.url }, run.title) : run.title,
        el('span', { className: 'run-note' }, [run.tool_name, run.simulated ? 'simulated' : '', run.note].filter(Boolean).join(' · '))),
      el('td', {}, run.dut || '—'),
      el('td', { title: new Date(run.started_at).toLocaleString() }, when(run.started_at))));
    $('runs').replaceChildren(el('table', {}, el('thead', {}, el('tr', {}, ...['Result', 'Run', 'Device', 'When'].map(t => el('th', { scope: 'col' }, t)))), el('tbody', {}, ...rows)));
  }

  function showTasks(groups) {
    if ($('tasks').children.length) return;                    // they do not change while the gateway runs
    $('tasks').replaceChildren(...groups.map(group => el('div', { className: 'task-group' }, el('h3', {}, group.group),
      el('ul', {}, ...group.tools.map(t => el('li', {}, el('a', { className: 'task', href: t.url },
        el('span', { className: 'task-icon', 'aria-hidden': 'true' }, t.icon), el('span', {}, t.task), el('small', {}, t.name))))))));
  }

  async function load() {
    try {
      const d = await api('/home/api/overview');
      showSession(d.session); showReadiness(d.readiness); showProfiles(d.profiles); showLast(d.runs, d.session.dut);
      showRunning(d.activity); showRuns(d.runs); showTasks(d.tasks);
      problem('');
    } catch (error) { problem(`The state of the station cannot be read: ${error.message}`); }
  }

  $('session-form').addEventListener('submit', event => event.preventDefault());
  $('session-form').addEventListener('change', async event => {
    try {
      await api('/station/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ [event.target.name]: event.target.value }) });
      window.parent.postMessage({ type: 'pyontrust:session' }, location.origin);
      load();
    } catch (error) { problem(`Not saved: ${error.message}`); }
  });
  $('selftest').addEventListener('click', async () => {
    testing = true;
    $('selftest').disabled = true;
    $('ready-state').className = 'step-state'; $('ready-state').textContent = 'Testing…';
    let failure = '';
    try { await api('/station/api/selftest'); } catch (error) { failure = `The self-test did not run: ${error.message}`; }
    testing = false;
    $('selftest').disabled = false;
    await load();
    if (failure) problem(failure);
  });
  $('home-profile').addEventListener('change', describeProfile);
  $('open-hil').addEventListener('click', () => { if ($('home-profile').value) localStorage.setItem(PROFILE, $('home-profile').value); });

  load();
  setInterval(() => { if (!document.hidden) load(); }, 5000);
})();
