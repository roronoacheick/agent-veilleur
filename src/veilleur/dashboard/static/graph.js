// Constellation des entités : clubs, joueurs, compétitions… en 3D. Un lien relie deux
// entités qui partagent une opportunité ; chaque entité est aussi accrochée à sa discipline.
//   taille = nombre d'opportunités · forme = type d'entité · lien épais = plusieurs partages
// Données : /api/graph (mêmes filtres que le flux). Simulation de forces maison sur le même
// Three.js que le terrain (pas de seconde copie). Texte du web inséré via textContent.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";

const root = document.getElementById("graph");
const form = document.getElementById("filters");
const tip = document.getElementById("graph-tip");
const caption = document.getElementById("graph-caption");
const legendEl = document.getElementById("graph-legend");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Forme = type d'entité (lisible sans la couleur) ; couleur = discipline.
const SHAPES = {
  theme: { label: "Discipline", glyph: "⬡", geo: () => new THREE.IcosahedronGeometry(1, 1) },
  club: { label: "Club", glyph: "●", geo: () => new THREE.SphereGeometry(1, 20, 14) },
  team: { label: "Équipe", glyph: "●", geo: () => new THREE.SphereGeometry(1, 20, 14) },
  player: { label: "Joueur·se", glyph: "◆", geo: () => new THREE.OctahedronGeometry(1) },
  competition: { label: "Compétition", glyph: "◯", geo: () => new THREE.TorusGeometry(0.8, 0.28, 10, 24) },
  event: { label: "Événement", glyph: "■", geo: () => new THREE.BoxGeometry(1.4, 1.4, 1.4) },
  other: { label: "Autre", glyph: "▲", geo: () => new THREE.TetrahedronGeometry(1.2) },
};
const THEME_COLORS = ["#3ef0a6", "#b48cff", "#f5c04a", "#1e9bd7", "#e45cff", "#14b27b"];
const themeColor = (() => {
  const seen = new Map();
  return (slug) => {
    if (!seen.has(slug)) seen.set(slug, THEME_COLORS[seen.size % THEME_COLORS.length]);
    return seen.get(slug);
  };
})();

if (root && window.WebGL2RenderingContext) init();
else if (root) caption.textContent = "La vue 3D demande WebGL 2.";

function init() {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.domElement.setAttribute("role", "img");
  renderer.domElement.setAttribute("aria-label", "Graphe 3D des entités reliées par leurs opportunités communes");
  root.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  scene.fog = new THREE.FogExp2(0x030a0b, 0.012);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 500);
  camera.position.set(0, 18, 62);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotate = !reducedMotion;
  controls.autoRotateSpeed = 0.5;
  controls.minDistance = 15;
  controls.maxDistance = 140;

  scene.add(new THREE.AmbientLight(0x88aaa6, 0.7));
  const key = new THREE.PointLight(0xb48cff, 900, 0, 1.6);
  key.position.set(20, 30, 20);
  scene.add(key);
  const fill = new THREE.PointLight(0x3ef0a6, 600, 0, 1.6);
  fill.position.set(-25, -10, -15);
  scene.add(fill);

  // Poussière d'étoiles
  const starGeo = new THREE.BufferGeometry();
  const pts = new Float32Array(900 * 3);
  for (let i = 0; i < pts.length; i++) pts[i] = (Math.random() - 0.5) * 300;
  starGeo.setAttribute("position", new THREE.BufferAttribute(pts, 3));
  scene.add(new THREE.Points(starGeo, new THREE.PointsMaterial({ color: 0x9fb8b3, size: 0.35, transparent: true, opacity: 0.5 })));

  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(1, 1), 0.75, 0.55, 0.62);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());

  const group = new THREE.Group();
  scene.add(group);
  let nodes = [], links = [], linkMesh = null, alpha = 1, hovered = null, visible = true;

  function resize() {
    const w = root.clientWidth, h = root.clientHeight;
    renderer.setSize(w, h);
    composer.setSize(w, h);
    bloom.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }

  // Étiquette en sprite (canvas), pour les nœuds principaux uniquement.
  function labelSprite(text, color) {
    const c = document.createElement("canvas"), g = c.getContext("2d");
    const font = "600 44px 'Barlow Condensed', sans-serif";
    g.font = font;
    c.width = Math.ceil(g.measureText(text).width) + 24; c.height = 60;
    g.font = font; g.fillStyle = color; g.textBaseline = "middle";
    g.shadowColor = "rgba(0,0,0,0.9)"; g.shadowBlur = 8;
    g.fillText(text, 12, 32);
    const tex = new THREE.CanvasTexture(c);
    tex.colorSpace = THREE.SRGBColorSpace;
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false }));
    sprite.scale.set(c.width / 30, c.height / 30, 1);
    return sprite;
  }

  function build(data) {
    for (const child of [...group.children]) {
      group.remove(child);
      child.traverse?.((o) => { o.geometry?.dispose(); o.material?.map?.dispose(); o.material?.dispose(); });
    }
    hovered = null; tip.hidden = true;
    const byId = new Map();
    const maxCount = Math.max(1, ...data.nodes.filter((n) => n.type !== "theme").map((n) => n.count));
    nodes = data.nodes.map((n, i) => {
      const isTheme = n.type === "theme";
      const shape = SHAPES[n.type] || SHAPES.other;
      const color = new THREE.Color(themeColor(n.theme || n.id));
      const radius = isTheme ? 2.6 : 1.1 + 1.9 * Math.sqrt(n.count / maxCount);
      const mesh = new THREE.Mesh(shape.geo(), new THREE.MeshStandardMaterial({
        color, emissive: color, emissiveIntensity: isTheme ? 0.9 : 0.45, roughness: 0.35, metalness: 0.2,
        wireframe: isTheme,
      }));
      mesh.scale.setScalar(radius);
      // Position de départ : sur une sphère, discipline au centre de sa grappe
      const phi = Math.acos(1 - (2 * (i + 0.5)) / data.nodes.length), theta = Math.PI * (1 + Math.sqrt(5)) * i;
      const r = isTheme ? 3 : 12;
      const node = {
        ...n, mesh, radius, isTheme,
        pos: new THREE.Vector3(r * Math.sin(phi) * Math.cos(theta), r * Math.cos(phi), r * Math.sin(phi) * Math.sin(theta)),
        vel: new THREE.Vector3(),
      };
      mesh.userData.node = node;
      group.add(mesh);
      if (isTheme || data.nodes.length <= 30 || n.count >= Math.max(2, maxCount * 0.5)) {
        node.label = labelSprite(n.name, isTheme ? "#e8fff6" : "#a9c4bf");
        group.add(node.label);
      }
      byId.set(n.id, node);
      return node;
    });
    links = data.links
      .map((l) => ({ ...l, a: byId.get(l.source), b: byId.get(l.target) }))
      .filter((l) => l.a && l.b);
    // Lignes : liens « partagés » lumineux, liens de rattachement discrets
    const positions = new Float32Array(links.length * 6), colors = new Float32Array(links.length * 6);
    const shared = new THREE.Color("#b48cff"), anchor = new THREE.Color("#2f7a70");
    links.forEach((l, i) => {
      const c = l.kind === "shared" ? shared.clone().multiplyScalar(Math.min(1.6, 0.7 + 0.3 * l.weight)) : anchor;
      colors.set([c.r, c.g, c.b, c.r, c.g, c.b], i * 6);
    });
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geo.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    linkMesh = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.85 }));
    group.add(linkMesh);
    // La simulation se pose avant l'affichage, puis la caméra cadre l'ensemble.
    alpha = 1;
    for (let i = 0; i < (reducedMotion ? 400 : 220); i++) tick();
    place();
    frame();

    const entities = data.nodes.filter((n) => n.type !== "theme").length;
    const sharedCount = links.filter((l) => l.kind === "shared").length;
    caption.textContent = entities
      ? `${entities} entité(s) · ${sharedCount} lien(s) partagés · ${data.opportunities} opportunité(s)`
      : "Aucune entité citée par les opportunités filtrées";
    renderLegend(data);
  }

  // Simulation de forces : répulsion entre nœuds, ressorts sur les liens, gravité douce.
  function tick() {
    if (alpha < 0.002) return;
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        const d = a.pos.clone().sub(b.pos);
        const dist2 = Math.max(d.lengthSq(), 0.5);
        const f = d.multiplyScalar((2.5 * alpha) / dist2);
        a.vel.add(f); b.vel.sub(f);
      }
      a.vel.addScaledVector(a.pos, -0.03 * alpha);
    }
    for (const l of links) {
      const rest = l.kind === "shared" ? 7 : 11, k = l.kind === "shared" ? 0.06 : 0.03;
      const d = l.b.pos.clone().sub(l.a.pos), len = Math.max(d.length(), 0.01);
      const f = d.multiplyScalar(((len - rest) / len) * k * alpha);
      l.a.vel.add(f); l.b.vel.sub(f);
    }
    for (const n of nodes) { n.vel.multiplyScalar(0.6); n.pos.add(n.vel); }
    alpha *= 0.985;
  }

  function place() {
    for (const n of nodes) {
      n.mesh.position.copy(n.pos);
      n.label?.position.copy(n.pos).add(new THREE.Vector3(0, n.radius + 1.4, 0));
    }
    if (!linkMesh) return;
    const arr = linkMesh.geometry.attributes.position.array;
    links.forEach((l, i) => arr.set([l.a.pos.x, l.a.pos.y, l.a.pos.z, l.b.pos.x, l.b.pos.y, l.b.pos.z], i * 6));
    linkMesh.geometry.attributes.position.needsUpdate = true;
    linkMesh.geometry.computeBoundingSphere();
  }

  function frame() {
    const extent = Math.max(8, ...nodes.map((n) => n.pos.length() + n.radius));
    const dist = extent / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * 1.15;
    camera.position.copy(camera.position.clone().normalize().multiplyScalar(dist));
    controls.target.set(0, 0, 0);
    controls.maxDistance = dist * 2.5;
  }

  function renderLegend(data) {
    legendEl.replaceChildren();
    const types = [...new Set(data.nodes.map((n) => (SHAPES[n.type] ? n.type : "other")))];
    for (const t of types) {
      const li = document.createElement("li");
      li.textContent = `${SHAPES[t].glyph} ${SHAPES[t].label}`;
      legendEl.append(li);
    }
    const themes = data.nodes.filter((n) => n.type === "theme");
    for (const t of themes) {
      const li = document.createElement("li"); li.className = "flex items-center gap-1.5";
      const dot = document.createElement("span"); dot.className = "h-2 w-2 rounded-full"; dot.style.background = themeColor(t.theme || t.id);
      const txt = document.createElement("span"); txt.textContent = t.name;
      li.append(dot, txt); legendEl.append(li);
    }
  }

  // Survol : fiche de l'entité ; clic : filtre le flux sur son nom.
  const ray = new THREE.Raycaster(), mouse = new THREE.Vector2();
  function pick(e) {
    const rect = renderer.domElement.getBoundingClientRect();
    mouse.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(mouse, camera);
    const hit = ray.intersectObjects(nodes.map((n) => n.mesh))[0];
    return hit ? hit.object.userData.node : null;
  }
  renderer.domElement.addEventListener("pointermove", (e) => {
    const node = pick(e);
    if (node !== hovered) {
      if (hovered) hovered.mesh.material.emissiveIntensity = hovered.isTheme ? 0.9 : 0.45;
      hovered = node;
      if (node) node.mesh.material.emissiveIntensity = 1.6;
      controls.autoRotate = !node && !reducedMotion;
      renderer.domElement.style.cursor = node && !node.isTheme ? "pointer" : "grab";
    }
    if (!node) { tip.hidden = true; return; }
    const set = (k, v) => { tip.querySelector(`[data-tip=${k}]`).textContent = v; };
    const neighbours = links.filter((l) => l.kind === "shared" && (l.a === node || l.b === node))
      .map((l) => (l.a === node ? l.b : l.a).name);
    set("kind", (SHAPES[node.type] || SHAPES.other).label);
    set("name", node.name);
    set("count", node.isTheme ? `${node.count} mention(s) dans la discipline` : `${node.count} opportunité(s) · meilleur score ${node.best_score}`);
    set("headline", node.headline || "");
    set("links", neighbours.length ? `Liée à : ${neighbours.slice(0, 5).join(", ")}${neighbours.length > 5 ? "…" : ""}` : "");
    tip.hidden = false;
    const rect = root.getBoundingClientRect();
    const x = Math.min(e.clientX - rect.left + 14, rect.width - tip.offsetWidth - 8);
    const y = Math.min(e.clientY - rect.top + 14, rect.height - tip.offsetHeight - 8);
    tip.style.transform = `translate(${Math.max(8, x)}px, ${Math.max(8, y)}px)`;
  });
  renderer.domElement.addEventListener("pointerleave", () => { tip.hidden = true; });
  renderer.domElement.addEventListener("click", (e) => {
    const node = pick(e);
    if (!node || node.isTheme || !form) return;
    const q = form.querySelector("input[name=q]");
    q.value = node.name;
    htmx.trigger(form, "change");
    document.getElementById("feed-title")?.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "start" });
  });

  async function refresh() {
    const params = new URLSearchParams(form ? new FormData(form) : undefined);
    params.delete("q");
    try {
      const res = await fetch(`/api/graph?${params}`);
      if (res.ok) build(await res.json());
    } catch { /* hors ligne : on garde la vue actuelle */ }
  }

  function loop() {
    requestAnimationFrame(loop);
    if (!visible || document.hidden) return;
    if (!reducedMotion) { tick(); place(); }
    for (const n of nodes) if (n.isTheme && !reducedMotion) n.mesh.rotation.y += 0.004;
    controls.update();
    composer.render();
  }

  new ResizeObserver(resize).observe(root);
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(root);
  form?.addEventListener("change", (e) => { if (e.target.name !== "q") refresh(); });
  window.veilleurGraph = { refresh };
  resize();
  refresh();
  loop();
}
