/* ReadWell phone helpers: scroll opened mobile navbar dropdowns into view without dimming the screen. */
(() => {
  'use strict';
  const small = window.matchMedia ? matchMedia('(max-width: 1199.98px)') : { matches: false };

  document.addEventListener('shown.bs.dropdown', e => {
    if (!small.matches || !e.target.closest || !e.target.closest('.editorial-navbar')) return;
    const menu = e.target.closest('.dropdown')?.querySelector('.dropdown-menu');
    if (menu) {
      requestAnimationFrame(() => menu.scrollIntoView({ block: 'nearest', behavior: 'smooth' }));
    }
  });
})();
