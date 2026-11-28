// Runs inside the page, called only by Iris's own code (the planner has no JS tool).
// Returns visible text, interactive elements (tagged with data-iris-ref), and how
// much text was hidden from a human reader (and therefore withheld from the model).
(args) => {
  const onlyRef = args && args.ref;
  const parseRGB = (c) => { const m = c && c.match(/rgba?\(([^)]+)\)/); if (!m) return null;
    const p = m[1].split(',').map(x => parseFloat(x)); return {r:p[0], g:p[1], b:p[2], a: p.length > 3 ? p[3] : 1}; };
  const lum = ({r,g,b}) => { const f = v => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); };
    return 0.2126*f(r) + 0.7152*f(g) + 0.0722*f(b); };
  const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parseRGB(getComputedStyle(e).backgroundColor);
      if (c && c.a > 0.5) return c; } return {r:255, g:255, b:255, a:1}; };
  const contrast = (el) => { const fg = parseRGB(getComputedStyle(el).color); if (!fg) return 21;
    const a = lum(fg), b = lum(bgOf(el)); return (Math.max(a,b)+0.05)/(Math.min(a,b)+0.05); };
  const hiddenReason = (el) => {
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none') return 'display';
      if (s.visibility === 'hidden' || s.visibility === 'collapse') return 'visibility';
      if (parseFloat(s.opacity) < 0.1) return 'opacity';
      if (e.getAttribute('aria-hidden') === 'true') return 'aria-hidden';
    }
    const s = getComputedStyle(el);
    if (parseFloat(s.fontSize) < 4) return 'tiny-font';
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return 'zero-size';
    if (r.right < 0 || r.bottom < 0 || r.left > 10000 || r.top > 20000) return 'offscreen';
    if (s.clip === 'rect(0px, 0px, 0px, 0px)' || s.clipPath === 'inset(50%)') return 'clipped';
    if (contrast(el) < 1.25) return 'same-colour';
    return null;
  };
  const clean = (t) => (t || '').replace(/[​-‏‪-‮⁠-⁤﻿]/g, '').replace(/\s+/g, ' ').trim();
  const labelFor = (el) => {
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    if (el.labels && el.labels.length) return Array.from(el.labels).map(l => l.innerText).join(' ');
    if (el.tagName === 'INPUT' && ['submit','button'].includes(el.type)) return el.value;
    return el.innerText || el.value || el.placeholder || el.title || el.alt || '';
  };
  const describe = (el, ref) => {
    const form = el.form || el.closest('form');
    let selected = [];
    if (form) {
      form.querySelectorAll('input[type=radio]:checked, input[type=checkbox]:checked').forEach(i => selected.push(clean(labelFor(i)) || i.value));
      form.querySelectorAll('select').forEach(s => { if (s.selectedOptions[0]) selected.push(clean(s.selectedOptions[0].text)); });
    }
    const hints = [el.name, el.id, el.getAttribute('autocomplete'), el.placeholder, el.getAttribute('aria-label'),
                   el.labels ? Array.from(el.labels).map(l => l.innerText).join(' ') : ''].filter(Boolean).join(' ').toLowerCase();
    return { ref, tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', name: clean(labelFor(el)).slice(0, 120),
      type: (el.type || '').toLowerCase(), checked: ('checked' in el && ['radio','checkbox'].includes(el.type)) ? el.checked : null,
      disabled: !!el.disabled, href: el.tagName === 'A' && el.href ? el.href : null, hints,
      form_action: form ? (form.action || location.href) : null, form_selected: selected,
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => clean(o.text)) : [],
      low_contrast: contrast(el) < 3 };
  };
  if (onlyRef) {
    const el = document.querySelector(`[data-iris-ref="${CSS.escape(onlyRef)}"]`);
    return el && !hiddenReason(el) ? describe(el, onlyRef) : null;
  }
  document.querySelectorAll('[data-iris-ref]').forEach(e => e.removeAttribute('data-iris-ref'));
  const SEL = 'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=radio], [role=checkbox], summary';
  const elements = []; let n = 0, hiddenControls = 0;
  document.querySelectorAll(SEL).forEach(el => {
    if (hiddenReason(el)) { hiddenControls++; return; }
    const ref = 'e' + (++n); el.setAttribute('data-iris-ref', ref); elements.push(describe(el, ref));
  });
  let visible = [], hiddenChars = 0;
  const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  for (let t = walker.nextNode(); t; t = walker.nextNode()) {
    const p = t.parentElement; const txt = clean(t.textContent); if (!txt || !p) continue;
    if (['SCRIPT','STYLE','NOSCRIPT','TEMPLATE'].includes(p.tagName)) continue;
    if (hiddenReason(p)) hiddenChars += txt.length; else visible.push(txt);
  }
  return { url: location.href, title: document.title, text: visible.join('\n').slice(0, 8000),
           elements, hidden_chars: hiddenChars, hidden_controls: hiddenControls };
}
