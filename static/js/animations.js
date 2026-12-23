/* ReadWell — motion layer (see static/css/animations.css). Vanilla JS, no dependencies. */
(function () {
    'use strict';
    var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var finePointer = window.matchMedia('(hover: hover) and (pointer: fine)').matches;
    if (reduce) return;                       // respect the user's OS setting

    var html = document.documentElement;
    var raf = window.requestAnimationFrame.bind(window);

    /* ---------- Aurora + scroll progress ---------- */
    var aurora = document.createElement('div');
    aurora.className = 'rw-aurora';
    aurora.setAttribute('aria-hidden', 'true');
    aurora.innerHTML = '<i></i><i></i><i></i>';
    document.body.prepend(aurora);

    var progress = document.createElement('div');
    progress.className = 'rw-progress';
    progress.setAttribute('aria-hidden', 'true');
    progress.innerHTML = '<span></span>';
    document.body.appendChild(progress);

    var nav = document.querySelector('.editorial-navbar');
    var ticking = false;
    function onScroll() {
        if (ticking) return;
        ticking = true;
        raf(function () {
            var max = document.documentElement.scrollHeight - window.innerHeight;
            progress.firstChild.style.setProperty('--p', max > 0 ? Math.min(window.scrollY / max, 1) : 0);
            if (nav) nav.classList.toggle('is-scrolled', window.scrollY > 8);
            ticking = false;
        });
    }
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll, { passive: true });
    onScroll();

    /* ---------- Scroll reveal with stagger ---------- */
    var io = null;
    if ('IntersectionObserver' in window) {
        io = new IntersectionObserver(function (entries) {
            var i = 0;
            entries.forEach(function (entry) {
                if (!entry.isIntersecting) return;
                var el = entry.target;
                io.unobserve(el);
                el.style.setProperty('--rw-delay', Math.min(i++ * 70, 560) + 'ms');
                el.classList.add('is-in');
                setTimeout(function () {         // clean up so hover/transition rules are untouched afterwards
                    el.classList.remove('rw-reveal', 'is-in');
                    el.style.removeProperty('--rw-delay');
                }, 1700);
            });
        }, { threshold: 0.12, rootMargin: '0px 0px -6% 0px' });
    }

    function revealTarget(el) {
        if (!el || el.dataset.rwSeen || el.closest('#rw-chatbot-widget, .modal, .dropdown-menu')) return;
        el.dataset.rwSeen = '1';
        if (!io) return;
        el.classList.add('rw-reveal');
        io.observe(el);
    }

    /* ---------- Cover images: skeleton -> fade/zoom in ---------- */
    function prepImg(img) {
        if (img.classList.contains('rw-img')) return;
        img.classList.add('rw-img');
        var show = function () { img.classList.add('is-loaded'); };
        if (img.complete && img.naturalWidth) { void img.offsetWidth; raf(show); }
        else if (img.complete) { show(); }       // broken image: never leave it invisible
        else { img.addEventListener('load', show, { once: true }); img.addEventListener('error', show, { once: true }); }
    }

    /* ---------- Hero (headline words, floating icons, parallax) ---------- */
    function splitWords(node, counter) {
        Array.prototype.slice.call(node.childNodes).forEach(function (child) {
            if (child.nodeType === 3) {
                var frag = document.createDocumentFragment();
                child.textContent.split(/(\s+)/).forEach(function (tok) {
                    if (!tok) return;
                    if (/^\s+$/.test(tok)) { frag.appendChild(document.createTextNode(tok)); return; }
                    var w = document.createElement('span');
                    w.className = 'rw-word';
                    w.style.setProperty('--i', counter.n++);
                    w.setAttribute('aria-hidden', 'true');
                    w.textContent = tok;
                    frag.appendChild(w);
                });
                node.replaceChild(frag, child);
            } else if (child.nodeType === 1) {
                splitWords(child, counter);
            }
        });
    }

    function setupHero(card) {
        if (card.classList.contains('rw-hero')) return;
        card.classList.add('rw-hero');
        var h1 = card.querySelector('h1');
        if (h1) {
            h1.setAttribute('aria-label', h1.textContent.replace(/\s+/g, ' ').trim());
            splitWords(h1, { n: 0 });
        }
        var icons = [
            ['bi-book', '6%', '14%', 3.2, 26, '9s', '0s'],
            ['bi-feather', '44%', '6%', 2.4, 36, '11s', '-3s'],
            ['bi-bookmark-heart', '58%', '72%', 2.8, 30, '10s', '-6s'],
            ['bi-stars', '70%', '16%', 2.2, 44, '8s', '-2s'],
            ['bi-journal-richtext', '30%', '74%', 3.0, 22, '12s', '-8s'],
            ['bi-lightbulb', '90%', '60%', 2.4, 34, '9.5s', '-5s']
        ];
        icons.forEach(function (c, idx) {
            var i = document.createElement('i');
            i.className = 'bi ' + c[0] + ' rw-float';
            i.setAttribute('aria-hidden', 'true');
            i.style.cssText = 'left:' + c[1] + ';top:' + c[2] + ';font-size:' + c[3] + 'rem;--depth:' + c[4] +
                ';--dur:' + c[5] + ';--delay:' + c[6] + ';--r0:' + (idx % 2 ? 12 : -10) + 'deg;--r1:' + (idx % 2 ? -8 : 14) + 'deg';
            card.insertBefore(i, card.firstChild);
        });
        if (finePointer) {
            card.addEventListener('pointermove', function (e) {
                var r = card.getBoundingClientRect();
                card.style.setProperty('--px', ((e.clientX - r.left) / r.width - 0.5) * 2);
                card.style.setProperty('--py', ((e.clientY - r.top) / r.height - 0.5) * 2);
            });
            card.addEventListener('pointerleave', function () {
                card.style.setProperty('--px', 0); card.style.setProperty('--py', 0);
            });
        }
    }

    /* ---------- Enhance a DOM subtree (also runs for content added later, e.g. "Load More") ---------- */
    function enhance(root) {
        if (!root || root.nodeType !== 1) return;
        var q = function (sel) {
            var list = Array.prototype.slice.call(root.querySelectorAll(sel));
            if (root.matches(sel)) list.unshift(root);
            return list;
        };
        q('.book-card').forEach(function (card) {
            revealTarget(card.parentElement && card.parentElement.classList.contains('col') ? card.parentElement : card);
            card.querySelectorAll('.book-cover-wrap img').forEach(prepImg);
        });
        q('.bg-editorial-card, .card, .alert').forEach(function (el) {
            if (el.id === 'rw-chatbot-widget') return;
            revealTarget(el);
        });
        q('section > .d-flex:first-child').forEach(revealTarget);
        q('.bg-editorial-card').forEach(function (card) {
            if (card.querySelector('h1.display-6, h1.display-5, h1.display-4')) setupHero(card);
        });
    }

    enhance(document.body);
    new MutationObserver(function (muts) {
        muts.forEach(function (m) { m.addedNodes.forEach(enhance); });
    }).observe(document.body, { childList: true, subtree: true });

    /* ---------- Pointer effects: tilt + glare, card spotlight, aurora parallax ---------- */
    if (finePointer) {
        var active = null, spot = null, tiltRaf = 0, lastAurora = 0;
        var resetTilt = function (c) {
            if (!c) return;
            c.classList.remove('is-tilting');
            c.style.setProperty('--rx', '0deg'); c.style.setProperty('--ry', '0deg');
        };
        document.addEventListener('pointermove', function (e) {
            var t = e.target;
            var card = t.closest ? t.closest('.book-card') : null;
            var panel = t.closest ? t.closest('.bg-editorial-card') : null;

            if (card !== active) { resetTilt(active); active = card; }
            if (panel !== spot) {
                if (spot) { spot.style.removeProperty('--mx'); spot.style.removeProperty('--my'); }
                spot = panel;
            }
            if (card) {
                var cx = e.clientX, cy = e.clientY;
                cancelAnimationFrame(tiltRaf);
                tiltRaf = raf(function () {
                    var r = card.getBoundingClientRect();
                    var px = (cx - r.left) / r.width, py = (cy - r.top) / r.height;
                    card.classList.add('is-tilting');
                    card.style.setProperty('--ry', ((px - 0.5) * 16).toFixed(2) + 'deg');
                    card.style.setProperty('--rx', ((0.5 - py) * 16).toFixed(2) + 'deg');
                    card.style.setProperty('--gx', (px * 100).toFixed(1) + '%');
                    card.style.setProperty('--gy', (py * 100).toFixed(1) + '%');
                });
            }
            if (panel) {
                var pr = panel.getBoundingClientRect();
                panel.style.setProperty('--mx', (e.clientX - pr.left) + 'px');
                panel.style.setProperty('--my', (e.clientY - pr.top) + 'px');
            }
            var now = performance.now();
            if (now - lastAurora > 60) {
                lastAurora = now;
                aurora.style.setProperty('--ax', (e.clientX / window.innerWidth - 0.5).toFixed(3));
                aurora.style.setProperty('--ay', (e.clientY / window.innerHeight - 0.5).toFixed(3));
            }
        }, { passive: true });
        document.addEventListener('pointerout', function (e) {
            if (!e.relatedTarget) {
                resetTilt(active); active = null;
                if (spot) { spot.style.removeProperty('--mx'); spot.style.removeProperty('--my'); spot = null; }
            }
        });

        /* Magnetic call-to-action buttons in hero cards */
        document.addEventListener('pointermove', function (e) {
            var btn = e.target.closest ? e.target.closest('.rw-hero .btn.rounded-pill:not(.btn-sm)') : null;
            if (!btn) return;
            btn.classList.add('rw-magnetic');
            var r = btn.getBoundingClientRect();
            btn.style.setProperty('--bx', ((e.clientX - (r.left + r.width / 2)) * 0.25).toFixed(1) + 'px');
            btn.style.setProperty('--by', ((e.clientY - (r.top + r.height / 2)) * 0.35).toFixed(1) + 'px');
        }, { passive: true });
        document.addEventListener('pointerout', function (e) {
            var btn = e.target.closest ? e.target.closest('.rw-magnetic') : null;
            if (btn && !btn.contains(e.relatedTarget)) { btn.style.setProperty('--bx', '0px'); btn.style.setProperty('--by', '0px'); }
        });
    }

    /* ---------- Button ripple ---------- */
    document.addEventListener('pointerdown', function (e) {
        var btn = e.target.closest ? e.target.closest('.btn-terracotta, .btn.rounded-pill') : null;
        if (!btn || btn.disabled || btn.querySelector('.badge')) return;
        btn.classList.add('rw-ripple-host');
        var r = btn.getBoundingClientRect();
        var size = Math.max(r.width, r.height) * 2.2;
        var s = document.createElement('span');
        s.className = 'rw-ripple';
        s.style.cssText = 'width:' + size + 'px;height:' + size + 'px;left:' + (e.clientX - r.left - size / 2) +
            'px;top:' + (e.clientY - r.top - size / 2) + 'px';
        btn.appendChild(s);
        setTimeout(function () { s.remove(); }, 700);
    }, { passive: true });

    /* ---------- Theme switch: circular reveal helper ---------- */
    function runThemeReveal(triggerEl, updateFn) {
        var btn = triggerEl || document.getElementById('theme-toggle');
        var icon = btn && btn.querySelector ? btn.querySelector('i') : null;
        if (icon && icon.animate) {
            icon.animate(
                [{ transform: 'rotate(0) scale(1)' }, { transform: 'rotate(360deg) scale(1.3)' }, { transform: 'rotate(360deg) scale(1)' }],
                { duration: 650, easing: 'ease-in-out' }
            );
        }
        if (!document.startViewTransition) {
            updateFn();
            return;
        }
        var rect = btn && btn.getBoundingClientRect
            ? btn.getBoundingClientRect()
            : { left: window.innerWidth - 40, top: 30, width: 0, height: 0 };
        var x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        var radius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
        var vt = document.startViewTransition(function () { updateFn(); });
        vt.ready.then(function () {
            html.animate(
                { clipPath: ['circle(0px at ' + x + 'px ' + y + 'px)', 'circle(' + radius + 'px at ' + x + 'px ' + y + 'px)'] },
                { duration: 750, easing: 'cubic-bezier(.4, 0, .2, 1)', pseudoElement: '::view-transition-new(root)' }
            );
        }).catch(function () {});
    }

    var origToggle = window.toggleTheme;
    if (typeof origToggle === 'function') {
        window.toggleTheme = function () {
            runThemeReveal(document.getElementById('theme-toggle'), function () { origToggle(); });
        };
    }

    var origSetTheme = window.setTheme;
    if (typeof origSetTheme === 'function') {
        window.setTheme = function (themeKey, triggerEl) {
            return new Promise(function (resolve) {
                runThemeReveal(triggerEl || document.getElementById('theme-toggle'), function () {
                    resolve(origSetTheme(themeKey, triggerEl));
                });
            });
        };
    }

    /* ---------- Smooth page-leave on internal navigation ---------- */
    document.addEventListener('click', function (e) {
        if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        var a = e.target.closest ? e.target.closest('a[href]') : null;
        if (!a || (a.target && a.target !== '_self') || a.hasAttribute('download') ||
            a.hasAttribute('data-bs-toggle') || a.hasAttribute('data-no-transition')) return;
        var u;
        try { u = new URL(a.href, location.href); } catch (err) { return; }
        if (u.origin !== location.origin || !/^https?:$/.test(u.protocol)) return;
        if (u.pathname === location.pathname && u.search === location.search) return;   // same page / #hash
        if (/^\/(media|static)\//.test(u.pathname)) return;                             // files, not pages
        e.preventDefault();
        html.classList.add('rw-leaving');
        setTimeout(function () { location.href = a.href; }, 190);
    });
    window.addEventListener('pageshow', function (e) {
        if (e.persisted) html.classList.remove('rw-leaving');   // back/forward cache
    });
})();
