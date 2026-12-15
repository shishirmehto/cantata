// Cantata brand kit: every marketing image is a page of kit.html, picked
// with ?p=NAME (and ?t=0..1 for animation frames). brand/render.sh renders
// them with headless Chrome. Fonts: Inter and Fraunces (both SIL OFL).

const CUE = "M3 3 L13 6.5 H18.5 A7 7 0 0 1 25.5 13.5 V18.5 A7 7 0 0 1 18.5 25.5 H13.5 A7 7 0 0 1 6.5 18.5 V13 Z";
const C = {
  hi: "#9A86FF", violet: "#6A4CF5", deep: "#4F33D6", night: "#140F2B", night2: "#0B0918",
  ink: "#16141D", ink2: "#5B5866", ink3: "#8E8A99", paper: "#F6F4F9", rose: "#EDBFD8",
  hold: "#F2A600", holdDeep: "#D48A00", cut: "#E3365A", ok: "#1FA971",
};
let uid = 0;
const P = new URLSearchParams(location.search);
const T = parseFloat(P.get("t") || "0");

function grad(stops, id) {
  return `<linearGradient id="${id}" x1="0" y1="0" x2="1" y2="1">${stops.map((c, i) => `<stop offset="${i / (stops.length - 1)}" stop-color="${c}"/>`).join("")}</linearGradient>`;
}
function bars(fill, op = 0.92) {
  return `<g fill="${fill}" fill-opacity="${op}"><rect x="11.4" y="13.2" width="2.2" height="6" rx="1.1"/><rect x="14.9" y="10.6" width="2.2" height="11.2" rx="1.1"/><rect x="18.4" y="12.4" width="2.2" height="7.6" rx="1.1"/></g>`;
}
const STATE = {
  idle: [C.hi, C.violet, C.deep], hold: ["#F5BD3D", C.hold, C.holdDeep], error: ["#EA6684", C.cut, C.cut],
};
// The mark. size in px; opts: {bars, stroke, state, glyph, glow}
function cue(size, o = {}) {
  const id = "g" + uid++;
  const st = STATE[o.state || "idle"];
  const glyph = o.glyph === "pause" ? `<g fill="#fff"><rect x="13.3" y="12.5" width="2.2" height="7" rx=".8"/><rect x="16.5" y="12.5" width="2.2" height="7" rx=".8"/></g>`
    : o.glyph === "bang" ? `<text x="16" y="19.6" font-family="Inter" font-weight="900" font-size="10" fill="#fff" text-anchor="middle">!</text>`
    : o.glyph === "check" ? `<path d="M12.6 16.2l2.3 2.3 4.6-4.8" fill="none" stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>`
    : (o.bars !== false ? bars("#fff") : "");
  const glow = o.glow ? `filter:drop-shadow(0 ${size * 0.08}px ${size * 0.16}px ${o.glowColor || "rgba(106,76,245,.5)"})` : "";
  return `<svg width="${size}" height="${size}" viewBox="0 0 28 28" style="overflow:visible;${glow}"><defs>${grad(st, id)}</defs><path d="${CUE}" fill="url(#${id})"/>${o.stroke ? `<path d="${CUE}" fill="none" stroke="#fff" stroke-opacity=".95" stroke-width="1.4" stroke-linejoin="round"/>` : ""}${glyph}</svg>`;
}
function wordmark(px, color) {
  return `<span style="font:600 ${px}px/1 Fraunces,serif;letter-spacing:-.01em;color:${color};font-variation-settings:'opsz' 144">Cantata</span>`;
}
function lockup(px, color) {
  return `<div style="display:flex;align-items:center;gap:${px * 0.28}px">${cue(px * 1.08)}${wordmark(px, color)}</div>`;
}

// ---------- a Directory app window, the demo target in every scene ----------
const PEOPLE = [["Amara Okafor", "Head of Partnerships", "Lumen", "#E07A5F"], ["Ben Haddad", "Engineer", "Kitehouse", "#5B7FD6"], ["Chloe Martin", "Designer", "Northwind", "#9B6DD6"], ["Daniel Ruiz", "Sales", "Fieldline", "#3E9E7A"], ["Jev Lindqvist", "Research lead", "Kitehouse", "#D9853B"], ["Mira Sato", "Product", "Lumen", "#C9A227"], ["Noah Becker", "Finance", "Fieldline", "#7A8494"], ["Priya Shah", "Operations", "Northwind", "#C95C8A"]];
function directory(o = {}) {
  const d = o.dark;
  const bg = d ? "#1E1C24" : "#fff", side = d ? "#191720" : "#F5F4F7", line = d ? "rgba(255,255,255,.07)" : "rgba(0,0,0,.07)";
  const tx = d ? "#EDEBF2" : "#1B1A20", t2 = d ? "#9894A3" : "#77737F", field = d ? "#2A2731" : "#F1F0F4";
  const rows = PEOPLE.map((p, i) => `<div style="display:grid;grid-template-columns:1.25fr 1fr .8fr;align-items:center;height:39px;padding:0 16px;border-radius:7px;${i % 2 ? `background:${d ? "rgba(255,255,255,.025)" : "rgba(0,0,0,.018)"}` : ""}"><div style="display:flex;align-items:center;gap:10px;font-weight:600;color:${tx}"><span style="width:22px;height:22px;border-radius:50%;background:${p[3]};color:#fff;font-size:9px;font-weight:700;display:grid;place-items:center">${p[0].split(" ").map(w => w[0]).join("")}</span>${p[0]}</div><div style="color:${t2}">${p[1]}</div><div style="color:${t2}">${p[2]}</div></div>`).join("");
  const groups = [["All People", 248, 1], ["Favorites", 12], ["Recently Added", 9]].map(g => `<div style="display:flex;align-items:center;gap:9px;padding:6px 9px;border-radius:7px;${g[2] ? `background:${d ? "rgba(255,255,255,.06)" : "rgba(0,0,0,.05)"};font-weight:600` : ""}"><span style="width:13px;height:13px;border-radius:4px;background:${g[2] ? C.violet : (d ? "#3A3742" : "#D9D7DE")}"></span><span style="flex:1;color:${tx}">${g[0]}</span><span style="color:${t2};font-size:11px">${g[1]}</span></div>`).join("");
  const teams = [["Team", 31], ["Clients", 86], ["Partners", 40], ["Press", 17]].map(g => `<div style="display:flex;align-items:center;gap:9px;padding:5px 9px"><span style="width:13px;height:13px;border-radius:4px;background:${d ? "#3A3742" : "#D9D7DE"}"></span><span style="flex:1;color:${tx}">${g[0]}</span><span style="color:${t2};font-size:11px">${g[1]}</span></div>`).join("");
  return `<div style="position:absolute;left:${o.x}px;top:${o.y}px;width:${o.w || 790}px;height:${o.h || 520}px;background:${bg};border-radius:14px;box-shadow:0 30px 80px rgba(10,6,30,${d ? .6 : .22}),0 0 0 1px ${line};display:flex;overflow:hidden;font:500 13px Inter;transform-origin:0 0;transform:scale(${o.s || 1})">
    <div style="width:180px;background:${side};border-right:1px solid ${line};padding:18px 10px">
      <div style="display:flex;gap:8px;margin:0 0 22px 6px">${["#FF5F57", "#FEBC2E", "#28C840"].map(c => `<span style="width:12px;height:12px;border-radius:50%;background:${c}"></span>`).join("")}</div>
      ${groups}<div style="color:${t2};font-size:11px;font-weight:600;margin:16px 9px 6px">Groups</div>${teams}
    </div>
    <div style="flex:1;display:flex;flex-direction:column">
      <div style="padding:20px 18px 14px;border-bottom:1px solid ${line};font-weight:700;color:${tx}">Directory <span style="color:${t2};font-weight:500;font-size:12px;margin-left:6px">248 people</span></div>
      <div style="margin:14px 14px 10px;height:36px;border-radius:9px;background:${field};display:flex;align-items:center;gap:8px;padding:0 13px;color:${o.query ? tx : t2};${o.focus ? `box-shadow:0 0 0 2px ${C.violet}` : ""}"><svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="7" cy="7" r="5"/><path d="M11 11l3.5 3.5"/></svg>${o.query || "Search people"}${o.caret ? `<span style="width:1.5px;height:16px;background:${C.violet};margin-left:-6px"></span>` : ""}</div>
      <div style="display:grid;grid-template-columns:1.25fr 1fr .8fr;padding:4px 30px 8px;color:${t2};font-size:11.5px;font-weight:600;border-bottom:1px solid ${line}"><span>Name</span><span>Role</span><span>Company</span></div>
      <div style="padding:6px 14px">${rows}</div>
    </div></div>`;
}
function voicePill(text, o = {}) {
  const d = o.dark !== false;
  const b = [8, 14, 20, 12, 18, 9, 15].map((h, i) => `<span style="width:3px;border-radius:2px;height:${h * (o.amp ?? 1)}px;background:${C.hi};opacity:${.6 + .4 * (i % 2)}"></span>`).join("");
  return `<div style="position:absolute;left:${o.x}px;top:${o.y}px;display:flex;align-items:center;gap:12px;padding:13px 20px;border-radius:16px;background:${d ? "rgba(30,26,44,.92)" : "rgba(255,255,255,.95)"};box-shadow:0 14px 40px rgba(10,6,30,.35),0 0 0 1px ${d ? "rgba(255,255,255,.08)" : "rgba(0,0,0,.06)"};font:600 18px Inter;color:${d ? "#F3F1FF" : C.ink};white-space:nowrap"><span style="display:flex;align-items:center;gap:3px;height:22px">${b}</span>${text}${o.caret ? `<span style="width:2px;height:20px;background:${C.hi}"></span>` : ""}</div>`;
}
function trail(x1, y1, x2, y2, bend, d, upTo = 1) {
  let s = "";
  for (let i = 0; i <= 28 * upTo; i++) {
    const t = i / 28, mx = (x1 + x2) / 2 + bend[0], my = (y1 + y2) / 2 + bend[1];
    const x = (1 - t) ** 2 * x1 + 2 * (1 - t) * t * mx + t * t * x2, y = (1 - t) ** 2 * y1 + 2 * (1 - t) * t * my + t * t * y2;
    s += `<circle cx="${x}" cy="${y}" r="${1.4 + t * 1.6}" fill="${C.violet}" fill-opacity="${.18 + .6 * t}"/>`;
  }
  return `<svg style="position:absolute;left:0;top:0;overflow:visible" width="1" height="1">${s}</svg>`;
}
function at(x, y, html) { return `<div style="position:absolute;left:${x}px;top:${y}px">${html}</div>`; }
// Companion placed by its tip (the cue tip is at 3/28 of its box).
function companion(tipX, tipY, size, o = {}) { return at(tipX - size * 3 / 28, tipY - size * 3 / 28, cue(size, { stroke: true, glow: true, ...o })); }
function rings(cx, cy, r, color = C.violet) { return `<div style="position:absolute;left:${cx - r}px;top:${cy - r}px;width:${2 * r}px;height:${2 * r}px;border-radius:50%;border:2px solid ${color};opacity:.55"></div><div style="position:absolute;left:${cx - r * 1.6}px;top:${cy - r * 1.6}px;width:${3.2 * r}px;height:${3.2 * r}px;border-radius:50%;border:1.5px solid ${color};opacity:.22"></div>`; }
function pointer(x, y, s = 1) { return at(x, y, `<svg width="${18 * s}" height="${26 * s}" viewBox="0 0 18 26"><path d="M1.5 1.5v19l4.6-4.4 3 7.2 3.3-1.4-3-7h6.4z" fill="#111" stroke="#fff" stroke-width="1.4" stroke-linejoin="round"/></svg>`); }

// ---------- backgrounds ----------
const NIGHT_SKY = `background:radial-gradient(1200px 500px at 50% 118%, rgba(237,120,170,.55), transparent 70%),radial-gradient(900px 420px at 85% 105%, rgba(140,90,255,.45), transparent 70%),linear-gradient(180deg,#0E0B22 0%,#1A1240 52%,#3A1F55 82%,#5E2C5E 100%)`;
const DAY_SKY = `background:radial-gradient(1100px 520px at 50% 115%, rgba(240,160,200,.85), transparent 70%),linear-gradient(180deg,#C9BFF5 0%,#E2DCF8 45%,#F4E3EE 78%,#F0CADF 100%)`;
const PAPER = `background:radial-gradient(800px 500px at 100% 0%, rgba(154,134,255,.22), transparent 70%),radial-gradient(700px 500px at 0% 100%, rgba(237,150,190,.22), transparent 70%),${C.paper}`;
function stars(n, w, h) { let s = "", seed = 7; const r = () => (seed = (seed * 9301 + 49297) % 233280) / 233280; for (let i = 0; i < n; i++) s += `<span style="position:absolute;left:${r() * w}px;top:${r() * h * .7}px;width:${r() < .15 ? 2 : 1.2}px;height:${r() < .15 ? 2 : 1.2}px;border-radius:50%;background:#fff;opacity:${.25 + r() * .5}"></span>`; return s; }

// ---------- pages ----------
const PAGES = {
  logo: (dark) => ({ w: 1836, h: 412, transparent: true, html: `<div id="fit" style="position:absolute;left:24px;top:50%;transform:translateY(-50%)">${lockup(300, dark ? "#F3F1FF" : C.ink)}</div>` }),
  "logo-light": () => PAGES.logo(false), "logo-dark": () => PAGES.logo(true),

  og: () => ({ w: 1200, h: 630, html: `<div style="position:absolute;inset:0;${PAPER}"></div>
    <div style="position:absolute;left:96px;top:110px">${lockup(64, C.ink)}</div>
    <div style="position:absolute;left:96px;top:240px;width:1000px;font:800 64px/1.08 Inter;letter-spacing:-.035em;color:${C.ink}">The open-source alternative to OpenAI Skydive</div>
    <div style="position:absolute;left:96px;top:420px;font:500 27px Inter;color:${C.ink2}">Talk to your Mac, it clicks. Free, MIT, any model.</div>
    <div style="position:absolute;right:-60px;bottom:-70px;opacity:.13">${cue(380, { bars: true })}</div>` }),

  hero: (dark) => ({ w: 1600, h: 800, html: `<div style="position:absolute;inset:0;${dark ? NIGHT_SKY : DAY_SKY}"></div>${dark ? stars(90, 1600, 800) : ""}
    <div style="position:absolute;left:96px;top:72px">${lockup(34, dark ? "#F3F1FF" : C.ink)}</div>
    <div style="position:absolute;left:92px;top:232px;font:800 150px/.9 Inter;letter-spacing:-.06em;color:${dark ? "#fff" : C.ink}">Talk,<br>it clicks.</div>
    <div style="position:absolute;left:96px;top:540px;font:500 27px/1.4 Inter;color:${dark ? "rgba(243,241,255,.78)" : C.ink2}">The open-source alternative<br>to OpenAI Skydive. Any model.</div>
    ${directory({ x: 740, y: 130, w: 790, h: 520, dark })}
    ${trail(1460, 690, 1112, 212, [90, -40], dark, 1)}
    ${rings(1112, 213, 18)}
    ${companion(1225, 278, 64)}
    ${voicePill("Find Jev in Directory", { x: 1176, y: 676, dark: true, caret: true })}
    ${pointer(1452, 668)}` }),
  "hero-light": () => PAGES.hero(false), "hero-dark": () => PAGES.hero(true),

  compare: () => {
    const rows = [["Open source", "Yes, MIT", "No", "No (an old MIT snapshot exists)"], ["Models", "Any: OpenAI, Anthropic, Gemini, OpenRouter, local", "OpenAI only", "Chosen by the vendor"], ["Platforms", "macOS", "macOS", "macOS and Windows"], ["Price", "Free, you pay your model usage", "ChatGPT Pro, from $100 a month", "Free tier, $20 and $100 plans"]];
    const chk = `<svg width="16" height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="8" fill="${C.violet}" fill-opacity=".14"/><path d="M4.8 8.2l2.1 2.1 4.3-4.5" fill="none" stroke="${C.violet}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    return { w: 1600, h: 900, html: `<div style="position:absolute;inset:0;${PAPER}"></div>
    <div style="position:absolute;left:96px;top:78px;font:800 64px Inter;letter-spacing:-.04em;color:${C.ink}">Cantata compared</div>
    <div style="position:absolute;left:96px;top:170px;font:500 25px Inter;color:${C.ink2}">Open source, any model, free to run. You pay only for your model usage.</div>
    <div style="position:absolute;left:332px;top:278px;width:392px;height:540px;border-radius:24px;background:#fff;box-shadow:0 24px 60px rgba(79,51,214,.14),0 0 0 2px rgba(106,76,245,.28)"></div>
    <div style="position:absolute;left:96px;top:300px;width:1410px;font:500 18px/1.35 Inter;color:${C.ink}">
      <div style="display:grid;grid-template-columns:236px 392px 390px 392px;height:80px;align-items:center"><span></span><span style="padding-left:40px;display:flex;gap:10px;align-items:center">${cue(26)}<b style="font:600 25px Fraunces">Cantata</b></span><b style="padding-left:30px;color:${C.ink2};font-size:21px">OpenAI Skydive</b><b style="padding-left:30px;color:${C.ink2};font-size:21px">HeyClicky</b></div>
      ${rows.map((r, i) => `<div style="display:grid;grid-template-columns:236px 392px 390px 392px;height:108px;align-items:center;${i < 3 ? "border-bottom:1px solid rgba(22,20,29,.08)" : ""}"><b style="font-size:19px">${r[0]}</b><span style="padding:0 30px 0 40px;display:flex;gap:12px;align-items:center;font-weight:600">${chk}<span>${r[1]}</span></span><span style="padding-left:30px;color:${C.ink2}">${r[2]}</span><span style="padding-left:30px;color:${C.ink2}">${r[3]}</span></div>`).join("")}
    </div>
    <div style="position:absolute;left:96px;top:846px;font:500 15px Inter;color:${C.ink3}">Details for other products as of December 2026.</div>` };
  },

  how: () => {
    const card = (x, y, w, h, inner, o = {}) => `<div style="position:absolute;left:${x}px;top:${y}px;width:${w}px;height:${h}px;border-radius:18px;background:${o.bg || "#fff"};box-shadow:0 12px 34px rgba(30,20,70,.09),0 0 0 1px rgba(22,20,29,.05);padding:24px 26px;box-sizing:border-box">${inner}</div>`;
    const ic = (svg) => `<div style="width:40px;height:40px;border-radius:11px;background:rgba(106,76,245,.12);display:grid;place-items:center;margin-bottom:16px">${svg}</div>`;
    const h = (t) => `<div style="font:700 21px Inter;color:${C.ink};margin-bottom:8px">${t}</div>`;
    const p = (t) => `<div style="font:500 15px/1.45 Inter;color:${C.ink2}">${t}</div>`;
    const arrow = (d) => `<path d="${d}" fill="none" stroke="${C.violet}" stroke-width="2" marker-end="url(#ah)"/>`;
    const code = `<div style="margin-top:16px;background:${C.night};border-radius:12px;padding:16px 18px;font:500 15px/1.75 'SF Mono',Menlo,monospace;color:#E9E6FF"><div><span style="color:${C.hi}">✓</span> click 272 85</div><div><span style="color:${C.hi}">✓</span> type "Jev"</div><div style="display:flex;justify-content:space-between"><span><span style="color:${C.hi}">▸</span> press return</span><span style="color:#8E86B8;font-size:12px">running</span></div><div style="color:#6F6890">› done "Found J<span style="display:inline-block;width:7px;height:15px;background:${C.hi};vertical-align:-2px"></span></div></div>`;
    return { w: 1600, h: 900, html: `<div style="position:absolute;inset:0;${PAPER}"></div>
    <div style="position:absolute;left:96px;top:78px;font:800 64px Inter;letter-spacing:-.04em;color:${C.ink}">How it works</div>
    <div style="position:absolute;left:96px;top:170px;font:500 25px Inter;color:${C.ink2}">Screen and voice stream in. Each command runs the moment its line is written.</div>
    <svg style="position:absolute;left:0;top:0" width="1600" height="900"><defs><marker id="ah" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="${C.violet}"/></marker></defs>
      ${arrow("M398 378 H470")}${arrow("M398 600 C440 600 430 650 470 650")}${arrow("M676 600 V550")}${arrow("M882 420 C920 420 920 470 952 470")}${arrow("M882 670 C930 670 920 520 952 500")}${arrow("M1170 420 H1290")}
      <path d="M1396 600 V522" fill="none" stroke="${C.violet}" stroke-width="2" stroke-dasharray="5 6" marker-end="url(#ah)"/>
      <path d="M1512 420 H1550 V808 H52 V420 H92" fill="none" stroke="${C.violet}" stroke-width="2" stroke-dasharray="4 7" marker-end="url(#ah)"/></svg>
    ${card(96, 290, 300, 175, ic(`<svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="${C.violet}" stroke-width="1.8"><path d="M2 6V3h3M15 3h3v3M18 14v3h-3M5 17H2v-3"/><circle cx="10" cy="10" r="3"/></svg>`) + h("Screen stream") + p("Changed frames only, downscaled and timestamped."))}
    ${card(96, 510, 300, 175, ic(`<svg width="20" height="20" viewBox="0 0 20 20" fill="${C.violet}"><rect x="2" y="8" width="2" height="4" rx="1"/><rect x="6" y="5" width="2" height="10" rx="1"/><rect x="10" y="2" width="2" height="16" rx="1"/><rect x="14" y="6" width="2" height="8" rx="1"/></svg>`) + h("Voice") + p("Partial transcripts, checked while you speak."))}
    ${card(472, 230, 408, 320, h("Planner model") + p("Any model. One command per line.") + code)}
    ${card(472, 572, 408, 220, h("Fast decision model") + p("For me? Done? Risky? Stale?") + `<div style="display:flex;align-items:center;gap:16px;margin-top:22px"><span style="font:700 32px 'SF Mono',Menlo,monospace;color:${C.violet}">736 ms</span><span style="font:500 13px/1.4 Inter;color:${C.ink2}">five typed judgments<br>vs 2,619 ms to first text</span></div>`)}
    <div style="position:absolute;left:890px;top:364px;font:500 12px/1.3 Inter;color:${C.ink3};text-align:center">each line,<br>as written</div>
    ${card(954, 290, 214, 250, h("Safety gate") + p("Rules, risk, and your yes before anything irreversible.") + `<div style="margin-top:20px;display:inline-flex;align-items:center;gap:8px;padding:8px 13px;border-radius:999px;background:#fff;box-shadow:0 0 0 1.5px ${C.hold};font:600 13px Inter;color:${C.ink}"><svg width="16" height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6.5" fill="none" stroke="#F3E3B5" stroke-width="2.4"/><path d="M8 1.5a6.5 6.5 0 0 1 6.2 8.4" fill="none" stroke="${C.hold}" stroke-width="2.4"/></svg>Press Send <span style="color:${C.ink3};font-weight:500">in 3 s</span></div>`)}
    ${card(1292, 290, 218, 230, `<div style="margin-bottom:12px">${cue(44, { glow: true })}</div>` + h("Executor") + p("Mouse and keyboard on your Mac."))}
    <div style="position:absolute;left:1408px;top:550px;font:500 12px Inter;color:${C.ink3}">stop or pause</div>
    ${card(954, 600, 556, 150, h("You stay in charge") + p("Press Esc twice and everything stops.<br>Touch the mouse or keyboard and it pauses."), { bg: "#FBFAFE" })}
    <div style="position:absolute;left:0;width:1600px;top:820px;text-align:center;font:500 13px Inter;color:${C.ink3}">Fresh frames back to the screen stream</div>` };
  },

  modes: () => {
    const mini = (inner, o = {}) => `<div style="position:relative;height:300px;border-radius:20px 20px 0 0;overflow:hidden;${DAY_SKY}">${directory({ x: 34, y: 34, w: 520, h: 370, s: 0.62 })}${inner}</div>`;
    const card = (x, title, desc, inner) => `<div style="position:absolute;left:${x}px;top:262px;width:432px;height:530px;border-radius:20px;background:#fff;box-shadow:0 14px 40px rgba(30,20,70,.1),0 0 0 1px rgba(22,20,29,.05)">${inner}<div style="padding:28px 32px"><div style="font:700 27px Inter;color:${C.ink};margin-bottom:12px">${title}</div><div style="font:500 17px/1.5 Inter;color:${C.ink2}">${desc}</div></div></div>`;
    const pill = (t, x, y) => `<div style="position:absolute;left:${x}px;top:${y}px;display:flex;align-items:center;gap:7px;padding:6px 11px;border-radius:999px;background:#fff;box-shadow:0 6px 18px rgba(30,20,70,.18);font:600 12px Inter;color:${C.ink}"><span style="width:7px;height:7px;border-radius:50%;background:${C.violet}"></span>${t}<span style="width:8px;height:8px;border-radius:2px;background:${C.ink}"></span></div>`;
    const key = (x, y) => `<div style="position:absolute;left:${x}px;top:${y}px;padding:5px 10px;border-radius:7px;background:#fff;box-shadow:0 1.5px 0 rgba(0,0,0,.12),0 0 0 1px rgba(0,0,0,.06);font:600 12px 'SF Mono',Menlo,monospace;color:${C.ink2}">esc</div>`;
    return { w: 1600, h: 900, html: `<div style="position:absolute;inset:0;${PAPER}"></div>
    <div style="position:absolute;left:96px;top:78px;font:800 64px Inter;letter-spacing:-.04em;color:${C.ink}">Three modes. You stay in charge.</div>
    <div style="position:absolute;left:96px;top:170px;font:500 25px Inter;color:${C.ink2}">Dry-run is the default. Nothing is injected until you go live and confirm.</div>
    ${card(96, "Dry-run", "Shows what it would do. Nothing is clicked.", mini(`<div style="position:absolute;left:160px;top:69px;width:34px;height:34px;border-radius:50%;border:2px dashed ${C.violet};opacity:.8"></div><div style="position:absolute;left:214px;top:126px;width:180px;padding:14px 16px;border-radius:12px;background:${C.night};box-shadow:0 14px 30px rgba(10,6,30,.35);font:500 13px/1.8 'SF Mono',Menlo,monospace;color:#E9E6FF"><div style="font:600 11px Inter;color:#8E86B8;margin-bottom:4px">Would run</div>click 74 89<br>type "Jev"<br>press return</div>`))}
    ${card(584, "Background", "Works inside the target app. Your pointer never moves.", mini(rings(197, 107, 16) + companion(178, 88, 40) + pill("Working", 170, 136) + `<div style="position:absolute;left:372px;top:196px;width:50px;height:50px;border-radius:50%;border:1.5px solid rgba(22,20,29,.3);background:rgba(255,255,255,.35)"></div>` + pointer(390, 210, .8) + `<div style="position:absolute;left:356px;top:254px;font:600 12px Inter;color:${C.ink}">Your pointer</div>`))}
    ${card(1072, "Drive", "Uses your real mouse and keyboard. Move to take over.", mini(trail(320, 150, 204, 90, [20, -30], false) + companion(200, 86, 34) + pointer(214, 96, .8) + key(34, 268) + key(84, 268) + `<div style="position:absolute;left:138px;top:273px;font:600 12px Inter;color:${C.ink}">Twice stops everything</div>`))}` };
  },

  states: () => {
    const S = [["Idle", "Follows your cursor", null, {}], ["Listening", "Rings follow your voice", "Listening", {}], ["Thinking", "A light shimmer", "Thinking", { shimmer: 1 }], ["Working", "Flies, leaves a trail", "Working", {}], ["Paused", "Amber and still", "Paused", { state: "hold", glyph: "pause" }], ["Error", "One shake, plain words", "Can't find Search", { state: "error", glyph: "bang" }], ["Done", "Landed, verified", "Done", { glyph: "check" }]];
    const dot = { Paused: C.hold, "Can't find Search": C.cut, Done: C.ok };
    return { w: 1154, h: 212, html: `<div style="position:absolute;inset:0;background:#111016"></div>${S.map((s, i) => {
      const x = 6 + i * 164;
      const glowC = s[3].state === "hold" ? "rgba(242,166,0,.45)" : s[3].state === "error" ? "rgba(227,54,90,.4)" : "rgba(106,76,245,.5)";
      return `<div style="position:absolute;left:${x}px;top:6px;width:152px;height:200px;border-radius:14px;background:#19181F;box-shadow:0 0 0 1px rgba(255,255,255,.05);overflow:hidden">
        <div style="position:relative;height:118px">${s[0] === "Listening" ? rings(70, 56, 20) : ""}${s[0] === "Working" ? trail(118, 98, 70, 60, [12, 10], true) : ""}${at(52, 38, cue(44, { stroke: true, glow: true, glowColor: glowC, ...s[3] }))}${s[3].shimmer ? `<div style="position:absolute;left:52px;top:38px;width:44px;height:44px;-webkit-mask:url('data:image/svg+xml;utf8,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 28 28%22><path d=%22${CUE}%22/></svg>');background:linear-gradient(115deg,transparent 35%,rgba(255,255,255,.55) 50%,transparent 65%)"></div>` : ""}
        ${s[2] ? `<div style="position:absolute;left:50%;top:92px;transform:translateX(-50%);display:flex;align-items:center;gap:6px;padding:4px 9px;border-radius:999px;background:#26242E;font:600 10.5px Inter;color:#EDEBF2;white-space:nowrap"><span style="width:6px;height:6px;border-radius:50%;background:${dot[s[2]] || C.hi}"></span>${s[2]}<span style="width:6px;height:6px;border-radius:1.5px;background:#EDEBF2"></span></div>` : ""}</div>
        <div style="padding:14px 14px 0"><div style="font:700 13px Inter;color:#F3F1FF;margin-bottom:5px">${s[0]}</div><div style="font:500 11px Inter;color:#9894A3;white-space:nowrap">${s[1]}</div></div></div>`;
    }).join("")}` };
  },

  confirm: () => ({ w: 600, h: 361, html: `<div style="position:absolute;inset:0;${DAY_SKY}"></div>
    <div style="position:absolute;left:60px;top:66px;width:360px;height:188px;border-radius:12px;background:#fff;box-shadow:0 24px 60px rgba(40,20,90,.22);font:500 13px Inter">
      <div style="display:flex;gap:7px;padding:16px 16px 0">${["#FF5F57", "#FEBC2E", "#28C840"].map(c => `<span style="width:10px;height:10px;border-radius:50%;background:${c}"></span>`).join("")}</div>
      <div style="font:700 15px Inter;color:${C.ink};margin:14px 16px 12px">Directory</div>
      <div style="display:flex;gap:8px;margin:0 16px"><div style="flex:1;height:26px;border-radius:7px;box-shadow:0 0 0 1.5px #B9B6C2;display:flex;align-items:center;gap:6px;padding:0 9px;color:${C.ink}"><svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="#77737F" stroke-width="2"><circle cx="7" cy="7" r="5"/><path d="M11 11l3.5 3.5"/></svg>Jev</div><div style="height:26px;padding:0 11px;border-radius:7px;background:#F1F0F4;box-shadow:0 0 0 1px rgba(0,0,0,.06);display:grid;place-items:center;font-weight:600;color:${C.ink}">Search</div></div>
      <div style="margin:12px 16px;font:500 12px 'SF Mono',Menlo,monospace;color:#77737F">No search yet</div></div>
    ${companion(368, 150, 30, { state: "hold", glyph: "pause", glowColor: "rgba(242,166,0,.45)" })}
    <div style="position:absolute;left:182px;top:186px;display:flex;align-items:center;gap:9px;padding:6px 8px 6px 6px;border-radius:999px;background:rgba(255,255,255,.96);box-shadow:0 12px 32px rgba(40,20,90,.22),0 0 0 1px rgba(0,0,0,.05);font:600 13px Inter;color:${C.ink};white-space:nowrap">
      <svg width="28" height="28" viewBox="0 0 28 28"><circle cx="14" cy="14" r="12" fill="none" stroke="#F3E3B5" stroke-width="2.6"/><path d="M14 2a12 12 0 1 1-11.5 8.6" fill="none" stroke="${C.hold}" stroke-width="2.6"/><text x="14" y="18" font-family="Inter" font-weight="700" font-size="10.5" text-anchor="middle" fill="${C.ink}">30</text></svg>
      Press Search <span style="color:${C.ink3};font-weight:500;margin-left:-3px">in 30 s</span><span style="width:1px;height:18px;background:rgba(0,0,0,.1)"></span><span style="padding:4px 10px;border-radius:999px;background:#EFEEF2">Cancel</span><span style="padding:4px 8px;color:${C.violet}">Now</span></div>` }),

  // 600 x 600 loop. t in [0,1): 0-.45 you talk, .45-1 it clicks.
  talk: () => {
    const t = T, talk = t < 0.45;
    const words = "Find Jev in Directory", n = Math.round(Math.min(1, t / 0.32) * words.length);
    const fly = Math.min(1, Math.max(0, (t - 0.5) / 0.28)), e = fly < .5 ? 2 * fly * fly : 1 - (-2 * fly + 2) ** 2 / 2;
    const sx = 468, sy = 456, ex = 178, ey = 214, bx = 70, by = -60;
    const mx = (sx + ex) / 2 + bx, my = (sy + ey) / 2 + by;
    const px = (1 - e) ** 2 * sx + 2 * (1 - e) * e * mx + e * e * ex, py = (1 - e) ** 2 * sy + 2 * (1 - e) * e * my + e * e * ey;
    const typed = t > 0.82 ? "Jev".slice(0, Math.min(3, Math.ceil((t - 0.82) / 0.04))) : "";
    const amp = talk ? 0.55 + 0.45 * Math.abs(Math.sin(t * 60)) : 0.3;
    return { w: 600, h: 600, html: `<div style="position:absolute;inset:0;${DAY_SKY}"></div>
      <div style="position:absolute;left:0;width:600px;top:52px;text-align:center;font:800 64px Inter;letter-spacing:-.05em;color:${C.ink}">${talk ? "You talk." : "It clicks."}</div>
      ${directory({ x: 40, y: 160, w: 790, h: 520, s: 0.66, query: typed || null, focus: !!typed, caret: !!typed && typed.length < 3 })}
      ${!talk && fly > 0 ? trail(sx, sy, ex, ey, [bx, by], false, e) : ""}
      ${talk ? rings(sx + 13, sy + 13, 20 + 6 * amp) : ""}
      ${talk ? voicePill(words.slice(0, n) || "&nbsp;", { x: 186, y: 486, dark: false, amp, caret: n < words.length }) : ""}
      ${companion(px, py, 40)}
      ${pointer(talk ? 490 : 506, talk ? 470 : 500)}
      <div style="position:absolute;left:0;bottom:20px;width:600px;display:flex;justify-content:center">${lockup(24, C.ink)}</div>` };
  },
};

(function main() {
  const name = P.get("p") || "logo-light";
  const page = PAGES[name]();
  document.documentElement.style.background = page.transparent ? "transparent" : "#fff";
  const st = document.getElementById("stage");
  st.style.width = page.w + "px"; st.style.height = page.h + "px";
  st.innerHTML = page.html;
  document.fonts.ready.then(() => {
    const fit = document.getElementById("fit");
    if (fit) {  // scale the lockup to fill the logo canvas
      const r = fit.getBoundingClientRect(), k = Math.min((page.w - 48) / r.width, (page.h - 24) / r.height);
      fit.style.transform = `translateY(-50%) scale(${k})`; fit.style.transformOrigin = "0 50%";
    }
    document.title = "ready";
  });
})();
