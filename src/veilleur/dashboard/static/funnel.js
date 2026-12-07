// Entonnoir de sobriété en particules : chaque article du dernier run est une particule.
// Les piégés rougissent et partent en quarantaine, les doublons se désintègrent, les hors
// sujet tombent ; seules quelques particules atteignent le LLM, puis la base.
// Données : /api/funnel (résumé du run réel). Libellés insérés via textContent.
(() => {
  "use strict";
  const canvas = document.getElementById("funnel-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const legend = document.getElementById("funnel-legend");
  const headline = document.getElementById("funnel-headline");
  const replay = document.getElementById("funnel-replay");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const COLORS = {
    flow: "#cdbbff", quarantine: "#ff4d6d", fall: "#5f7a76", merge: "#b48cff",
    fade: "#3f6461", wait: "#9466ff", question: "#f5c04a", arrive: "#3ef0a6",
  };
  const MAX_PARTICLES = 320;
  let data = null, particles = [], sparks = [], start = 0, width = 0, height = 0, dpr = 1;
  let gateX = [], tubeHalf = [], visible = true;

  // ─── Géométrie : un tube qui se resserre au fil des portes ───
  function layoutGeometry() {
    const rect = canvas.getBoundingClientRect();
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = rect.width; height = rect.height;
    canvas.width = Math.round(width * dpr); canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (!data) return;
    const n = data.gates.length, left = Math.min(70, width * 0.08), right = width - Math.min(90, width * 0.13);
    gateX = data.gates.map((_, i) => left + ((right - left) * i) / (n - 1));
    // Rayon du tube à chaque porte : proportionnel aux articles encore en lice.
    const alive = data.gates.map((_, gate) =>
      data.groups.filter((g) => g.gate >= gate).reduce((s, g) => s + g.count, 0));
    const max = Math.max(1, alive[0]);
    tubeHalf = alive.map((a) => 14 + Math.sqrt(a / max) * Math.min(70, height * 0.24, width * 0.12));
  }
  const cy = () => height * 0.5;
  // Bande haute pour les sorties latérales (quarantaine, questions), toujours dans le cadre.
  const exitY = () => Math.max(30, cy() - tubeHalf[0] - 26);
  function halfAt(x) {
    if (x <= gateX[0]) return tubeHalf[0];
    for (let i = 1; i < gateX.length; i++) {
      if (x <= gateX[i]) {
        const t = (x - gateX[i - 1]) / (gateX[i] - gateX[i - 1]);
        return tubeHalf[i - 1] + (tubeHalf[i] - tubeHalf[i - 1]) * t;
      }
    }
    return tubeHalf[tubeHalf.length - 1];
  }

  // ─── Particules ───
  function seeded(seed) { let s = seed; return () => (s = (s * 16807) % 2147483647) / 2147483647; }
  function build() {
    const rand = seeded(7);
    const total = data.groups.reduce((s, g) => s + g.count, 0) || 1;
    const scale = Math.min(1, MAX_PARTICLES / total);
    particles = [];
    for (const group of data.groups) {
      const n = Math.max(1, Math.round(group.count * scale));
      for (let i = 0; i < n; i++) {
        particles.push({
          group, fate: group.fate, gate: group.gate,
          delay: rand() * 2600, lane: rand() * 2 - 1, z: rand(), speed: 0.17 + rand() * 0.08,
          x: 0, y: 0, vy: 0, alpha: 1, size: 1, state: "flow", color: COLORS.flow, t: 0, dest: rand(),
        });
      }
    }
    particles.sort((p, q) => p.z - q.z); // les plus lointaines d'abord : effet de profondeur
    sparks = [];
    start = performance.now();
  }

  function step(p, now, dt) {
    const elapsed = now - start - p.delay;
    if (elapsed < 0) { p.alpha = 0; return; }
    const stop = p.fate === "arrive" ? gateX[gateX.length - 1] + 30 + p.dest * 40
      : p.fate === "wait" ? gateX[p.gate] - 18 - p.dest * 26 : gateX[p.gate];
    if (p.state === "flow") {
      p.x = gateX[0] - 50 + elapsed * p.speed;
      p.y = cy() + p.lane * halfAt(p.x) * 0.82;
      p.alpha = Math.min(1, elapsed / 300);
      if (p.x >= stop) {
        p.x = stop;
        p.state = p.fate;
        p.t = now;
        if (p.fate === "merge") {
          for (let k = 0; k < 3; k++) sparks.push({ x: p.x, y: p.y, vx: (Math.random() - 0.5) * 0.08, vy: (Math.random() - 0.5) * 0.08, life: 1 });
        }
      }
      return;
    }
    const age = (now - p.t) / 1000;
    switch (p.state) {
      case "quarantine": { // monte vers la boîte de quarantaine
        p.color = COLORS.quarantine;
        const tx = gateX[p.gate] - 20 + p.dest * 40, ty = exitY() + p.lane * 6;
        p.x += (tx - p.x) * Math.min(1, dt * 0.004); p.y += (ty - p.y) * Math.min(1, dt * 0.004);
        break;
      }
      case "question": {
        p.color = COLORS.question;
        const tx = gateX[p.gate] - 12 + p.dest * 24, ty = exitY() + p.lane * 5;
        p.x += (tx - p.x) * Math.min(1, dt * 0.004); p.y += (ty - p.y) * Math.min(1, dt * 0.004);
        break;
      }
      case "fall":
        p.color = COLORS.fall;
        p.vy += dt * 0.0009; p.y += p.vy * dt; p.x += dt * 0.02;
        p.alpha = Math.max(0, 1 - age * 0.8);
        break;
      case "merge":
        p.color = COLORS.merge; p.size = Math.max(0, 1 - age * 2.5); p.alpha = p.size;
        break;
      case "fade":
        p.color = COLORS.fade; p.alpha = Math.max(0, 1 - age * 1.2);
        break;
      case "wait":
        p.color = COLORS.wait; p.alpha = 0.55 + 0.45 * Math.sin(now / 260 + p.dest * 6);
        break;
      case "arrive":
        p.color = COLORS.arrive; p.size = 1.5;
        break;
    }
  }

  // ─── Dessin ───
  function drawTube() {
    const c = cy();
    const grad = ctx.createLinearGradient(gateX[0], 0, gateX[gateX.length - 1], 0);
    grad.addColorStop(0, "rgba(62, 240, 166, 0.10)");
    grad.addColorStop(0.75, "rgba(148, 102, 255, 0.14)");
    grad.addColorStop(1, "rgba(62, 240, 166, 0.16)");
    ctx.beginPath();
    ctx.moveTo(gateX[0] - 50, c - tubeHalf[0]);
    gateX.forEach((x, i) => ctx.lineTo(x, c - tubeHalf[i]));
    ctx.lineTo(gateX[gateX.length - 1] + 80, c - tubeHalf[tubeHalf.length - 1]);
    ctx.lineTo(gateX[gateX.length - 1] + 80, c + tubeHalf[tubeHalf.length - 1]);
    for (let i = gateX.length - 1; i >= 0; i--) ctx.lineTo(gateX[i], c + tubeHalf[i]);
    ctx.lineTo(gateX[0] - 50, c + tubeHalf[0]);
    ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();
    ctx.strokeStyle = "rgba(180, 140, 255, 0.35)"; ctx.lineWidth = 1; ctx.stroke();

    gateX.forEach((x, i) => { // anneaux des portes, en perspective
      const isLlm = data.gates[i] === "LLM", isBase = i === gateX.length - 1;
      const color = isLlm ? "#b48cff" : isBase ? "#3ef0a6" : "rgba(62, 240, 166, 0.7)";
      ctx.save();
      ctx.shadowColor = color; ctx.shadowBlur = isLlm ? 22 : 10;
      ctx.strokeStyle = color; ctx.lineWidth = isLlm ? 2.5 : 1.5;
      const rx = Math.min(7 + tubeHalf[i] * 0.18, (gateX[1] - gateX[0]) * 0.3);
      ctx.beginPath(); ctx.ellipse(x, c, rx, tubeHalf[i] + 4, 0, 0, Math.PI * 2); ctx.stroke();
      ctx.restore();
      ctx.fillStyle = isLlm ? "#d7c6ff" : "#9fb8b3";
      ctx.font = "600 10px 'JetBrains Mono', monospace"; ctx.textAlign = "center";
      const spacing = gateX[1] - gateX[0], name = data.gates[i].toUpperCase();
      ctx.fillText(spacing < 72 && name.length > 4 ? `${name.slice(0, 3)}.` : name, x, c + tubeHalf[i] + 22);
      const alive = data.groups.filter((g) => g.gate >= i && !(i === gateX.length - 1 && g.fate !== "arrive"))
        .reduce((s, g) => s + g.count, 0);
      ctx.fillStyle = "#ffffff"; ctx.font = "700 15px 'Barlow Condensed', sans-serif";
      ctx.fillText(String(isBase ? countOf("arrive") : alive), x, c + tubeHalf[i] + 40);
    });
    // Boîtes de sortie : quarantaine et questions
    label(`QUARANTAINE · ${countOf("quarantine")}`, gateX[1], exitY() - 14, COLORS.quarantine);
    if (countOf("question")) label(`QUESTIONS · ${countOf("question")}`, gateX[5], exitY() - 14, COLORS.question);
  }
  function label(text, x, y, color) {
    ctx.fillStyle = color; ctx.font = "600 9px 'JetBrains Mono', monospace"; ctx.textAlign = "center";
    ctx.fillText(text, x, y);
  }
  const countOf = (fate) => data.groups.filter((g) => g.fate === fate).reduce((s, g) => s + g.count, 0);

  function drawParticles() {
    for (const p of particles) {
      if (p.alpha <= 0.01 || p.size <= 0.01) continue;
      const r = (1.4 + p.z * 1.9) * p.size;
      ctx.globalAlpha = p.alpha * (0.45 + p.z * 0.55);
      ctx.fillStyle = p.color;
      if (p.state === "arrive" || p.state === "quarantine" || p.state === "question") {
        ctx.shadowColor = p.color; ctx.shadowBlur = 8;
      }
      ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, Math.PI * 2); ctx.fill();
      ctx.shadowBlur = 0;
    }
    for (const s of sparks) {
      ctx.globalAlpha = Math.max(0, s.life);
      ctx.fillStyle = COLORS.merge;
      ctx.fillRect(s.x, s.y, 1.5, 1.5);
    }
    ctx.globalAlpha = 1;
  }

  function frame(now) {
    if (!data || !visible || document.hidden) { requestAnimationFrame(frame); return; }
    const dt = Math.min(48, now - (frame.last || now)); frame.last = now;
    ctx.clearRect(0, 0, width, height);
    drawTube();
    for (const p of particles) step(p, now, dt);
    for (const s of sparks) { s.x += s.vx * dt; s.y += s.vy * dt; s.life -= dt * 0.0015; }
    sparks = sparks.filter((s) => s.life > 0);
    drawParticles();
    if (now - start > 12000 && !reducedMotion) build(); // rejoue en boucle
    requestAnimationFrame(frame);
  }

  function finalState() { // mouvement réduit : l'état final, sans animation
    const now = performance.now();
    start = now - 60000;
    for (let i = 0; i < 400; i++) for (const p of particles) step(p, now - 60000 + i * 150, 150);
  }

  // ─── Légende et titre ───
  function renderText() {
    const fmt = new Intl.NumberFormat("fr-FR");
    headline.replaceChildren();
    const parts = [
      [fmt.format(data.collected), " articles lus"],
      [fmt.format(data.llm.sent), " envoyés au LLM"],
      [fmt.format(countOf("arrive")), " opportunité(s) créée(s)"],
      [`${data.llm.cost_usd.toFixed(4)} $`, data.llm.saved_ratio != null ? ` · ${Math.round(data.llm.saved_ratio * 100)} % de tokens économisés` : ""],
    ];
    parts.forEach(([strong, rest], i) => {
      if (i) headline.append(" → ");
      const b = document.createElement("strong"); b.className = "text-white"; b.textContent = strong;
      headline.append(b, rest);
    });
    legend.replaceChildren();
    for (const g of data.groups) {
      const li = document.createElement("li"); li.className = "flex items-center gap-2";
      const dot = document.createElement("span"); dot.className = "h-2 w-2 shrink-0 rounded-full";
      dot.style.background = COLORS[g.fate];
      const text = document.createElement("span");
      text.textContent = `${g.count} ${g.label}`;
      li.append(dot, text); legend.append(li);
    }
  }

  async function load() {
    let next;
    try {
      const res = await fetch("/api/funnel");
      if (!res.ok) return;
      next = await res.json();
    } catch { return; }
    if (!next || !Array.isArray(next.gates)) { headline.textContent = "Aucun run terminé pour l'instant : lancez un run."; return; }
    data = next;
    layoutGeometry(); build(); renderText();
    if (reducedMotion) finalState();
  }

  new ResizeObserver(() => { layoutGeometry(); }).observe(canvas);
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(canvas);
  replay?.addEventListener("click", () => { if (data) build(); });
  window.veilleurFunnel = { refresh: load };
  load();
  requestAnimationFrame(frame);
})();
