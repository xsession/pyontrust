/** pyontrust inside a host application (embeddyn Lab).
 *
 * The host gives its theme in the address of the page it frames (`?theme=dark`) and, when it changes, as a message
 * `{type: 'embeddyn:theme', theme}`. A page that got one marks its root with `data-host="embeddyn"`, and
 * host-theme.css then draws it with the host's colours, corners and density. The tools the shell frames are of the same
 * origin, so they take the mark from the shell. Without a host nothing changes: pyontrust keeps its own look.
 *
 * Loaded in <head>, before the page paints.
 */
(() => {
  'use strict';
  const root = document.documentElement;
  const known = theme => theme === 'dark' || theme === 'light';
  const framed = window.parent !== window;

  function show(theme) {
    root.dataset.host = 'embeddyn';
    const changed = root.dataset.theme !== theme || root.dataset.host !== 'embeddyn';
    root.dataset.theme = theme;
    tokens = {};
    // charts are pictures: what is drawn keeps its colours until it is drawn again, which every chart does on resize
    if (changed && document.readyState !== 'loading') setTimeout(() => window.dispatchEvent(new Event('resize')), 0);
    for (const frame of document.querySelectorAll('iframe')) {
      try { frame.contentWindow?.postMessage({type: 'embeddyn:theme', theme}, location.origin); } catch { /* not loaded */ }
    }
  }

  // Charts are drawn by script with pyontrust's colours written out. Under a host, a canvas takes the host's colour
  // for each of them instead, so a trace is not the one thing left in the old palette.
  const PALETTE = {'#89b4fa': 'accent', '#a6e3a1': 'green', '#f38ba8': 'red', '#f9e2af': 'yellow', '#fab387': 'peach',
    '#cba6f7': 'mauve', '#94e2d5': 'teal', '#f5c2e7': 'pink', '#cdd6f4': 'fg', '#a6adc8': 'fg-dim', '#585b70': 'border',
    '#45475a': 'border', '#313244': 'bg3', '#1e1e2e': 'bg', '#181825': 'bg', '#11111b': 'bg', '#252538': 'bg2'};
  let tokens = {};
  function hostColour(value) {
    if (root.dataset.host !== 'embeddyn' || typeof value !== 'string' || value[0] !== '#') return value;
    const name = PALETTE[value.slice(0, 7).toLowerCase()];
    if (!name || (value.length !== 7 && value.length !== 9)) return value;
    tokens[name] ??= getComputedStyle(root).getPropertyValue(`--${name}`).trim();
    return tokens[name] ? tokens[name] + value.slice(7) : value;
  }
  for (const property of ['fillStyle', 'strokeStyle']) {
    const own = Object.getOwnPropertyDescriptor(CanvasRenderingContext2D.prototype, property);
    Object.defineProperty(CanvasRenderingContext2D.prototype, property, {
      configurable: true, enumerable: own.enumerable, get: own.get,
      set(value) { own.set.call(this, hostColour(value)); },
    });
  }
  window.pyontrustHostColour = hostColour;

  const given = new URLSearchParams(location.search).get('theme');
  if (known(given)) show(given);
  else if (framed) {
    try {                                             // a tool in the shell's frame: the shell knows
      const host = window.parent.document.documentElement.dataset;
      if (host.host === 'embeddyn' && known(host.theme)) show(host.theme);
    } catch { /* a parent of another origin tells it by message */ }
  }

  window.addEventListener('message', event => {
    if (framed && event.source === window.parent && event.data?.type === 'embeddyn:theme' && known(event.data.theme)) {
      show(event.data.theme);
    }
  });
})();
