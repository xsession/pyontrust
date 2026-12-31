// USB-C Power Delivery: starts and stops listening, shows offers, contract, VBUS and messages. All data comes from /usbpd/api/*.
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const ui = { turn: -1, d: null, sel: -1, timer: 0 };

async function api(path, body, raw) {
  const r = await fetch(`/usbpd/api/${path}`, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': raw ? 'text/csv' : 'application/json' }, body: raw ? body : JSON.stringify(body) });
  let d = {};
  try { d = await r.json(); } catch { /* no JSON */ }
  if (!r.ok || d.ok === false) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}
function toast(text) {
  const t = document.createElement('div');
  t.className = 'toast err'; t.textContent = text; t.addEventListener('click', () => t.remove());
  $('toasts').append(t); setTimeout(() => t.remove(), 12000);
}
const guard = (button, work) => button.addEventListener('click', async () => { button.disabled = true; try { await work(); } catch (e) { toast(e.message); } finally { button.disabled = false; } });
const ms = s => `${(s * 1e3).toFixed(2)} ms`, volt = v => (v == null ? '—' : `${v.toFixed(2)} V`);

guard($('pd-start'), async () => {
  const probe = Number($('pd-probe').value);
  await api('start', { device_index: Number($('pd-device').value), cc_channel: Number($('pd-cc').value), vbus: probe > 0, vbus_probe: probe || 1, seconds: Number($('pd-seconds').value), threshold_v: Number($('pd-threshold').value) }); await poll();
});
guard($('pd-stop'), async () => { await api('stop', {}); await poll(); });
guard($('pd-example'), async () => { await api('example', {}); await poll(); });
$('pd-file').addEventListener('change', async e => { const f = e.target.files[0]; if (!f) return; try { await api(`open?name=${encodeURIComponent(f.name)}`, f, true); await poll(); } catch (x) { toast(x.message); } e.target.value = ''; });
let asked = false;
$('pd-device').addEventListener('focus', async () => {                       // looked up when it is wanted, not when the page opens
  if (asked) return; asked = true;
  try { const d = await (await fetch('/waveforms/api/devices')).json(); if (d.devices?.length) $('pd-device').innerHTML = d.devices.map(x => `<option value="${x.index}">${esc(x.name)} ${esc(x.serial)}</option>`).join(''); } catch { asked = false; }
});

async function poll() {
  clearTimeout(ui.timer);
  try {
    const d = await api('result');
    if (d.turn !== ui.turn) { ui.turn = d.turn; ui.sel = -1; $('pd-detail').innerHTML = '<p class="muted">Choose a message to see its content and its signal.</p>'; }
    ui.d = d; draw();
    if (d.running) ui.timer = setTimeout(poll, 500);
  } catch (e) { $('pd-state').textContent = e.message; $('pd-state').className = 'chip bad'; }
}
function draw() {
  const d = ui.d, r = d.result, chip = $('pd-state');
  chip.textContent = d.error ? `Stopped: ${d.error}` : d.running && !d.ready ? 'Opening the device…' : d.running ? `Listening · ${r?.messages.length || 0} messages` : r ? `${d.name} · ${r.messages.length} messages` : 'Nothing captured yet';
  chip.className = `chip ${d.error ? 'bad' : d.running ? 'busy' : ''}`;
  $('pd-start').hidden = d.running; $('pd-stop').hidden = !d.running; $('pd-result').hidden = !r || (d.error && !r.messages.length);
  $('pd-note').textContent = [d.note, r && r.now.seconds > 0 && `CC rests at ${r.now.cc.toFixed(2)} V: ${r.now.cc_text}`].filter(Boolean).join(' · ');
  if (!r) return;
  const c = r.contract;
  $('contract').innerHTML = c ? `<p class="agreed">${volt(c.v)} <small>at up to ${c.a == null ? '—' : `${c.a.toFixed(2)} A`}, ${c.w.toFixed(0)} W</small></p><p class="muted">${c.measured == null ? 'VBUS was not measured.' : `VBUS is at ${volt(c.measured)}.`}${c.took_ms ? ` The change took ${c.took_ms.toFixed(0)} ms.` : ''}${r.cable ? `<br>Cable: ${esc(r.cable)}` : ''}</p>` : `<p class="agreed"><small>${r.messages.length ? 'No contract yet: VBUS stays at 5 V' : d.running && !d.ready ? 'Opening the device. Do not plug in yet.' : d.running ? 'Listening. Plug the charger or the device in.' : 'No Power Delivery message was seen'}</small></p>`;
  $('pd-findings').innerHTML = r.findings.length ? r.findings.map(f => `<button type="button" class="finding ${f.level}" data-t="${f.t}">${f.level === 'bad' ? '✗' : '!'} ${esc(f.text)} <small>${ms(f.t)}</small></button>`).join('') : r.messages.length ? '<span class="good">✓ Nothing wrong was seen</span>' : '';
  const list = (rows, chosen) => `<table><thead><tr><th>#</th><th>Supply</th><th>Power</th><th></th></tr></thead><tbody>${rows.map((o, i) => `<tr class="${chosen === i + 1 ? 'chosen' : ''}"><td>${i + 1}</td><td>${esc(o.text)}</td><td>${o.w ? `${o.w.toFixed(0)} W` : '—'}</td><td class="muted">${chosen === i + 1 ? 'chosen' : ''} ${esc(o.flags.join(', '))}</td></tr>`).join('')}</tbody></table>`;
  $('offers').innerHTML = (r.offers.length ? list(r.offers, c?.place) : '<p class="muted">No offer was seen. It is sent right after plugging in: start listening first.</p>') + (r.needs.length ? `<h3>The device needs</h3>${list(r.needs)}` : '');
  $('vbus-now').textContent = r.now.vbus == null ? 'not measured' : `now ${volt(r.now.vbus)}`;
  vbus(r); rows(r);
}
function surface(canvas) {
  const q = canvas.getBoundingClientRect(), k = devicePixelRatio || 1; if (q.width < 40) return null;
  canvas.width = Math.round(q.width * k); canvas.height = Math.round(q.height * k);
  const g = canvas.getContext('2d'); g.scale(k, k); g.font = `11px ${css('--font-sans') || 'sans-serif'}`; return { g, w: q.width, h: q.height };
}
function axes(s, x0, x1, y0, y1, xt, yt) {
  const { g, w, h } = s, a = { x: 46, y: 8, w: w - 56, h: h - 30 }, X = v => a.x + (v - x0) / (x1 - x0 || 1) * a.w, Y = v => a.y + (1 - (v - y0) / (y1 - y0)) * a.h;
  g.strokeStyle = css('--border'); g.fillStyle = css('--fg-dim'); g.lineWidth = 0.5; g.textAlign = 'right'; g.textBaseline = 'middle';
  const step = (span, n) => { const p = 10 ** Math.floor(Math.log10(span / n)); return [1, 2, 5, 10].map(m => m * p).find(v => v >= span / n); };
  const sy = step(y1 - y0, 4); for (let v = Math.ceil(y0 / sy) * sy; v <= y1 + 1e-9; v += sy) { g.beginPath(); g.moveTo(a.x, Y(v)); g.lineTo(a.x + a.w, Y(v)); g.stroke(); g.fillText(yt(v), a.x - 5, Y(v)); }
  g.textAlign = 'center'; g.textBaseline = 'top'; const sx = step(x1 - x0 || 1, 7); for (let v = Math.ceil(x0 / sx) * sx; v <= x1 + 1e-12; v += sx) g.fillText(xt(v), X(v), a.y + a.h + 5);
  return { X, Y, a };
}
function curve(g, xs, ys, X, Y, color) { g.strokeStyle = color; g.lineWidth = 1.6; g.beginPath(); xs.forEach((x, i) => (i ? g.lineTo(X(x), Y(ys[i])) : g.moveTo(X(x), Y(ys[i])))); g.stroke(); }
function vbus(r) {
  const s = surface($('vbus-plot')); if (!s) return; const { t, v } = r.vbus;
  if (!t.length) { s.g.fillStyle = css('--fg-dim'); s.g.fillText('VBUS was not measured', 12, 24); return; }
  const end = t.at(-1), long = end > 2, p = axes(s, 0, end, 0, Math.max(6, ...v) * 1.08, x => (long ? `${+x.toFixed(2)} s` : `${+(x * 1e3).toFixed(1)} ms`), y => `${y} V`);
  for (const m of r.messages) if (!m.ack) { s.g.strokeStyle = m.n === ui.sel ? css('--accent') : m.errors.length ? css('--red') : css('--mauve'); s.g.globalAlpha = m.n === ui.sel ? 1 : 0.5; s.g.lineWidth = m.n === ui.sel ? 2 : 1; s.g.beginPath(); s.g.moveTo(p.X(m.t), p.a.y); s.g.lineTo(p.X(m.t), p.a.y + p.a.h); s.g.stroke(); }
  s.g.globalAlpha = 1; curve(s.g, t, v, p.X, p.Y, css('--yellow'));
}
function rows(r) {
  const acks = $('pd-acks').checked, list = r.messages.filter(m => acks || !m.ack || m.errors.length).slice(-1500), box = $('pd-rows'), end = box.scrollTop + box.clientHeight > box.scrollHeight - 30;
  $('pd-shown').textContent = `${list.length} of ${r.messages.length}`;
  box.innerHTML = `<table><thead><tr><th>Time</th><th>From</th><th>Message</th><th>What it says</th></tr></thead><tbody>${list.map(m => `<tr data-n="${m.n}" class="${m.ack ? 'ack' : ''}${m.n === ui.sel ? ' sel' : ''}"><td class="num">${ms(m.t)}</td><td class="keep">${esc(m.who || '—')}${m.sop !== 'SOP' && m.who ? ` <span class="chip small">${esc(m.sop)}</span>` : ''}</td><td class="keep">${esc(m.name.replaceAll('_', ' '))}</td><td>${esc(m.text)}${m.errors.length ? `<br><span class="error">${esc(m.errors.join(', '))}</span>` : ''}</td></tr>`).join('')}</tbody></table>`;
  if (ui.d.running && end) box.scrollTop = box.scrollHeight;
}
async function choose(n) {
  ui.sel = n; const m = ui.d.result.messages[n]; draw();
  const row = (a, b) => (b === '' || b == null ? '' : `<dt>${esc(a)}</dt><dd>${esc(b)}</dd>`);
  $('pd-detail').innerHTML = `<h3>${esc(m.name.replaceAll('_', ' '))}</h3><p>${esc(m.text)}</p>${m.errors.length ? `<p class="status-line err">${esc(m.errors.join(', '))}</p>` : ''}${m.parts.length ? `<h4>Content</h4><div>${m.parts.map(p => `<div>${esc(p)}</div>`).join('')}</div>` : ''}<h4>Message</h4><dl>${row('Time', ms(m.t))}${row('From', m.who)}${row('To', { SOP: 'the other port', "SOP'": 'the near plug of the cable', "SOP''": 'the far plug of the cable' }[m.sop] || m.sop)}${row('Number', m.id)}${row('Revision', m.revision)}${row('Bit rate', m.rate ? `${(m.rate / 1e3).toFixed(1)} kbit/s` : '')}${row('VBUS', m.vbus == null ? '' : volt(m.vbus))}${row('Bytes', m.raw)}</dl><h4>CC line</h4><canvas id="cc-plot" role="img" aria-label="Voltage of the CC line during this message"></canvas><p class="muted" id="cc-text"></p>`;
  try {
    const w = await api(`wave?n=${n}`); if (ui.sel !== n) return;
    const s = surface($('cc-plot')), part = w.v.slice(0, Math.round(w.rate_hz * 250e-6)), x = part.map((_, i) => i / w.rate_hz), p = axes(s, 0, x.at(-1), Math.min(0, ...part), Math.max(1.4, ...part), q => `${(q * 1e6).toFixed(0)} µs`, y => `${+y.toFixed(2)} V`);
    curve(s.g, x, part, p.X, p.Y, css('--teal'));
    const good = w.high > 1.0 && w.high < 1.25 && w.low < 0.1; $('cc-text').textContent = `The first 250 µs. High ${w.high.toFixed(2)} V, low ${w.low.toFixed(2)} V${good ? ': as it should be' : '; the standard wants 1.05 to 1.2 V and less than 0.075 V'}.`;
  } catch (e) { $('cc-text').textContent = e.message; }
}
$('pd-rows').addEventListener('click', e => { const tr = e.target.closest('tr[data-n]'); if (tr) choose(Number(tr.dataset.n)); });
$('pd-rows').addEventListener('keydown', e => { const step = { ArrowDown: 1, ArrowUp: -1 }[e.key], all = [...document.querySelectorAll('#pd-rows tr[data-n]')].map(x => Number(x.dataset.n)); if (!step || !all.length) return; e.preventDefault(); choose(all[Math.max(0, Math.min(all.length - 1, all.indexOf(ui.sel) + step))]); });
$('pd-findings').addEventListener('click', e => { const b = e.target.closest('[data-t]'); if (!b) return; const m = ui.d.result.messages.find(x => x.t >= Number(b.dataset.t) - 1e-6); if (m) { choose(m.n); document.querySelector('#pd-rows tr.sel')?.scrollIntoView({ block: 'center' }); } });
$('pd-acks').addEventListener('change', () => ui.d && draw());
guard($('pd-save'), async () => { const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(new Blob([JSON.stringify(ui.d.result, null, 1)], { type: 'application/json' })), download: 'usb_pd.json' }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000); });
let wait = 0; addEventListener('resize', () => { clearTimeout(wait); wait = setTimeout(() => ui.d && draw(), 120); });

api('ports').then(d => { if (!d.ports.length) return; $('ports-panel').hidden = false; $('ports').innerHTML = `<table><thead><tr><th>Port</th><th>Connected</th><th>Power role</th><th>Data role</th><th>Supply</th><th>Cable</th></tr></thead><tbody>${d.ports.map(p => `<tr><td>${esc(p.name)}</td><td>${p.partner ? 'yes' : 'no'}</td><td>${esc(p.power)}</td><td>${esc(p.data)}</td><td>${esc(p.mode)}</td><td>${esc(p.cable || '—')}</td></tr>`).join('')}</tbody></table>`; }).catch(() => {});
poll();
