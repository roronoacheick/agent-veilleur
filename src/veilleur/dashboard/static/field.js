// Terrain 3D : chaque opportunité est une colonne lumineuse posée sur la surface de son sport.
//   hauteur = score · couleur = famille · forme = type exact · rouge + anneau = sujet sensible
// La surface suit le filtre « discipline » : pelouse, parquet, ou terrain générique pour
// un sport ajouté sans code. Le texte venu du web n'est inséré que via textContent.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";

// Palette validée (daltonisme + contraste, toutes paires) sur la surface #08161a.
const FAMILIES = {
  actu: { label: "Actu", color: "#9466ff" },
  agenda: { label: "Agenda", color: "#c98a20" },
  memoire: { label: "Mémoire", color: "#1e9bd7" },
  humain: { label: "Humain", color: "#14b27b" },
};
const SENSITIVE = "#ff4d6d";
const TYPES = {
  hot_news: { family: "actu", sides: 32, label: "Actu chaude" },
  trend: { family: "actu", sides: 3, label: "Tendance" },
  scheduled_event: { family: "agenda", sides: 4, label: "Événement" },
  highlight_day: { family: "agenda", sides: 6, label: "Journée clé" },
  anniversary: { family: "memoire", sides: 5, label: "Anniversaire" },
  human_story: { family: "humain", sides: 8, label: "Histoire humaine" },
};
const MAX_HEIGHT = 2.4;
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const root = document.getElementById("field");
const form = document.getElementById("filters");
const tip = document.getElementById("field-tip");
const caption = document.getElementById("field-caption");
const legend = document.getElementById("field-legend");

// ─── Surfaces dessinées à la volée (aucune image externe) ───

const PX = 40; // pixels par mètre
function canvas(w, h) {
  const c = document.createElement("canvas");
  c.width = Math.round(w * PX);
  c.height = Math.round(h * PX);
  return [c, c.getContext("2d")];
}

function footballPitch() {
  const W = 105, H = 68, M = 4;
  const [c, g] = canvas(W + 2 * M, H + 2 * M);
  const [lc, lg] = canvas(W + 2 * M, H + 2 * M);
  g.fillStyle = "#0a3a22"; g.fillRect(0, 0, c.width, c.height);
  for (let i = 0; i < 14; i++) { // bandes de tonte
    g.fillStyle = i % 2 ? "#0c4527" : "#0a3d23";
    g.fillRect((M + (i * W) / 14) * PX, M * PX, (W / 14) * PX + 1, H * PX);
  }
  for (const ctx of [g, lg]) {
    ctx.strokeStyle = ctx.fillStyle = ctx === g ? "rgba(235,255,245,0.85)" : "#ffffff";
    ctx.setTransform(PX, 0, 0, PX, M * PX, M * PX);
    ctx.lineWidth = 0.14;
    ctx.strokeRect(0, 0, W, H);
    ctx.beginPath(); ctx.moveTo(W / 2, 0); ctx.lineTo(W / 2, H); ctx.stroke();
    ctx.beginPath(); ctx.arc(W / 2, H / 2, 9.15, 0, Math.PI * 2); ctx.stroke();
    for (const side of [0, 1]) {
      const x = side ? W : 0, dir = side ? -1 : 1;
      ctx.strokeRect(side ? W - 16.5 : 0, (H - 40.32) / 2, 16.5, 40.32);
      ctx.strokeRect(side ? W - 5.5 : 0, (H - 18.32) / 2, 5.5, 18.32);
      ctx.beginPath(); ctx.arc(x + dir * 11, H / 2, 0.25, 0, Math.PI * 2); ctx.fill();
      const a = Math.acos(5.5 / 9.15);
      ctx.beginPath();
      side ? ctx.arc(x - 11, H / 2, 9.15, Math.PI - a, Math.PI + a) : ctx.arc(x + 11, H / 2, 9.15, -a, a);
      ctx.stroke();
    }
    for (const [cx, cy, s] of [[0, 0, 0], [W, 0, 0.5], [W, H, 1], [0, H, 1.5]]) {
      ctx.beginPath(); ctx.arc(cx, cy, 1, s * Math.PI, (s + 0.5) * Math.PI); ctx.stroke();
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  return { map: c, lines: lc, size: [(W + 2 * M) / 10, (H + 2 * M) / 10], label: "Pelouse" };
}

function basketballCourt() {
  const W = 28, H = 15, M = 1.5;
  const [c, g] = canvas(W + 2 * M, H + 2 * M);
  const [lc, lg] = canvas(W + 2 * M, H + 2 * M);
  g.fillStyle = "#3a1f10"; g.fillRect(0, 0, c.width, c.height);
  const plank = 0.42;
  for (let y = 0; y * plank < H + 2 * M; y++) { // lames de parquet décalées
    let x = -((y * 1.7) % 3.2);
    while (x < W + 2 * M) {
      const len = 2.4 + ((y * 7 + Math.floor(x)) % 5) * 0.35;
      const tone = 48 + ((y * 13 + Math.floor(x * 3)) % 9) * 4;
      g.fillStyle = `rgb(${tone + 70}, ${tone + 26}, ${tone - 18})`;
      g.fillRect(x * PX, y * plank * PX, len * PX - 2, plank * PX - 2);
      x += len;
    }
  }
  g.fillStyle = "rgba(10, 8, 20, 0.35)"; g.fillRect(0, 0, c.width, c.height); // éclairage nocturne
  for (const ctx of [g, lg]) {
    ctx.setTransform(PX, 0, 0, PX, M * PX, M * PX);
    if (ctx === g) { // raquettes peintes aux couleurs de la DA
      ctx.fillStyle = "rgba(148, 102, 255, 0.45)";
      ctx.fillRect(0, (H - 4.9) / 2, 5.8, 4.9);
      ctx.fillRect(W - 5.8, (H - 4.9) / 2, 5.8, 4.9);
      ctx.beginPath(); ctx.arc(W / 2, H / 2, 1.8, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(62, 240, 166, 0.35)"; ctx.fill();
    }
    ctx.strokeStyle = ctx === g ? "rgba(255,250,240,0.9)" : "#ffffff";
    ctx.lineWidth = 0.06;
    ctx.strokeRect(0, 0, W, H);
    ctx.beginPath(); ctx.moveTo(W / 2, 0); ctx.lineTo(W / 2, H); ctx.stroke();
    ctx.beginPath(); ctx.arc(W / 2, H / 2, 1.8, 0, Math.PI * 2); ctx.stroke();
    for (const side of [0, 1]) {
      const x0 = side ? W : 0, dir = side ? -1 : 1, hoop = x0 + dir * 1.575;
      ctx.strokeRect(side ? W - 5.8 : 0, (H - 4.9) / 2, 5.8, 4.9);
      ctx.beginPath(); ctx.arc(x0 + dir * 5.8, H / 2, 1.8, 0, Math.PI * 2); ctx.stroke();
      const corner = H / 2 - 0.9, a = Math.asin(corner / 6.75), reach = hoop + dir * 6.75 * Math.cos(a);
      ctx.beginPath(); ctx.moveTo(x0, 0.9); ctx.lineTo(reach, 0.9); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(x0, H - 0.9); ctx.lineTo(reach, H - 0.9); ctx.stroke();
      ctx.beginPath();
      side ? ctx.arc(hoop, H / 2, 6.75, Math.PI - a, Math.PI + a) : ctx.arc(hoop, H / 2, 6.75, -a, a);
      ctx.stroke();
      ctx.beginPath(); ctx.arc(hoop, H / 2, 0.23, 0, Math.PI * 2); ctx.stroke();
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  return { map: c, lines: lc, size: [((W + 2 * M) * 11) / 31, ((H + 2 * M) * 11) / 31], label: "Parquet" };
}

function genericArena() { // sport ajouté depuis le dashboard : terrain neutre, aucune ligne à coder
  const W = 100, H = 64;
  const [c, g] = canvas(W, H);
  const [lc, lg] = canvas(W, H);
  g.fillStyle = "#0b1d24"; g.fillRect(0, 0, c.width, c.height);
  for (const ctx of [g, lg]) {
    ctx.setTransform(PX, 0, 0, PX, 0, 0);
    ctx.strokeStyle = ctx === g ? "rgba(180, 140, 255, 0.5)" : "#b48cff";
    ctx.lineWidth = 0.08;
    for (let x = 0; x <= W; x += 8) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke(); }
    for (let y = 0; y <= H; y += 8) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke(); }
    ctx.lineWidth = 0.25; ctx.strokeRect(1, 1, W - 2, H - 2);
    ctx.beginPath(); ctx.arc(W / 2, H / 2, 9, 0, Math.PI * 2); ctx.stroke();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  return { map: c, lines: lc, size: [10.5, 6.7], label: "Terrain" };
}

const SURFACES = { football: footballPitch, basketball: basketballCourt };
const surfaceCache = {};
function surfaceFor(slug) {
  const key = SURFACES[slug] ? slug : "generic";
  surfaceCache[key] ||= (SURFACES[slug] || genericArena)();
  return surfaceCache[key];
}

// ─── Scène ───

function webglAvailable() {
  try {
    const c = document.createElement("canvas");
    return !!(window.WebGL2RenderingContext && c.getContext("webgl2"));
  } catch { return false; }
}

if (!root) {
  // pas de terrain sur cette page
} else if (!webglAvailable()) {
  caption.textContent = "Votre navigateur ne gère pas la 3D : le flux ci-dessous liste les mêmes opportunités.";
} else {
  start();
}

function start() {
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.domElement.setAttribute("role", "img");
  renderer.domElement.setAttribute("aria-label",
    "Terrain 3D des opportunités : hauteur selon le score, couleur selon la famille, forme selon le type");
  root.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x030a0b, 0.035);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 200);
  camera.position.set(0, 7.2, 10.5);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 0.6, 0);
  controls.enableDamping = true;
  controls.enablePan = false;
  controls.minDistance = 7;
  controls.maxDistance = 18;
  controls.minPolarAngle = 0.45;
  controls.maxPolarAngle = 1.3;
  controls.autoRotate = !reducedMotion;
  controls.autoRotateSpeed = 0.35;
  let idleTimer;
  controls.addEventListener("start", () => { controls.autoRotate = false; clearTimeout(idleTimer); });
  controls.addEventListener("end", () => {
    if (!reducedMotion) idleTimer = setTimeout(() => { controls.autoRotate = true; }, 8000);
  });

  // Lumières de stade, la nuit
  scene.add(new THREE.HemisphereLight(0x7a5cff, 0x04110f, 0.55));
  const moon = new THREE.DirectionalLight(0xbfe8ff, 0.35);
  moon.position.set(-6, 10, 4);
  scene.add(moon);
  const towers = new THREE.Group();
  for (const [x, z] of [[-7.2, -5], [7.2, -5], [-7.2, 5], [7.2, 5]]) {
    const mast = new THREE.Mesh(
      new THREE.CylinderGeometry(0.05, 0.08, 5.2, 8),
      new THREE.MeshStandardMaterial({ color: 0x1a2a2e, roughness: 0.8 }),
    );
    mast.position.set(x, 2.6, z);
    const head = new THREE.Mesh(
      new THREE.BoxGeometry(0.9, 0.45, 0.12),
      new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: 0xeaf6ff, emissiveIntensity: 2.2 }),
    );
    head.position.set(x * 0.98, 5.3, z * 0.98);
    head.lookAt(0, 0, 0);
    const spot = new THREE.SpotLight(0xdff3ff, 2.4, 30, 0.55, 0.6, 0);
    spot.position.copy(head.position);
    spot.target.position.set(x * -0.15, 0, z * -0.15);
    towers.add(mast, head, spot, spot.target);
  }
  scene.add(towers);

  // Sol de l'arène, gradins stylisés, ciel étoilé
  const ground = new THREE.Mesh(
    new THREE.CircleGeometry(40, 64),
    new THREE.MeshStandardMaterial({ color: 0x041013, roughness: 1 }),
  );
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = -0.02;
  scene.add(ground);
  const grid = new THREE.GridHelper(60, 60, 0x1d3a3d, 0x0d2226);
  grid.position.y = -0.01;
  grid.material.transparent = true;
  grid.material.opacity = 0.35;
  scene.add(grid);
  const stands = new THREE.Group();
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x9466ff, transparent: true, opacity: 0.55 });
  for (const [w, d, x, z, ry] of [[13, 1.4, 0, -5.6, 0], [13, 1.4, 0, 5.6, Math.PI], [1.4, 9, -7.9, 0, 0], [1.4, 9, 7.9, 0, 0]]) {
    for (let step = 0; step < 3; step++) {
      const geo = new THREE.BoxGeometry(w + (w > d ? step * 0.6 : 0), 0.35, d + (d > w ? step * 0.6 : 0));
      const block = new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0x07181b, roughness: 0.9 }));
      const push = step * 0.55;
      block.position.set(x + Math.sign(x) * push, 0.18 + step * 0.35, z + Math.sign(z) * push);
      block.rotation.y = ry;
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo), edgeMat);
      edges.position.copy(block.position);
      edges.rotation.copy(block.rotation);
      stands.add(block, edges);
    }
  }
  scene.add(stands);
  const starGeo = new THREE.BufferGeometry();
  const stars = new Float32Array(1500 * 3);
  for (let i = 0; i < 1500; i++) {
    const r = 60 + Math.random() * 30, t = Math.random() * Math.PI * 2, p = Math.random() * 0.45 * Math.PI;
    stars.set([r * Math.cos(t) * Math.cos(p), r * Math.sin(p) + 4, r * Math.sin(t) * Math.cos(p)], i * 3);
  }
  starGeo.setAttribute("position", new THREE.BufferAttribute(stars, 3));
  scene.add(new THREE.Points(starGeo, new THREE.PointsMaterial({ color: 0xcfe9ff, size: 0.18, fog: false })));

  // Surface (deux plans pour un fondu enchaîné pelouse ↔ parquet)
  const surfaceMeshes = [0, 1].map(() => {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(1, 1),
      new THREE.MeshStandardMaterial({
        roughness: 0.75, metalness: 0, transparent: true, opacity: 0,
        emissive: 0xffffff, emissiveIntensity: 0.32,
      }),
    );
    mesh.rotation.x = -Math.PI / 2;
    scene.add(mesh);
    return mesh;
  });
  let activeSurface = 0;
  let currentSurfaceKey = null;
  const textureCache = new Map();
  function textures(surface) {
    if (!textureCache.has(surface)) {
      const map = new THREE.CanvasTexture(surface.map);
      const lines = new THREE.CanvasTexture(surface.lines);
      map.colorSpace = THREE.SRGBColorSpace;
      map.anisotropy = lines.anisotropy = renderer.capabilities.getMaxAnisotropy();
      textureCache.set(surface, { map, lines });
    }
    return textureCache.get(surface);
  }
  function showSurface(slug) {
    const surface = surfaceFor(slug);
    if (surface === currentSurfaceKey) return surface;
    currentSurfaceKey = surface;
    const next = surfaceMeshes[1 - activeSurface], prev = surfaceMeshes[activeSurface];
    const { map, lines } = textures(surface);
    next.material.map = map;
    next.material.emissiveMap = lines;
    next.material.needsUpdate = true;
    next.scale.set(surface.size[0], surface.size[1], 1);
    next.position.y = 0.001 * (activeSurface + 1);
    tween(next.material, "opacity", 1, 700);
    tween(prev.material, "opacity", 0, 700);
    activeSurface = 1 - activeSurface;
    return surface;
  }

  // Post-traitement : halo des colonnes et des projecteurs
  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), 0.75, 0.55, 0.62);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  // ─── Colonnes ───
  const columns = new THREE.Group();
  scene.add(columns);
  let hovered = null;
  const geometries = {};
  function geometryFor(sides) {
    if (!geometries[sides]) {
      const r = sides === 3 ? 0.14 : sides === 4 ? 0.12 : 0.105;
      const geo = new THREE.CylinderGeometry(r, r, 1, sides, 1);
      geo.translate(0, 0.5, 0); // la base reste au sol quand on étire
      if (sides === 4) geo.rotateY(Math.PI / 4);
      geometries[sides] = geo;
    }
    return geometries[sides];
  }
  const ringGeo = new THREE.RingGeometry(0.24, 0.3, 40);
  const tweens = [];
  function tween(obj, key, to, ms, delay = 0) {
    for (let i = tweens.length - 1; i >= 0; i--) if (tweens[i].obj === obj && tweens[i].key === key) tweens.splice(i, 1);
    if (reducedMotion) { obj[key] = to; return; }
    tweens.push({ obj, key, from: obj[key], to, ms, t0: performance.now() + delay });
  }
  const ease = (t) => 1 - Math.pow(1 - t, 3);

  function layout(n, size) {
    // Spirale à angle d'or : les meilleurs scores au centre, répartis sur toute la surface.
    const a = size[0] * 0.47, b = size[1] * 0.45, golden = Math.PI * (3 - Math.sqrt(5));
    return Array.from({ length: n }, (_, i) => {
      const r = Math.sqrt((i + 0.5) / Math.max(n, 1));
      return [Math.cos(i * golden) * r * a, Math.sin(i * golden) * r * b];
    });
  }

  function build(items, surface) {
    tip.hidden = true; // la colonne survolée peut disparaître
    hovered = null;
    for (const old of [...columns.children]) {
      tween(old.scale, "y", 0.001, 350);
      setTimeout(() => { columns.remove(old); old.traverse((o) => o.material?.dispose?.()); }, 400);
    }
    const ordered = [...items].sort((p, q) => q.score - p.score);
    const spots = layout(ordered.length, surface.size);
    ordered.forEach((item, i) => {
      const type = TYPES[item.type] || TYPES.hot_news;
      const color = new THREE.Color(item.sensitive ? SENSITIVE : FAMILIES[type.family].color);
      const material = new THREE.MeshStandardMaterial({
        color, emissive: color, emissiveIntensity: 0.55, roughness: 0.3, metalness: 0.1,
      });
      const column = new THREE.Mesh(geometryFor(type.sides), material);
      const holder = new THREE.Group();
      holder.position.set(spots[i][0], 0, spots[i][1]);
      holder.scale.y = 0.001;
      holder.add(column);
      holder.userData = { item, material, base: 0.55 };
      if (item.sensitive) {
        const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({
          color: SENSITIVE, transparent: true, opacity: 0.8, side: THREE.DoubleSide,
        }));
        ring.rotation.x = -Math.PI / 2;
        ring.position.y = 0.02;
        ring.userData.pulse = true;
        holder.add(ring);
      }
      columns.add(holder);
      const height = Math.max(0.15, (item.score / 100) * MAX_HEIGHT);
      tween(holder.scale, "y", height, 900, 380 + i * 22);
    });
  }

  // ─── Survol et clic ───
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  function setText(sel, text) { tip.querySelector(sel).textContent = text || ""; }
  function pick(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(columns.children, true).find((h) => h.object.parent?.userData.item);
    return hit ? hit.object.parent : null;
  }
  renderer.domElement.addEventListener("pointermove", (event) => {
    const holder = pick(event);
    if (hovered && hovered !== holder) hovered.userData.material.emissiveIntensity = hovered.userData.base;
    hovered = holder;
    renderer.domElement.style.cursor = holder ? "pointer" : "grab";
    if (!holder) { tip.hidden = true; return; }
    holder.userData.material.emissiveIntensity = 1.6;
    const item = holder.userData.item;
    const type = TYPES[item.type] || TYPES.hot_news;
    setText("[data-tip=type]", `${item.type_label || type.label} · ${item.theme_name || ""}`);
    setText("[data-tip=score]", String(item.score));
    setText("[data-tip=title]", item.title);
    setText("[data-tip=why]", item.explanation);
    setText("[data-tip=source]", `${item.publisher}${item.sources > 1 ? ` + ${item.sources - 1} source(s)` : ""}${item.event_date ? ` · le ${item.event_date}` : ""}`);
    setText("[data-tip=sensitive]", item.sensitive ? `⚠ Sensible : ${item.sensitive_reason || ""}` : "");
    tip.querySelector("[data-tip=score]").style.color = item.sensitive ? SENSITIVE : FAMILIES[type.family].color;
    tip.hidden = false;
    const rect = root.getBoundingClientRect();
    const x = Math.min(event.clientX - rect.left + 16, rect.width - tip.offsetWidth - 8);
    const y = Math.min(event.clientY - rect.top + 16, rect.height - tip.offsetHeight - 8);
    tip.style.transform = `translate(${Math.max(8, x)}px, ${Math.max(8, y)}px)`;
  });
  renderer.domElement.addEventListener("pointerleave", () => { tip.hidden = true; });
  renderer.domElement.addEventListener("click", (event) => {
    const holder = pick(event);
    const url = holder?.userData.item.url;
    if (url && /^https?:\/\//.test(url)) window.open(url, "_blank", "noopener,noreferrer");
  });

  // ─── Légende ───
  function shapeIcon(sides, color) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "-6 -6 12 12");
    svg.setAttribute("class", "h-3 w-3 shrink-0");
    const shape = document.createElementNS("http://www.w3.org/2000/svg", sides > 12 ? "circle" : "polygon");
    if (sides > 12) shape.setAttribute("r", "5");
    else shape.setAttribute("points", Array.from({ length: sides }, (_, k) => {
      const a = -Math.PI / 2 + (k * 2 * Math.PI) / sides + (sides === 4 ? Math.PI / 4 : 0);
      return `${(5 * Math.cos(a)).toFixed(2)},${(5 * Math.sin(a)).toFixed(2)}`;
    }).join(" "));
    shape.setAttribute("fill", color);
    svg.append(shape);
    return svg;
  }
  for (const [key, type] of Object.entries(TYPES)) {
    const li = document.createElement("li");
    li.className = "flex items-center gap-1.5";
    li.dataset.type = key;
    const label = document.createElement("span");
    label.textContent = `${FAMILIES[type.family].label} · ${type.label}`;
    li.append(shapeIcon(type.sides, FAMILIES[type.family].color), label);
    legend.append(li);
  }
  const sensitiveLi = document.createElement("li");
  sensitiveLi.className = "flex items-center gap-1.5";
  const sensitiveLabel = document.createElement("span");
  sensitiveLabel.textContent = "Sujet sensible (anneau)";
  sensitiveLi.append(shapeIcon(40, SENSITIVE), sensitiveLabel);
  legend.append(sensitiveLi);

  // ─── Données ───
  let lastSignature = "";
  let pending;
  async function load() {
    const params = new URLSearchParams(form ? new FormData(form) : undefined);
    let data;
    try { data = await (await fetch(`/api/field?${params}`)).json(); } catch { return; }
    let slug = data.surface;
    if (slug === "all") { // toutes disciplines : la surface du sport le plus représenté
      const counts = {};
      for (const item of data.items) if (item.theme) counts[item.theme] = (counts[item.theme] || 0) + 1;
      slug = Object.entries(counts).sort((p, q) => q[1] - p[1])[0]?.[0] || "football";
    }
    const surface = showSurface(slug);
    const signature = `${slug}|${data.items.map((i) => `${i.id}:${i.score}:${i.sensitive}`).join(",")}`;
    const picked = form?.querySelector("select[name=theme]");
    const name = data.items.find((i) => i.theme === slug)?.theme_name
      || (picked?.value === slug ? picked.selectedOptions[0]?.textContent : null) || slug;
    caption.textContent = `${surface.label} · ${name} · ${data.items.length} opportunité(s)`;
    if (signature === lastSignature) return;
    lastSignature = signature;
    build(data.items, surface);
  }
  const refresh = () => { clearTimeout(pending); pending = setTimeout(load, 250); };
  window.veilleurField = { refresh };
  form?.addEventListener("change", refresh);
  form?.querySelector("input[name=q]")?.addEventListener("input", refresh);

  // ─── Boucle de rendu (en pause hors écran ou onglet masqué) ───
  let visible = true;
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; }).observe(root);
  function resize() {
    const { width, height } = root.getBoundingClientRect();
    renderer.setSize(width, height, false);
    composer.setSize(width, height);
    bloom.resolution.set(width, height);
    camera.aspect = width / Math.max(height, 1);
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(resize).observe(root);
  resize();

  renderer.setAnimationLoop((now) => {
    if (!visible || document.hidden) return;
    for (let i = tweens.length - 1; i >= 0; i--) {
      const tw = tweens[i];
      const t = Math.min(1, Math.max(0, (now - tw.t0) / tw.ms));
      if (now < tw.t0) continue;
      tw.obj[tw.key] = tw.from + (tw.to - tw.from) * ease(t);
      if (t >= 1) tweens.splice(i, 1);
    }
    if (!reducedMotion) {
      const pulse = 0.55 + 0.45 * Math.sin(now / 320);
      for (const holder of columns.children) {
        for (const child of holder.children) if (child.userData.pulse) child.material.opacity = pulse;
      }
    }
    controls.update();
    composer.render();
  });

  load();
}
