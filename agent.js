/* Active agents strip + reasoning trace (reads /api/autotrade/status, display only: the switches stay where they were). */
(function () {
  'use strict';
  const POLL_MS = 5000, REDUCED = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clock = ts => { const d = new Date(ts * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  const mmss = sec => { sec = Math.max(0, Math.round(sec)); return String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0'); };

  // ---- particle sphere (canvas 2D, Fibonacci sphere + a burst of fibres from one focal point)
  function Sphere(canvas, opts) {
    const ctx = canvas.getContext('2d'); let w = 0, h = 0, t = 0, speed = 1, alive = true;
    const N = opts.n || 520, pts = [];
    for (let i = 0; i < N; i++) {
      const y = 1 - (i / (N - 1)) * 2, r = Math.sqrt(1 - y * y), th = i * 2.399963;
      pts.push([Math.cos(th) * r, y, Math.sin(th) * r, Math.random()]);
    }
    const fibres = pts.filter((_, i) => i % 9 === 0);
    function size() { const r = canvas.getBoundingClientRect(), d = Math.min(window.devicePixelRatio || 1, 2); w = r.width; h = r.height; canvas.width = w * d; canvas.height = h * d; ctx.setTransform(d, 0, 0, d, 0, 0); }
    function frame() {
      if (!alive) return;
      if (!w) size();
      ctx.clearRect(0, 0, w, h);
      const R = Math.min(w, h) * 0.44, cx = w * 0.58, cy = h * 0.5, a = t, ca = Math.cos(a), sa = Math.sin(a);
      const fx = cx - R * 0.9, fy = cy + R * 0.05;                 // focal point of the fibre burst
      ctx.lineWidth = 0.6;
      for (const p of fibres) {
        const x = p[0] * ca + p[2] * sa, z = -p[0] * sa + p[2] * ca, sx = cx + x * R, sy = cy + p[1] * R;
        ctx.strokeStyle = 'rgba(120,235,235,' + (0.05 + 0.12 * (z + 1) / 2) * opts.glow + ')';
        ctx.beginPath(); ctx.moveTo(fx, fy); ctx.lineTo(sx, sy); ctx.stroke();
      }
      for (const p of pts) {
        const x = p[0] * ca + p[2] * sa, z = -p[0] * sa + p[2] * ca, k = (z + 1) / 2, s = 0.6 + 1.3 * k * p[3];
        ctx.fillStyle = 'rgba(170,245,240,' + (0.2 + 0.8 * k) * opts.glow + ')';
        ctx.fillRect(cx + x * R - s / 2, cy + p[1] * R - s / 2, s, s);
      }
      t += 0.0045 * speed;
      if (!REDUCED) opts.raf = requestAnimationFrame(frame);
    }
    this.setSpeed = v => { speed = v; };
    this.setGlow = v => { opts.glow = v; if (REDUCED) frame(); };
    this.stop = () => { alive = false; cancelAnimationFrame(opts.raf); };
    window.addEventListener('resize', () => { w = 0; if (REDUCED) frame(); });
    frame();
  }

  function build(anchor) {
    const sec = document.createElement('section');
    sec.className = 'agents'; sec.setAttribute('data-v', 'dashboard logs'); sec.setAttribute('aria-label', 'Active agents');
    sec.innerHTML = `
      <div class="ag-head"><h2>Active agents</h2><span class="ag-sub" id="ag-sub">connecting…</span></div>
      <div class="ag-grid">
        <div class="ag-left">
          <article class="ag-card hero" id="ag-stock">
            <div class="ag-art"><canvas></canvas><span class="ag-st idle" id="ag-stock-st">IDLED</span></div>
            <div class="ag-body">
              <div class="ag-title"><span>Stock bot</span><small id="ag-stock-sub">manual</small></div>
              <div class="ag-stats">
                <div class="ag-stat"><b id="ag-s-trades">0</b><span>Trades today</span></div>
                <div class="ag-stat"><b class="w" id="ag-s-next">--:--</b><span>Next scan</span></div>
                <div class="ag-stat"><b class="w" id="ag-s-open">0</b><span>Open positions</span></div>
              </div>
              <div class="ag-desc" id="ag-s-desc">Scans your watchlist, asks the model for the chance of a rise, and proposes an order. Every order waits for your Yes unless Auto is on.</div>
              <div class="ag-foot"><span class="ag-wave" id="ag-s-wave"><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i></span><a id="ag-s-open-ctl">Open controls →</a></div>
            </div>
          </article>
          <div class="ag-row">
            <article class="ag-card" id="ag-crypto">
              <div class="ag-art"><canvas></canvas><span class="ag-st idle" id="ag-c-st">IDLED</span></div>
              <div class="ag-body">
                <div class="ag-title"><span>Crypto engine</span><small>24/7</small></div>
                <div class="ag-stats"><div class="ag-stat"><b id="ag-c-hold">0</b><span>Holdings</span></div><div class="ag-stat"><b class="w" id="ag-c-next">--:--</b><span>Next decision</span></div></div>
                <div class="ag-desc" id="ag-c-desc">Decides on each new 5-minute candle and checks the stop-loss every 10 seconds.</div>
              </div>
            </article>
            <article class="ag-card" id="ag-gate">
              <div class="ag-art"><canvas></canvas><span class="ag-st run">ARMED</span></div>
              <div class="ag-body">
                <div class="ag-title"><span>Safety gate</span><small>always on</small></div>
                <div class="ag-stats"><div class="ag-stat"><b id="ag-g-stop">1%</b><span>Stop-loss</span></div><div class="ag-stat"><b class="w" id="ag-g-day">2%</b><span>Daily halt</span></div></div>
                <div class="ag-desc" id="ag-g-desc"></div>
              </div>
            </article>
          </div>
        </div>
        <aside class="ag-trace"><h3>Reasoning trace</h3><ul class="ag-tr" id="ag-trace"></ul><div class="ag-empty" id="ag-trace-empty">Connecting…</div></aside>
      </div>`;
    anchor.insertAdjacentElement('afterend', sec);
    return sec;
  }

  function setStatus(el, cls, txt) { el.className = 'ag-st ' + cls; el.textContent = txt; }

  function paint(sec, spheres, st) {
    const lim = st.limits || {}, cr = st.crypto || {}, now = Date.now() / 1000;
    const recentErr = (st.log || []).some(e => e.kind === 'error' && now - e.ts < 300);
    // stock bot
    const stock = $('#ag-stock-st');
    let s;
    if (st.mode !== 'auto') s = ['idle', 'IDLED', 'manual: every order needs your Yes'];
    else if (recentErr) s = ['fail', 'FAILED', 'see the trace'];
    else if (st.halted && /Daily loss/i.test(st.halted)) s = ['halt', 'HALTED', 'daily loss limit'];
    else if (st.halted) s = ['wait', 'WAITING', 'market closed'];
    else s = ['run', 'RUNNING', st.scanning ? 'scanning now' : 'auto'];
    setStatus(stock, s[0], s[1]); $('#ag-stock-sub').textContent = s[2];
    $('#ag-s-trades').textContent = st.trades_today || 0;
    $('#ag-s-next').textContent = st.mode === 'auto' && st.next_scan ? mmss(st.next_scan - now) : '--:--';
    const stockRows = (st.scan || []).filter(r => r.held > 0 && !/USD$|\//.test(r.symbol || ''));
    $('#ag-s-open').textContent = stockRows.length;
    sec.querySelector('#ag-stock').classList.toggle('ag-off', s[0] === 'idle');
    spheres.stock.setSpeed(s[0] === 'run' ? 1.6 : 0.5); spheres.stock.setGlow(s[0] === "run" ? 1.15 : 0.7);
    if (st.halted) $('#ag-s-desc').textContent = st.halted;
    // crypto
    let c;
    if (!cr.enabled) c = ['idle', 'IDLED'];
    else if (cr.halted) c = ['halt', 'HALTED'];
    else if (cr.risk_ok === false) c = ['fail', 'FAILED'];
    else c = ['run', 'RUNNING'];
    setStatus($('#ag-c-st'), c[0], c[1]);
    $('#ag-c-hold').textContent = (cr.holdings || []).length;
    $('#ag-c-next').textContent = cr.enabled && cr.next_decision ? mmss(cr.next_decision - now) : '--:--';
    if (cr.halted) $('#ag-c-desc').textContent = cr.halted;
    spheres.crypto.setSpeed(c[0] === 'run' ? 1.6 : 0.5); spheres.crypto.setGlow(c[0] === "run" ? 1.15 : 0.7);
    // gate
    $('#ag-g-stop').textContent = (lim.stop_loss_pct != null ? lim.stop_loss_pct : 1) + '%';
    $('#ag-g-day').textContent = (lim.daily_loss_pct != null ? lim.daily_loss_pct : 2) + '%';
    $('#ag-g-desc').textContent = '$' + Number(lim.position_usd || 1000).toLocaleString() + ' per position, max ' + (lim.max_positions || 3) + ' open, ' + (lim.paper === false ? 'LIVE account' : 'paper money only') + '.';
    $('#ag-sub').textContent = 'live · refreshes every ' + POLL_MS / 1000 + ' s';
    // trace
    const ul = $('#ag-trace'), empty = $('#ag-trace-empty'), log = (st.log || []).slice(0, 8);
    ul.innerHTML = log.map(e => `<li class="${esc(e.kind || 'info')}"><time>${clock(e.ts)}</time><span class="pip"></span><span class="txt">${esc(e.text)}</span></li>`).join('');
    empty.style.display = log.length ? 'none' : '';
    if (!log.length) empty.textContent = 'No bot decisions yet. Switch on the Auto bot or the crypto engine and every scan and order shows up here with its reason.';
  }
  const $ = s => document.querySelector(s);

  function start(anchor) {
    const sec = build(anchor);
    const spheres = {
      stock: new Sphere(sec.querySelector('#ag-stock canvas'), { n: 620, glow: .55 }),
      crypto: new Sphere(sec.querySelector('#ag-crypto canvas'), { n: 340, glow: .55 }),
      gate: new Sphere(sec.querySelector('#ag-gate canvas'), { n: 340, glow: .8 }),
    };
    $('#ag-s-open-ctl').addEventListener('click', () => { const t = document.getElementById('auto-panel') || document.getElementById('mode-seg'); if (t) t.scrollIntoView({ behavior: 'smooth', block: 'center' }); });
    let last = null;
    const tick = async () => {
      try { last = await window.astbApi('/api/autotrade/status'); paint(sec, spheres, last); }
      catch (e) { $('#ag-sub').textContent = 'server offline'; }
    };
    tick(); setInterval(tick, POLL_MS);
    setInterval(() => { if (last) { try { paint(sec, spheres, last); } catch (e) {} } }, 1000);   // keep the countdowns ticking between polls
  }

  function waitFor() {
    const a = document.querySelector('.strip');
    if (a) return start(a);
    const mo = new MutationObserver(() => { const b = document.querySelector('.strip'); if (b) { mo.disconnect(); start(b); } });
    mo.observe(document.body, { childList: true, subtree: true });
  }
  if (!window.astbApi) window.astbApi = async p => (await fetch(p, { credentials: 'same-origin' })).json();
  waitFor();
})();
