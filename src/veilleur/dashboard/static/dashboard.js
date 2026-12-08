// Salle de contrôle : horloge, flux SSE, bandeau défilant, graphiques de sobriété.
// Tout texte venu du journal est inséré via textContent (jamais innerHTML) :
// le contenu collecté sur le web reste une donnée, même côté navigateur.
(() => {
  "use strict";

  const TYPE_LABELS = {
    scheduled_event: "Événement", anniversary: "Anniversaire", hot_news: "Actu chaude",
    human_story: "Histoire humaine", trend: "Tendance", highlight_day: "Journée clé",
  };

  // ─── Horloge ───
  const clock = document.getElementById("clock");
  const tick = () => { clock.textContent = new Date().toLocaleTimeString("fr-FR"); };
  tick(); setInterval(tick, 1000);

  // ─── Rafraîchissement des panneaux ───
  const refresh = (...ids) => {
    ids.forEach((id) => {
      const el = document.getElementById(id);
      if (el) htmx.trigger(el, "refresh");
    });
    if (ids.includes("feed")) { window.veilleurField?.refresh(); window.veilleurGraph?.refresh(); }
  };
  document.body.addEventListener("themes-changed", () => refresh("kpis", "feed"));

  // ─── Journal en direct ───
  const live = document.getElementById("live");
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const describe = (ev) => {
    switch (ev.event) {
      case "opportunity":
        return { icon: "◆", color: "text-pitch", label: `${ev.status === "created" ? "Nouvelle" : "Déjà connue"} · ${TYPE_LABELS[ev.type] || ev.type}`, text: ev.title, score: ev.score && ev.score.total };
      case "question":
        return { icon: "?", color: "text-signal", label: "Question posée", text: ev.question };
      case "security_quarantine":
        return { icon: "⛨", color: "text-alarm", label: "Quarantaine", text: ev.title };
      case "run_started":
        return { icon: "▶", color: "text-muted", label: "Run démarré", text: ev.run_id };
      case "run_finished":
        return { icon: "■", color: "text-muted", label: "Run terminé", text: `${ev.created} créée(s) · ${(ev.llm && ev.llm.cost_usd || 0).toFixed(5)} $` };
      case "run_failed":
        return { icon: "✕", color: "text-alarm", label: "Run en échec", text: ev.error };
      case "run_resumed":
        return { icon: "↺", color: "text-amber", label: "Reprise après crash", text: `${ev.replayed} écriture(s) rejouée(s)` };
      default:
        return null;
    }
  };
  const pushLive = (ev, flash) => {
    const d = describe(ev);
    if (!d || !live) return;
    const li = el("li", `flex gap-3 px-4 py-2.5 ${flash ? "flash" : ""}`);
    li.append(el("span", `mt-0.5 w-4 text-center font-mono ${d.color}`, d.icon));
    const body = el("div", "min-w-0 flex-1");
    const head = el("div", "flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-widest text-muted");
    head.append(el("span", d.color, d.label));
    head.append(el("time", "", new Date(ev.ts).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })));
    body.append(head, el("p", "truncate text-sm text-slate-200", d.text || ""));
    li.append(body);
    if (d.score !== undefined) li.append(el("span", "font-display text-lg font-bold tabular-nums text-white", String(d.score)));
    live.prepend(li);
    while (live.children.length > 60) live.lastElementChild.remove();
  };
  window.veilleurLive = (events) => events.slice().reverse().forEach((ev) => pushLive(ev, false));

  // ─── Bandeau défilant ───
  const ticker = document.getElementById("ticker");
  const headlines = [];
  const renderTicker = () => {
    if (!headlines.length) return;
    ticker.replaceChildren();
    const items = headlines.slice(0, 12);
    for (const round of [0, 1]) {  // doublé pour un défilement continu
      for (const h of items) {
        const span = el("span", "px-6");
        span.append(el("span", "text-pitch", `[${h.score}] `), el("span", "text-slate-300", h.title));
        if (round) span.setAttribute("aria-hidden", "true");
        ticker.append(span, el("span", "text-edge", "•"));
      }
    }
  };
  window.veilleurTicker = (items) => {
    items.forEach((i) => headlines.push(i));
    renderTicker();
  };

  // Chargement initial du journal (partiel HTMX contenant un bloc JSON échappé).
  document.body.addEventListener("htmx:afterSwap", (e) => {
    const data = e.detail.target.querySelector && e.detail.target.querySelector("#live-data");
    if (!data) return;
    let events = [];
    try { events = JSON.parse(data.textContent); } catch { return; }
    data.remove();
    window.veilleurLive(events);
    window.veilleurTicker(events
      .filter((ev) => ev.event === "opportunity" && ev.status === "created")
      .map((ev) => ({ score: ev.score ? ev.score.total : "-", title: ev.title })));
  });

  // ─── SSE ───
  const badge = document.getElementById("live-badge");
  const label = document.getElementById("live-label");
  const setState = (state, text) => { badge.dataset.state = state; label.textContent = text; };
  const source = new EventSource("/events");
  source.onopen = () => setState("on", "en direct");
  source.onerror = () => setState("err", "reconnexion…");
  const on = (name, handler) => source.addEventListener(name, (msg) => {
    let ev; try { ev = JSON.parse(msg.data); } catch { return; }
    document.dispatchEvent(new CustomEvent("veilleur:event", { detail: { name, data: ev } }));
    pushLive(ev, true);
    handler(ev);
  });
  let pending;
  const debounced = (...ids) => { clearTimeout(pending); pending = setTimeout(() => refresh(...ids), 600); };
  on("opportunity", (ev) => {
    if (ev.status === "created") {
      headlines.unshift({ score: ev.score ? ev.score.total : "-", title: ev.title });
      renderTicker();
    }
    debounced("feed", "kpis");
  });
  on("question", () => debounced("questions", "kpis"));
  on("security_quarantine", () => debounced("security", "kpis"));
  on("run_started", () => refresh("runs"));
  on("source_collected", () => {}); // écho sur le radar uniquement
  ["run_finished", "run_failed", "run_resumed"].forEach((n) => on(n, () => {
    refresh("runs", "kpis", "feed", "security", "sources", "questions");
    loadCharts();
    window.veilleurFunnel?.refresh();
  }));

  // ─── Graphiques (palette cosmique validée : daltonisme et contraste sur #08161a) ───
  const SERIES = [
    { key: "input_tokens", label: "Entrée", color: "#9466ff" },
    { key: "output_tokens", label: "Sortie", color: "#c98a20" },
    { key: "cache_tokens", label: "Lus en cache", color: "#14b27b" },
  ];
  const TEXT = "#c4d6d2", GRID = "rgba(138,166,163,0.12)", SURFACE = "#08161a";
  Chart.defaults.color = TEXT;
  Chart.defaults.font.family = "Inter, system-ui, sans-serif";
  Chart.defaults.font.size = 11;
  const baseOptions = (stacked) => ({
    responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: stacked, position: "bottom", labels: { boxWidth: 10, boxHeight: 10, usePointStyle: true, pointStyle: "rectRounded", padding: 14 } },
      tooltip: { backgroundColor: "#0c2026", borderColor: "#173236", borderWidth: 1, titleFont: { family: "JetBrains Mono" }, bodyFont: { family: "JetBrains Mono" }, padding: 10 },
    },
    scales: {
      x: { stacked, grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 6 } },
      y: { stacked, beginAtZero: true, grid: { color: GRID }, border: { display: false }, ticks: { maxTicksLimit: 5 } },
    },
  });
  const bar = (color) => ({ backgroundColor: color, borderColor: SURFACE, borderWidth: { top: 2, left: 0, right: 0, bottom: 0 }, borderRadius: 4, borderSkipped: "bottom", maxBarThickness: 28 });
  let tokensChart, costChart;
  const fmt = new Intl.NumberFormat("fr-FR");

  async function loadCharts() {
    let points;
    try { points = await (await fetch("/api/costs")).json(); } catch { return; }
    const labels = points.map((p) => p.label);
    const tokenSets = SERIES.map((s) => ({ label: s.label, data: points.map((p) => p[s.key]), ...bar(s.color) }));
    const costSet = [{ label: "Coût (USD)", data: points.map((p) => p.cost_usd), ...bar("#9466ff") }];
    if (tokensChart) {
      tokensChart.data.labels = labels; tokensChart.data.datasets = tokenSets; tokensChart.update();
      costChart.data.labels = labels; costChart.data.datasets = costSet; costChart.update();
    } else {
      const tOpts = baseOptions(true);
      tOpts.plugins.tooltip.callbacks = { label: (c) => ` ${c.dataset.label} : ${fmt.format(c.parsed.y)}` };
      tokensChart = new Chart(document.getElementById("tokens-chart"), { type: "bar", data: { labels, datasets: tokenSets }, options: tOpts });
      const cOpts = baseOptions(false);
      cOpts.plugins.tooltip.callbacks = { label: (c) => ` ${c.parsed.y.toFixed(5)} $` };
      cOpts.scales.y.ticks.callback = (v) => `${Number(v).toFixed(4)} $`;
      costChart = new Chart(document.getElementById("cost-chart"), { type: "bar", data: { labels, datasets: costSet }, options: cOpts });
    }
    renderCostTable(points);
  }

  function renderCostTable(points) {
    const wrap = document.getElementById("cost-table");
    const table = el("table", "w-full text-left font-mono text-xs");
    const head = el("tr", "text-muted");
    ["Run", "Entrée", "Sortie", "Cache", "Économisés", "Coût $"].forEach((h) => head.append(el("th", "px-4 py-2 font-normal", h)));
    const thead = el("thead", "sticky top-0 bg-panel"); thead.append(head);
    const tbody = el("tbody", "divide-y divide-edge");
    points.slice().reverse().forEach((p) => {
      const tr = el("tr");
      [p.label, fmt.format(p.input_tokens), fmt.format(p.output_tokens), fmt.format(p.cache_tokens), fmt.format(p.saved_tokens), p.cost_usd.toFixed(5)]
        .forEach((v) => tr.append(el("td", "px-4 py-1.5 tabular-nums", v)));
      tbody.append(tr);
    });
    table.append(thead, tbody);
    wrap.replaceChildren(table);
  }
  window.toggleCostTable = () => document.getElementById("cost-table").classList.toggle("hidden");

  loadCharts();
})();
