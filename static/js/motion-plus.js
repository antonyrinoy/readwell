/* ReadWell motion layer, part 2. Safe to load on every page; each piece only runs if its elements exist. */
(() => {
  'use strict';
  const reduce = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const ready = fn => (document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', fn) : fn());

  /* 1. Flash messages -> toasts */
  function toasts() {
    const alerts = $$('main > .alert.alert-dismissible');
    if (!alerts.length) return;
    const box = document.createElement('div');
    box.id = 'rw-toasts'; box.setAttribute('aria-live', 'polite');
    document.body.appendChild(box);
    alerts.forEach(a => {
      a.classList.replace('alert-error', 'alert-danger');
      a.classList.remove('fade'); a.classList.add('rw-toast');
      const close = $('.btn-close', a);
      const hide = () => { if (a.classList.contains('is-leaving')) return; a.classList.add('is-leaving'); setTimeout(() => a.remove(), 320); };
      if (close) { close.removeAttribute('data-bs-dismiss'); close.addEventListener('click', hide); }
      a.addEventListener('animationend', e => { if (e.animationName === 'rw-toast-bar') hide(); });
      if (reduce) setTimeout(hide, 6000);
      box.appendChild(a);
    });
  }

  /* 2. Submit buttons: spinner and no double-submit */
  function busyForms() {
    document.addEventListener('submit', e => {
      const f = e.target;
      if (!(f instanceof HTMLFormElement) || f.hasAttribute('data-no-loading')) return;
      const btn = e.submitter || $('button[type=submit], input[type=submit]', f);
      if (!btn || btn.dataset.rwBusy) return;
      setTimeout(() => {                       // after the browser has read the form (keeps the button's own value)
        if (e.defaultPrevented) return;        // a script is handling this form itself
        btn.dataset.rwBusy = '1'; btn.classList.add('rw-busy'); btn.disabled = true;
        if (btn.tagName === 'BUTTON') btn.insertAdjacentHTML('afterbegin', '<span class="rw-spin" aria-hidden="true"></span>');
      }, 10);
    });
    window.addEventListener('pageshow', e => {   // coming back with the Back button: undo the busy state
      if (!e.persisted) return;
      $$('.rw-busy').forEach(b => { b.disabled = false; b.classList.remove('rw-busy'); delete b.dataset.rwBusy; $('.rw-spin', b)?.remove(); });
    });
  }

  /* 3. Back to top with a progress ring */
  function backToTop() {
    const R = 20, C = 2 * Math.PI * R;
    const b = document.createElement('button');
    b.id = 'rw-top'; b.type = 'button'; b.setAttribute('aria-label', 'Back to top');
    b.innerHTML = `<svg viewBox="0 0 46 46" aria-hidden="true"><circle class="track" cx="23" cy="23" r="${R}"/><circle class="bar" cx="23" cy="23" r="${R}" stroke-dasharray="${C}" stroke-dashoffset="${C}"/></svg><i class="bi bi-arrow-up"></i>`;
    document.body.appendChild(b);
    const bar = $('.bar', b); let queued = false;
    const update = () => {
      queued = false;
      const max = document.documentElement.scrollHeight - innerHeight;
      const p = max > 0 ? Math.min(1, scrollY / max) : 0;
      bar.style.strokeDashoffset = String(C * (1 - p));
      b.classList.toggle('is-on', scrollY > 500);
    };
    addEventListener('scroll', () => { if (!queued) { queued = true; requestAnimationFrame(update); } }, { passive: true });
    b.addEventListener('click', () => scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' }));
    update();
  }

  /* 4. Audiobook equaliser + 5. page-turn animation */
  function player() {
    const btn = $('#play-btn'), status = $('#status');
    if (btn && status) {
      const eq = document.createElement('div');
      eq.className = 'rw-eq'; eq.setAttribute('aria-hidden', 'true'); eq.innerHTML = '<i></i><i></i><i></i><i></i>';
      status.parentNode.insertBefore(eq, status);
      new MutationObserver(() => {
        const on = !!$('.bi-pause-fill', btn);
        btn.classList.toggle('is-playing', on); eq.classList.toggle('is-on', on);
      }).observe(btn, { childList: true, subtree: true });
    }
    const num = $('#page-num'), target = $('#transcript') || $('#page-wrap');
    if (num && target) {
      let first = true;
      new MutationObserver(() => {
        if (first) { first = false; return; }          // skip the initial render
        target.classList.remove('rw-flip'); void target.offsetWidth; target.classList.add('rw-flip');
      }).observe(num, { childList: true, characterData: true, subtree: true });
    }
  }

  /* 6. Confetti when a book is moved to Read */
  const KEY = 'rw_confetti';
  function confettiFlag() {
    const mark = () => { try { sessionStorage.setItem(KEY, '1'); } catch (e) {} };
    document.addEventListener('change', e => {
      const t = e.target;
      if (t.matches && t.matches('select[name=status]') && t.value === 'R' && (t.form?.action || '').includes('/library/')) mark();
    }, true);
    document.addEventListener('submit', e => {
      const s = e.submitter;
      if (s && s.name === 'status' && s.value === 'R' && (e.target.action || '').includes('/library/')) mark();
    }, true);
    let go = false; try { go = sessionStorage.getItem(KEY) === '1'; sessionStorage.removeItem(KEY); } catch (e) {}
    if (go) setTimeout(burst, 450);
  }
  function burst() {
    if (reduce) return;
    const cv = document.createElement('canvas');
    cv.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:3000';
    const ctx = cv.getContext && cv.getContext('2d'); if (!ctx) return;
    const dpr = Math.min(devicePixelRatio || 1, 2);
    cv.width = innerWidth * dpr; cv.height = innerHeight * dpr; ctx.scale(dpr, dpr);
    document.body.appendChild(cv);
    const colors = ['#C2410C', '#F59E0B', '#16A34A', '#2563EB', '#DB2777', '#8B5CF6'];
    const parts = Array.from({ length: 150 }, () => ({
      x: innerWidth / 2 + (Math.random() - .5) * 120, y: innerHeight * .35,
      vx: (Math.random() - .5) * 16, vy: -Math.random() * 15 - 4,
      w: 6 + Math.random() * 6, h: 4 + Math.random() * 5, r: Math.random() * 6, vr: (Math.random() - .5) * .4,
      c: colors[(Math.random() * colors.length) | 0]
    }));
    const t0 = performance.now();
    (function frame(t) {
      const age = t - t0;
      ctx.clearRect(0, 0, innerWidth, innerHeight);
      parts.forEach(p => {
        p.vy += .38; p.vx *= .992; p.x += p.vx; p.y += p.vy; p.r += p.vr;
        ctx.save(); ctx.globalAlpha = Math.max(0, 1 - age / 2600);
        ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.fillStyle = p.c; ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h); ctx.restore();
      });
      if (age < 2600) requestAnimationFrame(frame); else cv.remove();
    })(t0);
  }
  window.rwConfetti = burst;

  ready(() => { toasts(); busyForms(); backToTop(); player(); confettiFlag(); });
})();
