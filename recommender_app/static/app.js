// NC Housing Recommender front end. All recommending happens in Python
// (recommender.py); this file only collects the profile and draws results.

const $ = (s) => document.querySelector(s);
const money = (v) => (v == null ? "n/a" : "$" + Math.round(v).toLocaleString());
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

let META = null;
let lastResult = null;
let timer = null;
let requestId = 0;

// ---------- map projection (lon/lat -> SVG) ----------
const BOUNDS = { minLon: -84.4, maxLon: -75.35, minLat: 33.8, maxLat: 36.65 };
const W = 800, H = 330, PAD = 8;
const KX = Math.cos((35.3 * Math.PI) / 180);
const scale = Math.min(
  (W - 2 * PAD) / ((BOUNDS.maxLon - BOUNDS.minLon) * KX),
  (H - 2 * PAD) / (BOUNDS.maxLat - BOUNDS.minLat)
);
const offX = (W - (BOUNDS.maxLon - BOUNDS.minLon) * KX * scale) / 2;
const offY = (H - (BOUNDS.maxLat - BOUNDS.minLat) * scale) / 2;
const px = (lon) => offX + (lon - BOUNDS.minLon) * KX * scale;
const py = (lat) => offY + (BOUNDS.maxLat - lat) * scale;
const KM_PER_DEG_LAT = 111.0;

function scoreColor(s) {
  // light teal -> deep blue as the score rises
  const t = Math.max(0, Math.min(1, ((s ?? 0) - 40) / 60));
  const a = [158, 219, 207], b = [20, 72, 140];
  const c = a.map((v, i) => Math.round(v + (b[i] - v) * t));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

// ---------- setup ----------
async function init() {
  META = await (await fetch("/api/meta")).json();
  $("#about-n").textContent = `${META.summary.tracts.toLocaleString()} census tracts (${META.summary.zones.toLocaleString()} tract/ZIP areas)`;

  // personas
  const pBox = $("#personas");
  Object.keys(META.personas).forEach((name) => {
    const b = document.createElement("button");
    b.className = "chip";
    b.textContent = name;
    b.onclick = () => { applyPersona(name); document.querySelectorAll(".chip").forEach((c) => c.classList.toggle("on", c === b)); };
    pBox.appendChild(b);
  });

  META.cities.forEach((c) => $("#city").add(new Option(c.name, c.key)));
  META.grades.filter((g) => g !== "F").forEach((g) => $("#min_school_grade").add(new Option(g + " or better", g)));
  META.types.forEach((t) => $("#neighborhood_type").add(new Option(cap(t), t)));
  META.settings.forEach((s) => {
    const l = document.createElement("label");
    l.innerHTML = `<input type="checkbox" value="${esc(s)}" checked><span>${esc(cap(s))}</span>`;
    $("#settings").appendChild(l);
  });
  const dl = $("#zip-list");
  META.zips.forEach((z) => dl.appendChild(new Option(z)));

  // weight sliders, grouped
  const wBox = $("#weights");
  META.groups.forEach(([group, dims]) => {
    const g = document.createElement("div");
    g.className = "wgroup";
    g.innerHTML = `<div class="wgroup-h">${esc(group)}</div>`;
    dims.forEach((d) => {
      const row = document.createElement("div");
      row.className = "weight";
      row.innerHTML = `<span title="${esc(d)}">${esc(META.dimensions[d])}</span>
        <input type="range" min="0" max="5" step="1" value="0" data-dim="${d}" aria-label="${esc(META.dimensions[d])}">
        <output>0</output>`;
      g.appendChild(row);
    });
    wBox.appendChild(g);
  });

  drawBaseMap();
  document.querySelectorAll("#controls input, #controls select").forEach((el) =>
    el.addEventListener("input", () => { syncOutputs(); clearPersonaChip(el); schedule(); }));
  $("#clear-weights").onclick = () => {
    document.querySelectorAll("[data-dim]").forEach((r) => (r.value = 0));
    syncOutputs(); schedule();
  };
  document.querySelectorAll(".tab").forEach((t) => (t.onclick = () => showTab(t.dataset.tab)));
  $("#sim-budget").addEventListener("input", syncOutputs);
  $("#sim-go").onclick = runSimilar;
  $("#map-zoom").onclick = () => { zoomed = !zoomed; drawResults(lastResult); };
  $("#open-filters").onclick = () => setDrawer(true);
  $("#close-filters").onclick = () => setDrawer(false);
  $("#close-filters-x").onclick = () => setDrawer(false);
  $("#controls").addEventListener("keydown", (e) => { if (e.key === "Escape") setDrawer(false); });
  $("#sim-zip").addEventListener("keydown", (e) => e.key === "Enter" && runSimilar());

  applyPersona(Object.keys(META.personas)[0]);
  pBox.firstChild.classList.add("on");
}

function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

// ---------- phone layout: search settings open full screen ----------
const isPhone = () => window.matchMedia("(max-width: 900px)").matches;

function setDrawer(open) {
  document.body.classList.toggle("drawer-open", open);
  $("#open-filters").setAttribute("aria-expanded", String(open));
  if (open) {
    $("#controls").scrollTop = 0;
    $("#close-filters-x").focus();
  } else {
    $("#open-filters").focus({ preventScroll: true });
    if (isPhone()) $("#status").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function updateSummary(d) {
  const p = profile();
  const city = META.cities.find((c) => c.key === p.city)?.name || "";
  const chip = document.querySelector(".chip.on");
  const lead = chip ? `<b>${esc(chip.textContent)}</b> · ` : "";
  $("#mobile-summary").innerHTML = `${lead}${money(p.budget)}/mo · within ${p.max_distance_km} km of ${esc(city)}` +
    (p.safe_mode ? " · safe mode" : "");
  const n = d && d.picks ? d.picks.length : 0;
  $("#close-filters").textContent = n ? `Show ${n} result${n === 1 ? "" : "s"}` : "Show results";
}

function clearPersonaChip(el) {
  if (el.closest("#controls")) document.querySelectorAll(".chip").forEach((c) => c.classList.remove("on"));
}

function showTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  ["find", "similar", "about"].forEach((n) => ($("#tab-" + n).hidden = n !== name));
}

function applyPersona(name) {
  const p = META.personas[name];
  $("#budget").value = p.budget;
  $("#city").value = p.city;
  $("#max_distance_km").value = p.max_distance_km;
  document.querySelectorAll("#settings input").forEach((c) => (c.checked = p.settings.includes(c.value)));
  $("#min_school_grade").value = p.min_school_grade || "";
  $("#max_beach_km").value = p.max_beach_km ? String(p.max_beach_km) : "";
  $("#neighborhood_type").value = "";
  document.querySelectorAll("[data-dim]").forEach((r) => (r.value = p.weights[r.dataset.dim] || 0));
  $("#budget_weight").value = p.budget_weight ?? 3;
  $("#safe_mode").checked = false;
  syncOutputs();
  run();
}

function syncOutputs() {
  $("#budget-out").textContent = money(+$("#budget").value) + "/mo";
  $("#dist-out").textContent = $("#max_distance_km").value + " km";
  $("#bw-out").textContent = $("#budget_weight").value;
  $("#sim-budget-out").textContent = money(+$("#sim-budget").value) + "/mo";
  document.querySelectorAll(".weight").forEach((row) => {
    const r = row.querySelector("input"), o = row.querySelector("output");
    if (r && o) { o.textContent = r.value; row.classList.toggle("active", +r.value > 0); }
  });
}

function profile() {
  const weights = {};
  document.querySelectorAll("[data-dim]").forEach((r) => { if (+r.value > 0) weights[r.dataset.dim] = +r.value; });
  return {
    budget: +$("#budget").value,
    safe_mode: $("#safe_mode").checked,
    city: $("#city").value,
    max_distance_km: +$("#max_distance_km").value,
    settings: [...document.querySelectorAll("#settings input:checked")].map((c) => c.value),
    min_school_grade: $("#min_school_grade").value || null,
    max_beach_km: $("#max_beach_km").value || null,
    neighborhood_type: $("#neighborhood_type").value || null,
    weights,
    budget_weight: +$("#budget_weight").value,
    top_n: 10,
  };
}

function schedule() { clearTimeout(timer); timer = setTimeout(run, 250); }

async function run() {
  const id = ++requestId;
  $("#status").className = "status loading";
  $("#status").textContent = "Ranking places…";
  const res = await fetch("/api/recommend", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(profile()),
  });
  const data = await res.json();
  if (id !== requestId) return; // a newer request is on its way
  if (data.error) {
    $("#status").className = "status warn";
    $("#status").textContent = data.error;
    $("#picks").innerHTML = "";
    lastResult = null;
    updateSummary(null);
    drawResults(null);
    return;
  }
  lastResult = data;
  updateSummary(data);
  renderStatus(data);
  renderFunnel(data.funnel);
  renderPicks(data);
  drawResults(data);
}

function renderStatus(d) {
  const s = $("#status");
  if (!d.picks.length) {
    // name the filter that removed the most
    const worst = d.funnel.slice(1).reduce((a, b) => (b.dropped > a.dropped ? b : a), d.funnel[1]);
    s.className = "status warn";
    s.innerHTML = `<b>No place meets every must-have.</b> The biggest cut was <i>${esc(worst.filter)}</i>. Try raising the budget or widening the distance.`;
    return;
  }
  s.className = "status";
  const many = d.pool_tracts === 1 ? "neighborhood meets" : "neighborhoods meet";
  const top = d.picks.length === 1 ? "Here it is" : `Here are the top ${d.picks.length}`;
  s.innerHTML = `<b>${d.pool_tracts.toLocaleString()}</b> ${many} your must-haves. ${top}` +
    (d.profile.safe_mode ? ` <span class="badge">safe mode</span>` : "") + ".";
}

function renderFunnel(steps) {
  $("#funnel").innerHTML = "<tr><th>Step</th><th>Places left</th><th>Removed</th></tr>" +
    steps.map((s) => `<tr><td>${esc(s.filter)}</td><td>${s.kept.toLocaleString()}</td><td>${s.dropped ? "−" + s.dropped.toLocaleString() : ""}</td></tr>`).join("");
}

function placeName(p) {
  // "Census Tract 509, Wake County (Raleigh 27601)" -> headline + subline
  const m = p.label.match(/\(([^)]+)\)\s*$/);
  const town = m ? m[1] : p.county;
  const tract = p.label.replace(/\s*\([^)]+\)\s*$/, "");
  return { town, tract };
}

function renderPicks(d) {
  const city = d.city_name;
  const safe = d.profile.safe_mode;
  $("#picks").innerHTML = d.picks.map((p, i) => {
    const n = placeName(p);
    const used = safe ? p.high : p.cost;
    const pct = Math.max(0, Math.min(100, (used / d.profile.budget) * 100));
    return `<li class="pick" data-i="${i}">
      <div class="rank" style="background:${scoreColor(p.score)}">${i + 1}</div>
      <div class="body">
        <div class="pick-h">
          <div><div class="town">${esc(n.town)}</div><div class="tract">${esc(n.tract)}</div></div>
          <div class="score"><b>${p.score.toFixed(0)}</b><span>/100 match</span></div>
        </div>
        <div class="cost">
          <div><b>${money(p.cost)}</b>/mo estimated <span class="muted">(likely ${money(p.low)}–${money(p.high)})</span></div>
          <div class="bar"><i style="width:${pct}%"></i></div>
          <div class="muted small">${money(p.left_over)} left from your ${money(d.profile.budget)} budget${safe ? " even at the high end" : ""}</div>
        </div>
        <div class="tags">
          <span>${esc(cap(p.setting))}</span><span>${esc(cap(p.type))}</span><span>${p.city_km} km from ${esc(city)}</span>
        </div>
        ${p.reasons.length ? `<ul class="reasons">${p.reasons.map((r) =>
          `<li><span>${esc(r.label)}</span><span class="pbar"><i style="width:${r.percentile}%"></i></span><b>better than ${r.percentile}% of NC</b></li>`).join("")}</ul>` : ""}
        <details class="facts"><summary>More about this place</summary>
          <dl>${Object.entries(p.facts).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}
          <dt>Actual median cost (ACS)</dt><dd>${money(p.acs_cost)}</dd></dl>
          ${p.zip ? `<button class="link" data-similar="${esc(p.zip)}">Find places like ${esc(p.zip)} →</button>` : ""}
        </details>
      </div>
    </li>`;
  }).join("");

  document.querySelectorAll(".pick").forEach((li) => {
    li.onmouseenter = () => highlight(+li.dataset.i);
    li.onmouseleave = () => highlight(null);
  });
  document.querySelectorAll("[data-similar]").forEach((b) => (b.onclick = () => {
    $("#sim-zip").value = b.dataset.similar;
    $("#sim-budget").value = $("#budget").value;
    $("#sim-safe").checked = $("#safe_mode").checked;
    syncOutputs(); showTab("similar"); runSimilar();
  }));
}

// ---------- map ----------
function svg(tag, attrs, parent) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  if (parent) parent.appendChild(el);
  return el;
}

function drawBaseMap() {
  const map = $("#map");
  const base = svg("g", { class: "base" }, map);
  META.counties.forEach((c) => {
    const d = c.rings.map((ring) => "M" + ring.map(([x, y]) => px(x).toFixed(1) + "," + py(y).toFixed(1)).join("L") + "Z").join("");
    const p = svg("path", { d, class: "county" }, base);
    const t = svg("title", {}, p); t.textContent = c.name + " County";
  });
  svg("g", { id: "layer-radius" }, map);
  svg("g", { id: "layer-pool" }, map);
  svg("g", { id: "layer-picks" }, map);
  svg("g", { id: "layer-city" }, map);
}

let zoomed = true;

function viewFor(d) {
  // Zoom to the search circle plus every pick, clipped to the state, same aspect as the SVG.
  if (!zoomed || !d) return [0, 0, W, H];
  const city = META.cities.find((c) => c.key === d.profile.city);
  const r = (d.profile.max_distance_km / KM_PER_DEG_LAT) * scale;
  let x0 = px(city.lon) - r, x1 = px(city.lon) + r, y0 = py(city.lat) - r, y1 = py(city.lat) + r;
  d.picks.forEach((p) => {
    x0 = Math.min(x0, px(p.lon)); x1 = Math.max(x1, px(p.lon));
    y0 = Math.min(y0, py(p.lat)); y1 = Math.max(y1, py(p.lat));
  });
  x0 = Math.max(0, x0); y0 = Math.max(0, y0); x1 = Math.min(W, x1); y1 = Math.min(H, y1);
  let w = (x1 - x0) * 1.15 + 30, h = (y1 - y0) * 1.15 + 30;
  if (w / h < W / H) w = h * (W / H); else h = w / (W / H);
  if (w > W) { w = W; h = H; }
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  const vx = Math.max(0, Math.min(W - w, cx - w / 2)), vy = Math.max(0, Math.min(H - h, cy - h / 2));
  return [vx, vy, w, h];
}

function drawResults(d) {
  ["#layer-radius", "#layer-pool", "#layer-picks", "#layer-city"].forEach((s) => ($(s).innerHTML = ""));
  const vb = viewFor(d);
  $("#map").setAttribute("viewBox", vb.join(" "));
  $("#map-zoom").textContent = zoomed ? "Show all of NC" : "Zoom to my search";
  if (!d) return;
  const k = vb[2] / W; // keep marks the same on-screen size at any zoom
  const city = META.cities.find((c) => c.key === d.profile.city);
  // search radius (x is already scaled by cos(lat), so the circle stays round)
  const rKm = d.profile.max_distance_km;
  svg("circle", { cx: px(city.lon), cy: py(city.lat), class: "radius", r: (rKm / KM_PER_DEG_LAT) * scale }, $("#layer-radius"));
  (d.pool || []).forEach((p) => {
    if (p.lat == null) return;
    svg("circle", { cx: px(p.lon), cy: py(p.lat), r: 2.2 * k, class: "pool" }, $("#layer-pool"));
  });
  d.picks.slice().reverse().forEach((p) => {
    const i = d.picks.indexOf(p);
    const g = svg("g", { class: "pin", "data-i": i, transform: `translate(${px(p.lon)},${py(p.lat)}) scale(${k})` }, $("#layer-picks"));
    svg("circle", { r: 8, fill: scoreColor(p.score) }, g);
    const t = svg("text", { "text-anchor": "middle", dy: "3.5" }, g); t.textContent = i + 1;
    g.onmouseenter = (e) => { highlight(i); showTip(e, p); };
    g.onmouseleave = () => { highlight(null); $("#tip").hidden = true; };
    g.onclick = () => document.querySelector(`.pick[data-i="${i}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
  const c = svg("g", { transform: `translate(${px(city.lon)},${py(city.lat)}) scale(${k})` }, $("#layer-city"));
  svg("rect", { x: -4.5, y: -4.5, width: 9, height: 9, class: "citymark" }, c);
  const lbl = svg("text", { x: 8, y: -7, class: "citylabel" }, c); lbl.textContent = d.city_name;
}

function highlight(i) {
  document.querySelectorAll(".pin").forEach((g) => g.classList.toggle("hl", +g.dataset.i === i));
  document.querySelectorAll(".pick").forEach((li) => li.classList.toggle("hl", +li.dataset.i === i));
}

function showTip(e, p) {
  const tip = $("#tip");
  const n = placeName(p);
  tip.innerHTML = `<b>${esc(n.town)}</b><br>${esc(n.tract)}<br>${money(p.cost)}/mo · score ${p.score.toFixed(0)}`;
  const box = $("#map").getBoundingClientRect();
  const card = $(".map-card").getBoundingClientRect();
  const [vx, vy, vw, vh] = $("#map").getAttribute("viewBox").split(" ").map(Number);
  const x = box.left - card.left + ((px(p.lon) - vx) / vw) * box.width;
  const y = box.top - card.top + ((py(p.lat) - vy) / vh) * box.height;
  tip.style.left = x + 12 + "px";
  tip.style.top = y - 10 + "px";
  tip.hidden = false;
}

// ---------- more like this ----------
async function runSimilar() {
  const out = $("#sim-out");
  out.innerHTML = `<div class="status loading">Searching…</div>`;
  const res = await fetch("/api/similar", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ zip: $("#sim-zip").value, budget: +$("#sim-budget").value, safe_mode: $("#sim-safe").checked, n: 8 }),
  });
  const d = await res.json();
  if (d.error) { out.innerHTML = `<div class="status warn">${esc(d.error)}</div>`; return; }
  if (!d.matches.length) { out.innerHTML = `<div class="status warn">Nothing similar fits that budget. Try raising it.</div>`; return; }
  const dims = Object.keys(d.seed.compare);
  const label = (k) => cap(k);
  out.innerHTML = `
    <div class="status">You picked <b>${esc(d.seed.city || "ZIP")} ${esc(d.seed.zip)}</b> (typical cost ${money(d.seed.cost)}/mo).
      These are the most similar places under ${money(+$("#sim-budget").value)}/mo.</div>
    <p class="hint swipe-hint">Swipe the table sideways to compare every feature.</p>
    <div class="table-wrap"><table class="sim">
      <thead><tr><th>Place</th><th>Similarity</th><th>Est. cost</th>${dims.map((k) => `<th>${label(k)}</th>`).join("")}</tr></thead>
      <tbody>
        <tr class="seed"><td><b>Your ZIP ${esc(d.seed.zip)}</b></td><td>—</td><td>${money(d.seed.cost)}</td>${dims.map((k) => cell(d.seed.compare[k])).join("")}</tr>
        ${d.matches.map((m) => {
          const n = placeName(m);
          return `<tr><td><b>${esc(n.town)}</b><div class="muted small">${esc(n.tract)} · ${esc(cap(m.setting))}</div></td>
            <td>${(m.similarity * 100).toFixed(1)}%</td><td>${money(m.cost)}<div class="muted small">${money(m.left_over)} left</div></td>
            ${dims.map((k) => cell(m.compare[k])).join("")}</tr>`;
        }).join("")}
      </tbody></table></div>
    <p class="hint">Cells show the NC percentile (0–100). Darker means a higher percentile.</p>`;
}

function cell(v) {
  return `<td class="pc" style="background:${scoreColor(40 + v * 0.6)};color:${v > 55 ? "#fff" : "#123"}">${v}</td>`;
}

init();
