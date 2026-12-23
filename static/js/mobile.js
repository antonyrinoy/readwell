/* ReadWell phone helpers: a dimmed backdrop behind the dropdown sheets. */
(() => {
  'use strict';
  const small = window.matchMedia ? matchMedia('(max-width: 1199.98px)') : { matches: false };
  let backdrop = null;

  document.addEventListener('shown.bs.dropdown', e => {
    if (!small.matches || !e.target.closest || !e.target.closest('.editorial-navbar')) return;
    if (backdrop) backdrop.remove();
    backdrop = document.createElement('div');
    backdrop.className = 'rw-sheet-backdrop';
    document.body.appendChild(backdrop);
    requestAnimationFrame(() => backdrop && backdrop.classList.add('on'));
  });

  document.addEventListener('hidden.bs.dropdown', () => {
    if (!backdrop) return;
    const b = backdrop; backdrop = null;
    b.classList.remove('on');
    setTimeout(() => b.remove(), 260);
  });
})();
