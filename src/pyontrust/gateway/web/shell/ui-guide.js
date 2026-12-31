/** pyontrust guide layer: what every tab and setting is for, on every page, without the pages knowing.
 *
 * The gateway adds this script to each page it serves (gateway/app.py). It reads `/static/shell/help/<page>.json`
 * (what the page, its tabs, its groups and its fields mean) and the page's own markup, and adds:
 *
 *   fields    a helper line under the field (what it does, its range), the unit, a mark and a reset button when the
 *             value differs from the page's default, the browser's own validation said in words, and rarely needed
 *             fields folded behind "Advanced settings";
 *   groups    a one-line description under a group's heading, and how many of its settings are changed;
 *   tabs      what a tab is for (under the tab bar, and as its tooltip), a dot on a tab that holds changed settings,
 *             and the tab that was open last time;
 *   finder    "Settings" (bottom right, or "/"): search every setting of the page by name and explanation, show only
 *             the changed ones, reset them, switch explanations and advanced settings on and off.
 *
 * In the shell (the page with the tool list) it adds the launcher ("All tools": every tool as a card with what it is
 * for, the recently used first), the command palette (Ctrl+K: tools, their tabs and their settings) and the narrow
 * tool list. The patterns are those of Fluent's settings cards and navigation view, VS Code's settings editor, Qt
 * Designer's property editor and Carbon's form guidance; docs/modules/ui-guide.md names them.
 *
 * Everything here is an addition: a page whose help file is missing, or whose markup is unusual, works as before.
 */
(() => {
  'use strict';
  if (window.pyontrustGuide) return;

  const PREF = 'pyontrust.guide.';
  const pref = (key, fallback) => { try { const v = localStorage.getItem(PREF + key); return v === null ? fallback : v; } catch { return fallback; } };
  const keep = (key, value) => { try { localStorage.setItem(PREF + key, value); } catch { /* private mode */ } };
  const h = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith('on')) node[k] = v;
      else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? '' : v);
    }
    node.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
    return node;
  };
  const clean = text => String(text || '').replace(/[\u{1F000}-\u{1FFFF}\u2190-\u2BFF\uFE0F]/gu, '').replace(/\s+/g, ' ').trim();
  const words = text => clean(text).toLowerCase();
  const matches = (hay, needle) => needle.split(/\s+/).filter(Boolean).every(word => hay.includes(word));
  const inShell = Boolean(document.getElementById('tool-frame'));
  const PAGE = { diag: 'diagnostic' }[location.pathname.split('/')[1]] || location.pathname.split('/')[1] || '';
  const helpFor = page => fetch(`/static/shell/help/${page}.json`).then(r => r.ok ? r.json() : {}).catch(() => ({}));

  // ───────────────────────────────────────────────────────────── a tool page ──
  const SKIP = new Set(['file', 'password', 'button', 'submit', 'reset', 'image', 'hidden', 'search', 'color']);
  const TABS = '[data-tab]';
  // a page may name its tabs otherwise (SDR: data-page, Configuration: data-category and data-view)
  const ANYTAB = 'button[data-tab], [role="tab"][data-tab], button[data-page], button[data-category], button[data-view]';
  const tabKey = el => el.dataset.tab ?? el.dataset.page ?? el.dataset.category ?? el.dataset.view ?? '';
  let help = { tabs: {}, sections: {}, fields: {} };
  const fields = [];                                   // {el, wrap, label, name, hint, def, info, panel}

  const isField = el => el.id && !SKIP.has(el.type) && !el.closest('.ug-ui, dialog, [hidden], template');
  const defaultOf = el => el.type === 'checkbox' || el.type === 'radio' ? el.defaultChecked
    : el.tagName === 'SELECT' ? ([...el.options].find(o => o.defaultSelected) || el.options[0])?.value ?? ''
    : el.defaultValue;
  const valueOf = el => el.type === 'checkbox' || el.type === 'radio' ? el.checked : el.value;
  const sameValue = (a, b) => a === b || (a !== '' && b !== '' && typeof a !== 'boolean' && Number(a) === Number(b));

  function labelOf(el) {
    let label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`) || el.closest('label');
    if (!label) { const before = el.previousElementSibling; if (before?.tagName === 'LABEL') label = before; }
    if (!label) { const first = el.parentElement?.querySelector(':scope > label'); if (first && el.parentElement.querySelectorAll('input,select,textarea').length === 1) label = first; }
    return label;
  }
  /** What the label says, without the field that stands in it: a select would add all its options. */
  function labelText(label) {
    if (!label) return '';
    if (!label.querySelector('select, textarea, .ug-ui')) return label.textContent;
    const copy = label.cloneNode(true);
    copy.querySelectorAll('select, textarea, .ug-ui').forEach(part => part.remove());
    return copy.textContent;
  }
  /** The element that holds this one field and its label, or null when the field shares its place with others. */
  function wrapOf(el, label) {
    let wrap = el.parentElement;
    if (label && label.contains(el)) wrap = label;
    else if (label && !wrap.contains(label)) wrap = label.parentElement?.contains(el) ? label.parentElement : wrap;
    if (!wrap || wrap === document.body) return null;
    return wrap.querySelectorAll('input:not([type=hidden]),select,textarea').length === 1 ? wrap : null;
  }
  function rangeText(el) {
    if (el.type !== 'number' && el.type !== 'range') return '';
    const unit = (labelText(labelOf(el)).match(/\(([^)]{1,12})\)\s*$/) || [])[1] || '';
    const fmt = v => `${Number(v)}${unit ? ` ${unit}` : ''}`;
    if (el.min !== '' && el.max !== '') return `${Number(el.min)} – ${fmt(el.max)}`;
    if (el.min !== '') return `at least ${fmt(el.min)}`;
    if (el.max !== '') return `at most ${fmt(el.max)}`;
    return '';
  }
  const tabOf = el => {
    const panel = el.closest('.tab-panel, [role="tabpanel"]');
    if (!panel?.id) return null;
    const key = panel.id.replace(/^(tab|panel)-/, '');
    return document.querySelector(`${TABS}[data-tab="${CSS.escape(key)}"]`);
  };

  function addField(el) {
    if (el.closest('[data-no-settings]')) return;          // a form of its own, not settings with a default
    if (el.dataset.ug || !isField(el)) return;
    el.dataset.ug = '1';
    const label = labelOf(el), wrap = wrapOf(el, label), info = help.fields?.[el.id] || {};
    const name = clean(labelText(label) || el.getAttribute('aria-label') || el.placeholder || el.title || el.id.replace(/[-_]+/g, ' '));
    const field = { el, wrap, label, name, def: defaultOf(el), info, tab: tabOf(el) };
    fields.push(field);
    const range = rangeText(el), text = [info.help, range && `Range ${range}`].filter(Boolean).join(' · ');
    if (text && !el.title) el.title = text;
    // A helper line only where the label sits above the field: a field in a toolbar row keeps its height.
    const above = (() => {                               // by where they are drawn: a label beside its field is a toolbar
      if (!wrap || !label || label.contains(el) || el.type === 'checkbox' || el.type === 'radio') return false;
      const a = label.getBoundingClientRect(), b = el.getBoundingClientRect();
      if (!a.width || !b.width) return getComputedStyle(wrap).flexDirection === 'column' || getComputedStyle(label).display === 'block';      // not shown yet: go by its style
      return a.bottom <= b.top + 3 && b.width >= 90;
    })();
    const stacked = above;
    if (stacked && (info.help || range)) {
      field.hint = h('small', { class: 'ug-ui ug-hint', id: `ug-hint-${el.id}` }, info.help || '', info.help && range ? ' ' : '', range ? h('span', { class: 'ug-range' }, range) : null);
      el.after(field.hint);
      el.setAttribute('aria-describedby', [el.getAttribute('aria-describedby'), field.hint.id].filter(Boolean).join(' '));
      field.helpText = field.hint.innerHTML;
    }
    if (wrap) {
      wrap.classList.add('ug-field');
      if (info.advanced) wrap.classList.add('ug-advanced');
      field.reset = h('button', { type: 'button', class: 'ug-ui ug-reset', hidden: true, onclick: (e) => { e.preventDefault(); e.stopPropagation(); reset(field); } }, '↺');
      (label && !label.contains(el) ? label : wrap).append(field.reset);
    }
    // What the page itself sets while it starts (the camera it found, a stored choice) is the starting point, not a
    // change: the default is what the field holds once the page has settled, unless the user was quicker.
    const mine = (e) => { if (e.isTrusted) field.touched = true; check(field); };
    el.addEventListener('input', mine);
    el.addEventListener('change', mine);
    if (!settled) unsettled.push(field);
    el.addEventListener('blur', () => check(field, true));
  }

  let settled = false;
  const unsettled = [];
  function settle() {
    settled = true;
    for (const field of unsettled) if (!field.touched) field.def = valueOf(field.el);
    unsettled.length = 0;
    for (const field of fields) { field.changed = undefined; check(field); }
  }

  function reset(field) {
    const { el } = field;
    if (el.type === 'checkbox' || el.type === 'radio') el.checked = field.def; else el.value = field.def;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    check(field);
  }

  function check(field, said = false) {
    const { el, wrap } = field;
    const changed = !sameValue(valueOf(el), field.def);
    // A value between two steps is fine here: the pages' steps are for the arrow keys. What is said is a value out of
    // range or of the wrong kind, and only once the user has been in the field.
    const v = el.validity;
    const wrong = el.willValidate && (v.rangeUnderflow || v.rangeOverflow || v.typeMismatch || v.patternMismatch || v.badInput || v.tooLong || (v.valueMissing && said));
    const invalid = Boolean(wrong && (said || field.touched));
    if (field.changed === changed && field.invalid === invalid) return;
    field.changed = changed; field.invalid = invalid;
    wrap?.classList.toggle('ug-changed', changed);
    wrap?.classList.toggle('ug-invalid', invalid);
    if (field.reset) {
      field.reset.hidden = !changed;
      field.reset.title = `Changed. Back to the default: ${field.def === '' ? 'empty' : field.def === true ? 'on' : field.def === false ? 'off' : field.def}`;
      field.reset.setAttribute('aria-label', `Reset ${field.name} to its default`);
    }
    if (field.hint) {                                   // the error takes the helper line's place
      if (invalid) field.hint.textContent = el.validationMessage; else field.hint.innerHTML = field.helpText;
      field.hint.classList.toggle('ug-error', invalid);
    }
    el.setAttribute('aria-invalid', invalid ? 'true' : 'false');
    summarise();
  }

  let summaryTimer = 0;
  function summarise() {
    clearTimeout(summaryTimer);
    summaryTimer = setTimeout(() => {
      const changed = fields.filter(f => f.changed && f.el.isConnected);
      for (const tab of document.querySelectorAll(TABS)) tab.classList.toggle('ug-tab-changed', changed.some(f => f.tab === tab));
      for (const box of document.querySelectorAll('.ug-section')) {
        const count = changed.filter(f => box.contains(f.el)).length;
        const badge = box.querySelector(':scope > .ug-count, :scope > * > .ug-count');
        if (badge) { badge.textContent = count ? `${count} changed` : ''; badge.hidden = !count; }
      }
      for (const box of document.querySelectorAll('.ug-has-advanced')) {      // a changed setting is never folded away
        box.classList.toggle('ug-keep-open', changed.some(f => f.info.advanced && box.contains(f.el)));
      }
      if (pill) {
        pill.querySelector('b').textContent = changed.length ? `${changed.length} changed` : '';
        pill.classList.toggle('ug-some', changed.length > 0);
        pill.title = `Settings of this page: search, see what is changed, reset${changed.length ? ` (${changed.length} differ from the default)` : ''}. Key: /`;
      }
      if (finder) renderFinder();
    }, 60);
  }

  // groups: a line under the heading, the count of changed settings, and the advanced fold
  function addSections() {
    const texts = help.sections || {};
    for (const heading of document.querySelectorAll('h2, h3, h4, legend, .card-title, .section-title, .panel-title')) {
      if (heading.dataset.ug || heading.closest('.ug-ui')) continue;
      heading.dataset.ug = '1';
      const about = texts[clean(heading.textContent)] || Object.entries(texts).find(([name]) => words(name) === words(heading.textContent))?.[1];
      const box = heading.closest('.card, section, fieldset, .panel, .group, .config-section') || heading.parentElement;
      if (!box || box === document.body) continue;
      const holds = fields.some(f => box.contains(f.el));
      if (!about && !holds) continue;
      box.classList.add('ug-section');
      if (holds) heading.append(h('span', { class: 'ug-ui ug-count', hidden: true }));
      if (about) {                                        // a line of its own only where the heading has one; in a header bar it is the tooltip
        const row = getComputedStyle(heading.parentElement);
        const inBar = row.display.includes('grid') || (row.display.includes('flex') && !row.flexDirection.startsWith('column'));
        if (inBar) { if (!heading.title) heading.title = about; heading.classList.add('ug-has-tip'); }
        else heading.after(h('p', { class: 'ug-ui ug-about' }, about));
      }
    }
    const advanced = fields.filter(f => f.info.advanced && f.wrap);
    const boxes = new Set(advanced.map(f => f.wrap.closest('.ug-section, .tab-panel, form') || f.wrap.parentElement));
    for (const box of boxes) {
      if (!box || box.dataset.ugAdvanced) continue;
      box.dataset.ugAdvanced = '1';
      box.classList.add('ug-has-advanced');
      const mine = advanced.filter(f => box.contains(f.el));
      const toggle = h('button', { type: 'button', class: 'ug-ui ug-more', 'aria-expanded': 'false', onclick: () => {
        const open = !box.classList.contains('ug-open');
        box.classList.toggle('ug-open', open);
        toggle.setAttribute('aria-expanded', String(open));
        toggle.firstChild.textContent = open ? '▾ ' : '▸ ';
      } }, '▸ ', `Advanced settings (${mine.length})`, h('small', {}, mine.slice(0, 4).map(f => f.name).join(', ') + (mine.length > 4 ? ' …' : '')));
      const last = mine[mine.length - 1].wrap;
      (last.parentElement === box ? last : last.parentElement).after(toggle);
    }
  }

  // tabs: what each is for, and the one that was open last
  function addTabs() {
    const bars = [...new Set([...document.querySelectorAll(ANYTAB)].filter(t => !t.closest('.ug-ui')).map(t => t.parentElement))];
    for (const [number, bar] of bars.entries()) {
      if (bar.dataset.ug) continue;
      bar.dataset.ug = '1';
      const tabs = [...bar.querySelectorAll(ANYTAB)].filter(t => t.parentElement === bar);
      const about = h('p', { class: 'ug-ui ug-tab-about', role: 'note' });
      const say = () => {
        const active = tabs.find(t => t.classList.contains('active')) || tabs.find(t => t.getAttribute('aria-selected') === 'true') || tabs[0];
        const text = (active && help.tabs?.[tabKey(active)]) || '';
        about.textContent = text;
        about.hidden = !text;
        if (active?.dataset.tab) keep(`tab.${PAGE}.${number}`, active.dataset.tab);
      };
      for (const tab of tabs) {
        const text = help.tabs?.[tabKey(tab)];
        if (text && !tab.title) tab.title = text;
        tab.addEventListener('click', () => setTimeout(say, 30));
      }
      if (tabs.some(t => help.tabs?.[tabKey(t)])) bar.after(about);
      const last = pref(`tab.${PAGE}.${number}`, '');
      const again = last && tabs.find(t => t.dataset.tab === last && !t.disabled);
      if (again && !again.classList.contains('active') && !location.hash) again.click();
      setTimeout(say, 60);
    }
  }

  // the finder: every setting of the page
  let pill = null, finder = null, onlyChanged = false;
  function reveal(field) {
    closeFinder();
    if (field.tab && !field.tab.classList.contains('active')) field.tab.click();
    const box = field.wrap?.closest('.ug-has-advanced');
    if (field.info.advanced && box && !box.classList.contains('ug-open')) box.querySelector(':scope .ug-more')?.click();
    setTimeout(() => {
      const target = field.wrap || field.el;
      for (let node = target.parentElement; node; node = node.parentElement) if (node.tagName === 'DETAILS') node.open = true;
      target.scrollIntoView({ block: 'center', behavior: 'smooth' });
      target.classList.add('ug-flash');
      setTimeout(() => target.classList.remove('ug-flash'), 2200);
      field.el.focus({ preventScroll: true });
      if (!field.el.offsetParent) toast(`"${field.name}" is not shown right now: it belongs to a mode or a view that is not active.`);
    }, 80);
  }
  function toast(text) {
    const note = h('div', { class: 'ug-ui ug-toast', role: 'status' }, text);
    document.body.append(note);
    setTimeout(() => note.remove(), 4200);
  }
  function closeFinder() { finder?.remove(); finder = null; pill?.setAttribute('aria-expanded', 'false'); }
  function renderFinder() {
    const list = finder.querySelector('.ug-list'), needle = words(finder.querySelector('.ug-search').value);
    const live = fields.filter(f => f.el.isConnected);
    const shown = live.filter(f => (!onlyChanged || f.changed) && (!needle || matches(words(`${f.name} ${f.info.help || ''} ${f.tab?.textContent || ''} ${f.el.id}`), needle)));
    const changed = live.filter(f => f.changed);
    finder.querySelector('.ug-only').setAttribute('aria-pressed', String(onlyChanged));
    finder.querySelector('.ug-only').textContent = `Changed (${changed.length})`;
    finder.querySelector('.ug-reset-all').disabled = !changed.length;
    list.replaceChildren(...(shown.length ? shown.slice(0, 80).map(f => h('button', { type: 'button', class: `ug-row${f.changed ? ' is-changed' : ''}`, onclick: () => reveal(f) },
      h('span', { class: 'ug-row-name' }, f.name, f.info.advanced ? h('i', {}, 'advanced') : null, f.tab ? h('i', {}, clean(f.tab.textContent)) : null),
      h('span', { class: 'ug-row-value' }, f.el.type === 'checkbox' ? (f.el.checked ? 'on' : 'off') : f.el.tagName === 'SELECT' ? clean(f.el.selectedOptions[0]?.textContent) : String(f.el.value).slice(0, 24) || '—'),
      f.info.help ? h('small', {}, f.info.help) : null))
      : [h('p', { class: 'ug-none' }, onlyChanged ? 'No setting differs from its default.' : 'No setting matches.')]));
  }
  function openFinder() {
    if (finder) return closeFinder();
    const search = h('input', { type: 'text', class: 'ug-search', role: 'searchbox', autocomplete: 'off', spellcheck: 'false', placeholder: 'Find a setting…', 'aria-label': 'Find a setting of this page', oninput: () => renderFinder() });
    const toggle = (key, text, title, on) => h('label', { class: 'ug-switch', title }, h('input', { type: 'checkbox', checked: on, onchange: (e) => { keep(key, e.target.checked ? '1' : '0'); applyPrefs(); } }), text);
    finder = h('div', { class: 'ug-ui ug-finder', role: 'dialog', 'aria-label': 'Settings of this page' },
      h('header', {}, search, h('button', { type: 'button', title: 'Close (Esc)', onclick: closeFinder }, '✕')),
      h('div', { class: 'ug-tools' },
        h('button', { type: 'button', class: 'ug-only', 'aria-pressed': 'false', title: 'Only the settings that differ from the default', onclick: () => { onlyChanged = !onlyChanged; renderFinder(); } }, 'Changed'),
        h('button', { type: 'button', class: 'ug-reset-all', title: 'Every setting of this page back to its default', onclick: () => { fields.filter(f => f.changed && f.el.isConnected).forEach(reset); } }, 'Reset all'),
        toggle('hints', 'Explanations', 'The line under a field that says what it does', pref('hints', '1') === '1'),
        toggle('advanced', 'Advanced', 'Show the rarely needed settings everywhere', pref('advanced', '0') === '1')),
      help.about ? h('p', { class: 'ug-page-about' }, help.about) : null,
      h('div', { class: 'ug-list' }));
    finder.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.preventDefault(); closeFinder(); pill.focus(); }
      if (e.key === 'Enter' && e.target === search) finder.querySelector('.ug-row')?.click();
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        const rows = [...finder.querySelectorAll('.ug-row')], at = rows.indexOf(document.activeElement);
        const next = rows[e.key === 'ArrowDown' ? at + 1 : at - 1];
        e.preventDefault();
        (next || (e.key === 'ArrowUp' ? search : rows[0]))?.focus();
      }
    });
    document.body.append(finder);
    pill.setAttribute('aria-expanded', 'true');
    renderFinder();
    search.focus();
  }
  function applyPrefs() {
    document.documentElement.classList.toggle('ug-no-hints', pref('hints', '1') !== '1');
    document.documentElement.classList.toggle('ug-all-advanced', pref('advanced', '0') === '1');
  }

  function scan() {
    for (const el of document.querySelectorAll('input[id], select[id], textarea[id]')) addField(el);
    addSections();
    addTabs();
    for (const field of fields) check(field);
    if (!pill && fields.length >= 3) {
      pill = h('button', { type: 'button', class: 'ug-ui ug-pill', 'aria-haspopup': 'dialog', 'aria-expanded': 'false', onclick: openFinder },
        h('span', { 'aria-hidden': 'true' }, '⚙'), 'Settings', h('b', {}));
      document.body.append(pill);
      const lift = () => {                               // a page's own status bar along the foot stays readable
        pill.style.bottom = '';
        const under = document.elementsFromPoint(innerWidth - 60, innerHeight - 12).find(e => !e.closest('.ug-ui') && e !== document.body && e !== document.documentElement);
        const bar = under && [...(function* () { for (let n = under; n && n !== document.body; n = n.parentElement) yield n; })()].find(n => { const r = n.getBoundingClientRect(); return r.height <= 44 && r.width >= innerWidth * 0.6 && r.bottom >= innerHeight - 2; });
        if (bar) pill.style.bottom = `${Math.round(bar.getBoundingClientRect().height) + 8}px`;
      };
      setTimeout(lift, 300);
      window.addEventListener('resize', lift);
    }
    summarise();
  }

  async function startPage() {
    help = { tabs: {}, sections: {}, fields: {}, ...(await helpFor(PAGE)) };
    applyPrefs();
    scan();
    setTimeout(settle, 1600);
    let scheduled = false;
    new MutationObserver(mutations => {                 // fields a page makes later (lists, dialogs) join in
      if (scheduled || !mutations.some(m => [...m.addedNodes].some(n => n.nodeType === 1 && !n.classList?.contains('ug-ui') && (n.matches?.('input,select,textarea') || n.querySelector?.('input[id],select[id],textarea[id],[data-tab]'))))) return;
      scheduled = true;
      setTimeout(() => { scheduled = false; scan(); }, 150);
    }).observe(document.body, { subtree: true, childList: true });
    setInterval(() => { for (const field of fields) check(field); }, 1500);      // values a page sets by itself (a loaded profile)
    document.addEventListener('keydown', (e) => {
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable;
      if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && pill) { e.preventDefault(); openFinder(); }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {          // the shell's palette, where there is a shell
        try { if (window.parent !== window && window.parent.pyontrustGuide?.palette) { e.preventDefault(); window.parent.pyontrustGuide.palette(); } } catch { /* framed by another site */ }
      }
    });
    document.addEventListener('mousedown', (e) => { if (finder && !finder.contains(e.target) && !pill.contains(e.target)) closeFinder(); });
    const wanted = (() => { try { const v = JSON.parse(sessionStorage.getItem(PREF + 'reveal') || 'null'); sessionStorage.removeItem(PREF + 'reveal'); return v; } catch { return null; } })();
    if (wanted?.page === PAGE) setTimeout(() => api.show(wanted), 400);
  }

  const api = {
    /** {tab} or {field}: what the shell's palette asks a page to show. */
    show({ tab, field }) {
      if (tab) document.querySelector(`${TABS}[data-tab="${CSS.escape(tab)}"]`)?.click();
      const found = field && fields.find(f => f.el.id === field);
      if (found) reveal(found);
    },
    /** For the shell, whose header holds the Settings button: how many settings are changed (null: too few to need it). */
    changed: () => (pill ? fields.filter(f => f.changed && f.el.isConnected).length : null),
    finder: () => { if (pill) openFinder(); },
    fields: () => fields.map(f => ({ id: f.el.id, name: f.name, changed: Boolean(f.changed), advanced: Boolean(f.info.advanced) })),
  };
  window.pyontrustGuide = api;

  // ─────────────────────────────────────────────────────────────── the shell ──
  function startShell() {
    const nav = document.querySelector('.tool-nav'), frame = document.getElementById('tool-frame');
    const links = [...nav.querySelectorAll('a[data-tool]')];
    const groupOf = link => { for (let n = link.previousElementSibling; n; n = n.previousElementSibling) if (n.classList.contains('nav-heading')) return n.textContent.trim(); return ''; };
    const tools = links.map(link => ({ tool: link.dataset.tool, name: link.dataset.title || link.textContent.trim(), short: clean(link.querySelector('span:not(.nav-icon)')?.textContent || link.textContent),
      about: link.dataset.description || '', icon: link.querySelector('.nav-icon')?.textContent || '', group: groupOf(link), href: link.getAttribute('href'), link }));
    for (const t of tools) if (!t.link.title) t.link.title = `${t.name}: ${t.about}`;
    const current = () => (location.hash.replace(/^#\/?/, '') || document.getElementById('app-shell').dataset.defaultTool);
    const recent = () => { try { return JSON.parse(pref('recent', '[]')).filter(t => t !== document.getElementById('app-shell').dataset.defaultTool && tools.some(x => x.tool === t)); } catch { return []; } };
    const visited = () => { const now = current(); if (tools.some(t => t.tool === now)) keep('recent', JSON.stringify([now, ...recent().filter(t => t !== now)].slice(0, 6))); };
    window.addEventListener('hashchange', visited);
    visited();
    const go = (tool, show) => {
      closeOverlay();
      const same = current() === tool;
      if (show) { try { sessionStorage.setItem(PREF + 'reveal', JSON.stringify({ page: { diag: 'diagnostic' }[tool] || tool, ...show })); } catch { /* none */ } }
      if (!same) { location.hash = tool; return; }
      try { sessionStorage.removeItem(PREF + 'reveal'); frame.contentWindow.pyontrustGuide?.show(show || {}); } catch { /* the page is still loading */ }
    };

    // the tool list: icons and names, or icons only; its right edge gives it any width. Kept between visits
    const SYMBOL = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 4h18v16H3zM9 4v16M13 9l3 3-3 3"/></svg>';
    const side = document.getElementById('app-sidebar'), rail = h('button', { type: 'button', class: 'ug-ui ug-rail' });
    const edge = h('div', { class: 'ug-ui ug-rail-edge', role: 'separator', tabindex: '0', 'aria-orientation': 'vertical', 'aria-label': 'Width of the tool list', title: 'Drag to resize. Double click: usual width' });
    let railWidth = Number(pref('railWidth', '0')) || 0;
    const setRail = (on, save = true) => {
      document.body.classList.toggle('ug-rail-on', on);
      if (railWidth && !on) document.body.style.setProperty('--sidebar-w', `${railWidth}px`); else document.body.style.removeProperty('--sidebar-w');
      rail.title = on ? 'Show the names of the tools' : 'Show only the icons';
      rail.setAttribute('aria-label', rail.title);
      rail.setAttribute('aria-expanded', String(!on));
      if (save) { keep('rail', on ? '1' : '0'); keep('railWidth', String(railWidth)); }
    };
    const resizeRail = px => { if (px >= 110) railWidth = Math.min(320, Math.round(px)); setRail(px < 110); };
    rail.innerHTML = SYMBOL + '<span>Collapse</span>';
    rail.onclick = () => setRail(!document.body.classList.contains('ug-rail-on'));
    edge.onpointerdown = event => { event.preventDefault(); edge.setPointerCapture(event.pointerId); };
    edge.onpointermove = event => { if (edge.hasPointerCapture(event.pointerId)) resizeRail(event.clientX - side.getBoundingClientRect().left); };
    edge.ondblclick = () => { railWidth = 0; setRail(false); };
    edge.onkeydown = event => {
      const by = { ArrowLeft: -10, ArrowRight: 10 }[event.key];
      if (!by) return;
      event.preventDefault();
      resizeRail(document.body.classList.contains('ug-rail-on') && by > 0 ? 110 : side.getBoundingClientRect().width + by);
    };
    side?.querySelector('.tool-nav')?.before(rail);
    side?.append(edge);
    setRail(pref('rail', '0') === '1', false);

    // the launcher and the palette share one overlay
    let overlay = null, index = null;
    function closeOverlay() { overlay?.remove(); overlay = null; }
    const card = t => h('button', { type: 'button', class: `ug-card${t.tool === current() ? ' is-current' : ''}${t.link.classList.contains('is-lacking') ? ' is-lacking' : ''}`, onclick: () => go(t.tool) },
      h('span', { class: 'ug-card-icon', 'aria-hidden': 'true' }, t.icon), h('span', {}, h('b', {}, t.name), h('small', {}, t.about), t.link.querySelector('.nav-needs') ? h('em', {}, t.link.querySelector('.nav-needs').textContent) : null));
    function launcher() {
      if (overlay) return closeOverlay();
      const filter = h('input', { type: 'text', class: 'ug-search', role: 'searchbox', autocomplete: 'off', spellcheck: 'false', placeholder: 'Filter tools…', 'aria-label': 'Filter tools', oninput: () => draw() });
      const body = h('div', { class: 'ug-launch-body' });
      const draw = () => {
        const needle = words(filter.value), hit = t => !needle || matches(words(`${t.name} ${t.short} ${t.about} ${t.group}`), needle);
        const groups = [...new Set(tools.map(t => t.group))];
        const last = recent().map(r => tools.find(t => t.tool === r)).filter(t => t && hit(t));
        body.replaceChildren(...[
          !needle && last.length > 1 ? h('section', {}, h('h3', {}, 'Recently used'), h('div', { class: 'ug-cards' }, last.slice(0, 4).map(card))) : null,
          ...groups.map(g => { const mine = tools.filter(t => t.group === g && hit(t)); return mine.length ? h('section', {}, h('h3', {}, g), h('div', { class: 'ug-cards' }, mine.map(card))) : null; }),
        ].filter(Boolean));
        if (!body.children.length) body.append(h('p', { class: 'ug-none' }, 'No tool matches. Ctrl+K also searches the tabs and settings of every tool.'));
      };
      overlay = h('div', { class: 'ug-ui ug-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'All tools', onmousedown: (e) => { if (e.target === overlay) closeOverlay(); } },
        h('div', { class: 'ug-box ug-launch' }, h('header', {}, h('b', {}, 'All tools'), filter, h('button', { type: 'button', class: 'icon-button', title: 'Close (Esc)', onclick: closeOverlay }, '✕')), body,
          h('footer', {}, 'Ctrl+K searches tools, their tabs and their settings. In a tool, "/" finds a setting of that page.')));
      overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeOverlay(); if (e.key === 'Enter' && e.target === filter) body.querySelector('.ug-card')?.click(); });
      document.body.append(overlay);
      draw();
      filter.focus();
    }

    /** Tools, their tabs and their fields: read once from the pages and their help files. */
    async function buildIndex() {
      const entries = tools.map(t => ({ kind: 'Tool', name: t.name, about: t.about, where: t.group, find: words(`${t.name} ${t.short} ${t.about} ${t.group}`), run: () => go(t.tool), rank: 0 }));
      await Promise.all(tools.map(async t => {
        const page = { diag: 'diagnostic' }[t.tool] || t.tool;
        const [info, html] = await Promise.all([helpFor(page), fetch(t.href).then(r => r.ok ? r.text() : '').catch(() => '')]);
        const doc = new DOMParser().parseFromString(html, 'text/html');
        for (const tab of doc.querySelectorAll('[data-tab]')) {
          const about = info.tabs?.[tab.dataset.tab] || '';
          entries.push({ kind: 'Tab', name: clean(tab.textContent), about, where: t.name, find: words(`${tab.textContent} ${about} ${t.short}`), run: () => go(t.tool, { tab: tab.dataset.tab }), rank: 1 });
        }
        for (const el of doc.querySelectorAll('input[id], select[id], textarea[id]')) {
          if (SKIP.has(el.type)) continue;
          const label = doc.querySelector(`label[for="${el.id}"]`) || el.closest('label') || (el.previousElementSibling?.tagName === 'LABEL' ? el.previousElementSibling : null);
          const name = clean(labelText(label) || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '');
          const about = info.fields?.[el.id]?.help || '';
          if (!name && !about) continue;
          const panel = el.closest('.tab-panel'), tab = panel?.id.replace(/^(tab|panel)-/, '');
          const tabName = tab ? clean(doc.querySelector(`[data-tab="${tab}"]`)?.textContent) : '';
          entries.push({ kind: 'Setting', name: name || el.id, about, where: [t.name, tabName].filter(Boolean).join(' › '), find: words(`${name} ${about} ${t.short} ${tabName}`), run: () => go(t.tool, { tab, field: el.id }), rank: 2 });
        }
      }));
      return entries;
    }
    function palette() {
      if (overlay) closeOverlay();
      const input = h('input', { type: 'text', class: 'ug-search', role: 'searchbox', autocomplete: 'off', spellcheck: 'false', placeholder: 'Go to a tool, a tab or a setting…', 'aria-label': 'Go to a tool, a tab or a setting', oninput: () => draw() });
      const list = h('div', { class: 'ug-results', role: 'listbox' });
      let at = 0, shown = [];
      const draw = () => {
        const needle = words(input.value), all = index || [];
        shown = (needle ? all.filter(e => matches(e.find, needle)).sort((a, b) => (b.name.toLowerCase().startsWith(needle) - a.name.toLowerCase().startsWith(needle)) || a.rank - b.rank)
          : [...recent().map(r => all.find(e => e.kind === 'Tool' && e.name === tools.find(t => t.tool === r)?.name)).filter(Boolean), ...all.filter(e => e.kind === 'Tool')].filter((e, i, a) => a.indexOf(e) === i)).slice(0, 40);
        at = Math.min(at, Math.max(0, shown.length - 1));
        list.replaceChildren(...(shown.length ? shown.map((e, i) => h('button', { type: 'button', role: 'option', class: 'ug-result', 'aria-selected': String(i === at), onclick: () => e.run(), onmousemove: () => { if (at !== i) { at = i; mark(); } } },
          h('i', { class: `ug-kind ug-kind-${e.kind.toLowerCase()}` }, e.kind), h('span', {}, h('b', {}, e.name), e.about ? h('small', {}, e.about) : null), h('em', {}, e.where)))
          : [h('p', { class: 'ug-none' }, index ? 'Nothing matches.' : 'Reading the tools…')]));
      };
      const mark = () => [...list.children].forEach((row, i) => { row.setAttribute?.('aria-selected', String(i === at)); if (i === at) row.scrollIntoView?.({ block: 'nearest' }); });
      overlay = h('div', { class: 'ug-ui ug-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Go to', onmousedown: (e) => { if (e.target === overlay) closeOverlay(); } },
        h('div', { class: 'ug-box ug-palette' }, h('header', {}, input, h('kbd', {}, 'Esc')), list));
      overlay.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); closeOverlay(); }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); at = (at + (e.key === 'ArrowDown' ? 1 : shown.length - 1)) % Math.max(1, shown.length); mark(); }
        if (e.key === 'Enter') { e.preventDefault(); shown[at]?.run(); }
      });
      document.body.append(overlay);
      draw();
      input.focus();
      if (!index) buildIndex().then(entries => { index = entries; if (overlay?.contains(list)) draw(); });
    }
    api.palette = palette;
    api.launcher = launcher;

    const actions = document.querySelector('.workspace-actions');
    actions?.prepend(
      h('button', { type: 'button', class: 'ug-ui ug-go', title: 'Go to a tool, a tab or a setting (Ctrl+K)', onclick: palette }, h('span', { 'aria-hidden': 'true' }, '⌕'), ' Search ', h('kbd', {}, 'Ctrl K')),
      h('button', { type: 'button', class: 'icon-button ug-ui', title: 'All tools, with what each is for', 'aria-label': 'All tools', onclick: launcher }, '▦'));
    // the settings of the page that is shown: in the header, where the button covers nothing of the page
    const settings = h('button', { type: 'button', class: 'ug-ui ug-go', hidden: true, onclick: () => { try { frame.contentWindow.pyontrustGuide.finder(); } catch { /* the page is still loading */ } } },
      h('span', { 'aria-hidden': 'true' }, '⚙'), ' Settings ', h('b', {}));
    actions?.prepend(settings);                             // first: the others stay in place when it comes and goes
    const readSettings = () => {
      let changed = null;
      try { changed = frame.contentWindow.pyontrustGuide?.changed?.() ?? null; } catch { /* a page of another origin */ }
      settings.hidden = changed === null;
      settings.querySelector('b').textContent = changed ? `${changed} changed` : '';
      settings.title = `Settings of this page: search, see what is changed, reset${changed ? ` (${changed} differ from the default)` : ''}. Key: /`;
    };
    frame.addEventListener('load', readSettings);
    setInterval(readSettings, 1000);
    document.addEventListener('keydown', (e) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); palette(); } });
  }

  const start = () => { try { inShell ? startShell() : startPage(); } catch (error) { console.warn('pyontrust guide:', error); } };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true }); else start();
})();
