// USB analyser: chooses where the capture comes from, shows its transfers, devices and mistakes. All data comes from /usb/api/*.
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const ui = { turn: -1, rows: [], devices: [], findings: [], events: [], sel: -1, timer: 0, status: {} };
const MOST = 1500;                                      // rows in the table at once

async function api(path, body, raw) {
  const r = await fetch(`/usb/api/${path}`, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': raw ? 'application/octet-stream' : 'application/json' }, body: raw ? body : JSON.stringify(body) });
  let d = {};
  try { d = await r.json(); } catch { /* no JSON */ }
  if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}
function toast(text, kind = 'err') {
  const t = document.createElement('div');
  t.className = `toast ${kind}`; t.textContent = text; t.addEventListener('click', () => t.remove());
  $('toasts').append(t); setTimeout(() => t.remove(), 12000);
}
const guard = (button, work) => button.addEventListener('click', async () => { button.disabled = true; try { await work(); } catch (e) { toast(e.message); } finally { button.disabled = false; } });
const time = s => (s < 1 ? `${(s * 1e3).toFixed(3)} ms` : `${s.toFixed(4)} s`);

document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.tab-btn').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.tab-panel').forEach(p => { p.hidden = p.id !== `tab-${b.dataset.tab}`; });
  if (b.dataset.tab === 'wire') instruments();
}));

// ── where it comes from ────────────────────────────────────────────────
function liveState(d) {
  const keep = $('usb-device').value;
  if (d.devices) {
    $('usb-device').innerHTML = '<option value="0:0">All devices</option>' + d.devices.map(x => `<option value="${x.bus}:${x.dev}">${esc(x.hub ? `Hub ${x.name}` : x.name)} — ${esc(x.id)}, ${esc(x.speed)} Mbit/s, bus ${x.bus} address ${x.dev}</option>`).join('');
    if ([...$('usb-device').options].some(o => o.value === keep)) $('usb-device').value = keep;
  }
  $('live-start').disabled = !d.live.ready; $('live-start').title = d.live.ready ? '' : d.live.why;
  $('live-unlock').hidden = !d.live.can_fix;
  $('live-why').textContent = d.live.ready ? 'All that goes to and from the device is recorded, also what is typed on a keyboard.' : `${d.live.why}${d.live.can_fix ? ' Turning it on asks for your password; it lasts until the next restart.' : ''}`;
}
let asked = false;
async function instruments() {
  if (asked) return; asked = true;
  try {
    const d = await (await fetch('/waveforms/api/devices')).json();
    $('wire-device').innerHTML = d.devices?.length ? d.devices.map(x => `<option value="${x.index}">${esc(x.name)} ${esc(x.serial)}</option>`).join('') : '<option value="-1">none found</option>';
  } catch { asked = false; }
}
guard($('live-unlock'), async () => { liveState(await api('live/unlock', {})); });
guard($('live-start'), async () => { const [bus, dev] = $('usb-device').value.split(':').map(Number); await api('live/start', { bus, dev }); await poll(); });
guard($('wire-start'), async () => { await api('wire/start', { device_index: Number($('wire-device').value), dp: Number($('wire-dp').value), dm: Number($('wire-dm').value), speed: $('wire-speed').value, seconds: Number($('wire-seconds').value) }); await poll(); });
guard($('usb-stop'), async () => { await api('stop', {}); await poll(); });
guard($('usb-example'), async () => { await api('example', {}); await poll(); });
$('usb-file').addEventListener('change', async e => { const f = e.target.files[0]; if (!f) return; try { await api(`open?name=${encodeURIComponent(f.name)}`, f, true); await poll(); } catch (x) { toast(x.message); } e.target.value = ''; });

// ── the capture ────────────────────────────────────────────────────────
async function poll() {
  clearTimeout(ui.timer);
  let more = false;
  try {
    let d = await api(`rows?start=${ui.rows.length}`);
    if (d.turn !== ui.turn) { Object.assign(ui, { turn: d.turn, rows: [], sel: -1 }); d = await api('rows?start=0'); detail(); }
    ui.rows.push(...d.rows); Object.assign(ui, { devices: d.devices, findings: d.findings, events: d.events, status: d });
    more = ui.rows.length < d.total;
    draw();
    if (more || d.running) ui.timer = setTimeout(poll, more ? 0 : 700);
  } catch (e) { $('run-state').textContent = e.message; $('run-state').className = 'chip bad'; }
}
const idle = r => !r.error && (r.packets === 0 || (!r.length && r.type !== 'control'));
function wanted() {
  const words = $('usb-filter').value.toLowerCase().split(/\s+/).filter(Boolean), bad = $('only-bad').checked, no = $('no-idle').checked;
  return ui.rows.filter(r => (!bad || r.level === 'bad') && (!no || !idle(r) || r.level === 'bad') && (r.status !== -115 || !no) && (!words.length || words.every(w => text(r).includes(w))));
}
const text = r => (r._t ||= `${r.bus}.${r.dev} ep${r.ep} ${r.in ? 'in' : 'out'} ${r.type} ${r.text} ${r.error} ${r.data.replace(/../g, '$& ')}`.toLowerCase());
function draw() {
  const s = ui.status, chip = $('run-state'), some = ui.rows.length > 0;
  chip.textContent = s.error ? `Stopped: ${s.error}` : s.running ? `Listening to ${s.name} · ${ui.rows.length} transfers` : s.source ? `${s.name} · ${ui.rows.length} transfers${s.speed && s.speed !== 'auto' ? `, ${s.speed} speed` : ''}` : 'Nothing captured yet';
  chip.className = `chip ${s.error ? 'bad' : s.running ? 'busy' : ''}`;
  $('run-note').textContent = [s.note, ...ui.events.slice(-1).map(e => `${e.text} at ${time(e.t)}`)].filter(Boolean).join(' · ');
  $('usb-stop').hidden = !s.running; $('usb-save').hidden = !some || s.running; $('result').hidden = !some;
  if (!some) return;
  $('findings').innerHTML = ui.findings.length ? ui.findings.map(f => `<button class="finding" type="button" data-row="${f.first}">✗ ${esc(f.text)} <small>${esc(f.where)}${f.count > 1 ? `, ${f.count} times` : ''}</small></button>`).join('') : '<span class="good">✓ No mistakes in this capture</span>';
  $('devices').innerHTML = `<table><thead><tr><th>Address</th><th>Device</th><th>Interfaces</th><th>Endpoints in use</th><th>In</th><th>Out</th><th>Mistakes</th></tr></thead><tbody>${ui.devices.map(d => `<tr><td>${d.bus}.${d.dev}</td><td>${esc(d.name || (d.dev === 0 ? 'before it has an address' : 'name not seen'))} <span class="muted">${esc(d.id || '')}</span></td><td>${esc([...new Set(d.interfaces.map(i => i.class))].join(', ') || '—')}</td><td>${esc(d.endpoints.map(e => `${e.address} ${e.type}`).join(', ') || '—')}</td><td>${d.bytes_in} B</td><td>${d.bytes_out} B</td><td>${d.errors ? `<span class="error">${d.errors}</span>` : '0'}</td></tr>`).join('')}</tbody></table>`;
  const list = wanted(), last = list.slice(0, MOST), box = $('rows'), end = box.scrollTop + box.clientHeight > box.scrollHeight - 30;
  $('shown').textContent = list.length > MOST ? `the first ${MOST} of ${list.length}: filter to see others` : `${list.length} of ${ui.rows.length}`;
  box.innerHTML = `<table><thead><tr><th>Time</th><th>Device</th><th>Endpoint</th><th>Kind</th><th>Bytes</th><th>What</th></tr></thead><tbody>${last.map(r => `<tr data-row="${r.n}" class="${r.level}${r.n === ui.sel ? ' sel' : ''}"><td class="num">${time(r.t)}</td><td class="keep">${r.dev == null ? '' : `${r.bus}.${r.dev}`}</td><td class="keep">${r.ep ?? ''} ${r.in ? '← in' : '→ out'}</td><td class="keep">${esc(r.type || '')}</td><td class="num">${r.length}</td><td class="text">${esc(r.text)}${r.error ? `<br><span class="${r.level === 'bad' ? 'error' : 'muted'}">${esc(r.error)}</span>` : ''}${r.naks > 1 && r.packets ? ` <span class="muted">after ${r.naks} times “not yet”</span>` : ''}</td></tr>`).join('')}</tbody></table>`;
  if (ui.status.running && end) box.scrollTop = box.scrollHeight;
}
function dump(hex) {
  const b = hex.match(/../g) || [];
  return Array.from({ length: Math.ceil(b.length / 16) }, (_, i) => { const p = b.slice(i * 16, i * 16 + 16); return `${(i * 16).toString(16).padStart(4, '0')}  ${p.join(' ').padEnd(47)}  ${p.map(x => { const c = parseInt(x, 16); return c > 31 && c < 127 ? String.fromCharCode(c) : '·'; }).join('')}`; }).join('\n');
}
function detail() {
  const r = ui.rows[ui.sel];
  if (!r) { $('detail').innerHTML = '<p class="muted">Choose a transfer to see what is in it.</p>'; return; }
  const row = (a, b) => (b === '' || b == null ? '' : `<dt>${esc(a)}</dt><dd>${esc(b)}</dd>`);
  $('detail').innerHTML = `<h3>${esc(r.text)}</h3>${r.error ? `<p class="status-line ${r.level === 'bad' ? 'err' : 'info'}">${esc(r.error)}</p>` : ''}<dl>${row('Time', time(r.t))}${row('Took', time(r.end - r.t))}${row('Device', r.dev == null ? '' : `${r.bus}.${r.dev}, endpoint ${r.ep} ${r.in ? 'in' : 'out'}, ${r.type}`)}${row('Bytes', r.length)}${row('Setup packet', r.setup)}${row('“Not yet” before it', r.naks || '')}</dl>
    ${r.parts.map(p => `<h4>${esc(p.type)} descriptor${p.cut ? ' (cut off)' : ''}</h4><dl>${p.rows.map(([a, b]) => row(a, b)).join('')}</dl>`).join('')}${r.data ? `<h4>Data</h4><pre>${esc(dump(r.data))}</pre>${r.length > 512 ? '<p class="muted">The first 512 bytes; the saved file has all.</p>' : ''}` : ''}`;
}
function choose(n, scroll) {
  ui.sel = n;
  if (scroll && !wanted().slice(0, MOST).some(r => r.n === n)) { $('usb-filter').value = ''; $('only-bad').checked = false; $('no-idle').checked = false; draw(); }
  document.querySelectorAll('#rows tr.sel').forEach(x => x.classList.remove('sel'));
  const tr = document.querySelector(`#rows tr[data-row="${n}"]`); tr?.classList.add('sel');
  if (scroll) tr?.scrollIntoView({ block: 'center' });
  detail();
}
$('rows').addEventListener('click', e => { const tr = e.target.closest('tr[data-row]'); if (tr) choose(Number(tr.dataset.row)); });
$('rows').addEventListener('keydown', e => {
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (!step) return; e.preventDefault();
  const list = wanted(), next = list[Math.max(0, Math.min(list.length - 1, list.findIndex(r => r.n === ui.sel) + step))]; if (next) { choose(next.n); document.querySelector('#rows tr.sel')?.scrollIntoView({ block: 'nearest' }); }
});
$('findings').addEventListener('click', e => { const b = e.target.closest('[data-row]'); if (b) choose(Number(b.dataset.row), true); });
for (const id of ['only-bad', 'no-idle']) $(id).addEventListener('change', draw);
$('usb-filter').addEventListener('input', draw);

api('state').then(d => { liveState(d); if (d.source) poll(); }).catch(e => toast(e.message));
