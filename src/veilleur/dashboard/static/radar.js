// Radar de veille, à la place du logo : un balayage permanent ; chaque événement du flux
// SSE devient un écho qui s'allume quand le faisceau passe dessus.
//   source scannée → violet (plus la source est fiable, plus elle est proche du centre)
//   opportunité    → émeraude (plus le score est haut, plus elle est proche du centre)
//   quarantaine    → rouge, question → or
// Le balayage accélère pendant un run. Aucune donnée inventée : sans événement, pas d'écho.
(() => {
  "use strict";
  const canvas = document.getElementById("radar");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const TAU = Math.PI * 2;
  const COLORS = { source: "#b48cff", opportunity: "#3ef0a6", quarantine: "#ff4d6d", question: "#f5c04a" };
  const IDLE_PERIOD = 4200, RUN_PERIOD = 1600; // ms par tour
  let size = 0, dpr = 1, sweep = -Math.PI / 2, period = IDLE_PERIOD, last = performance.now();
  const blips = [];

  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    size = canvas.getBoundingClientRect().width;
    canvas.width = canvas.height = Math.round(size * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  // Angle stable par identifiant : une même source revient toujours au même endroit.
  function angleOf(key) {
    let h = 2166136261;
    for (const ch of String(key)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619);
    return ((h >>> 0) / 4294967296) * TAU;
  }
  const clamp01 = (v) => Math.max(0, Math.min(1, v));

  function add(kind, key, distance) {
    blips.push({ kind, angle: angleOf(key), r: 0.18 + 0.74 * clamp01(distance), lit: reducedMotion ? performance.now() : 0 });
    if (blips.length > 60) blips.shift();
  }

  function onEvent(name, ev) {
    switch (name) {
      case "source_collected":
        add("source", ev.source_id, 1 - (ev.reliability ?? 0.5));
        break;
      case "opportunity":
        if (ev.status === "created") add("opportunity", ev.title || ev.opportunity_id, 1 - (ev.score?.total ?? 50) / 100);
        break;
      case "security_quarantine":
        add("quarantine", ev.title || ev.url, 0.85);
        break;
      case "question":
        add("question", ev.question, 0.6);
        break;
      case "run_started":
        period = RUN_PERIOD; canvas.dataset.state = "run";
        break;
      case "run_finished": case "run_failed": case "run_resumed":
        period = IDLE_PERIOD; canvas.dataset.state = "idle";
        break;
    }
  }
  document.addEventListener("veilleur:event", (e) => onEvent(e.detail.name, e.detail.data));

  // L'écho s'allume quand le faisceau franchit son angle.
  const crossed = (from, to, a) => {
    const d = (to - from + TAU) % TAU, x = (a - from + TAU) % TAU;
    return x <= d;
  };

  function draw(now) {
    const dt = Math.min(64, now - last); last = now;
    const prev = sweep;
    if (!reducedMotion && !document.hidden) sweep = (sweep + (dt / period) * TAU) % TAU;
    const c = size / 2, R = c - 1.5;
    ctx.clearRect(0, 0, size, size);

    // Cadran
    ctx.fillStyle = "rgba(62, 240, 166, 0.06)";
    ctx.beginPath(); ctx.arc(c, c, R, 0, TAU); ctx.fill();
    ctx.strokeStyle = "rgba(62, 240, 166, 0.55)"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(c, c, R, 0, TAU); ctx.stroke();
    ctx.strokeStyle = "rgba(62, 240, 166, 0.2)";
    ctx.beginPath(); ctx.arc(c, c, R * 0.55, 0, TAU); ctx.moveTo(c - R, c); ctx.lineTo(c + R, c); ctx.moveTo(c, c - R); ctx.lineTo(c, c + R); ctx.stroke();

    // Faisceau : un secteur dégradé qui traîne derrière la ligne
    if (!reducedMotion) {
      const trail = 0.9;
      for (let i = 0; i < 12; i++) {
        const a0 = sweep - (trail * (i + 1)) / 12, a1 = sweep - (trail * i) / 12;
        ctx.fillStyle = `rgba(62, 240, 166, ${0.22 * (1 - i / 12)})`;
        ctx.beginPath(); ctx.moveTo(c, c); ctx.arc(c, c, R, a0, a1); ctx.closePath(); ctx.fill();
      }
      ctx.strokeStyle = "rgba(160, 255, 215, 0.9)"; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(c, c); ctx.lineTo(c + Math.cos(sweep) * R, c + Math.sin(sweep) * R); ctx.stroke();
    }

    // Échos
    for (const b of blips) {
      if (!b.lit && crossed(prev, sweep, b.angle)) b.lit = now;
      if (!b.lit) continue;
      const age = (now - b.lit) / 1000, life = Math.max(0, 1 - age / 6);
      if (life <= 0) continue;
      const x = c + Math.cos(b.angle) * b.r * R, y = c + Math.sin(b.angle) * b.r * R;
      ctx.globalAlpha = life;
      ctx.shadowColor = COLORS[b.kind]; ctx.shadowBlur = 6;
      ctx.fillStyle = COLORS[b.kind];
      ctx.beginPath(); ctx.arc(x, y, b.kind === "source" ? 1.6 : 2.3, 0, TAU); ctx.fill();
      if (age < 0.6) { // onde à l'allumage
        ctx.strokeStyle = COLORS[b.kind]; ctx.lineWidth = 1;
        ctx.globalAlpha = 1 - age / 0.6;
        ctx.beginPath(); ctx.arc(x, y, 2 + age * 10, 0, TAU); ctx.stroke();
      }
      ctx.shadowBlur = 0; ctx.globalAlpha = 1;
    }
    for (let i = blips.length - 1; i >= 0; i--) {
      if (blips[i].lit && now - blips[i].lit > 6000) blips.splice(i, 1);
    }
    ctx.fillStyle = "#3ef0a6"; ctx.beginPath(); ctx.arc(c, c, 1.6, 0, TAU); ctx.fill();
    requestAnimationFrame(draw);
  }

  new ResizeObserver(resize).observe(canvas);
  resize();
  requestAnimationFrame(draw);
})();
