"""The two-print display as a Streamlit component that stays alive between picks.

A plain components.html frame is rebuilt on every rerun, so the whole display blinks. This component
is one persistent frame: each pick arrives as a "streamlit:render" message with the new arguments,
and only the print whose fighter changed redraws (pen first, then ink). Reduced-motion users get the
finished print straight away.
"""

import re
import shutil
import tempfile
from functools import cache
from pathlib import Path

import streamlit.components.v1 as components

RENDERER = Path(__file__).parent / "components" / "fingerprint" / "fingerprint.js"

# Only what the drawing and the forensic notes need goes to the browser: no record or weight.
DRAW_PARAMS = [
    "fighter_id", "fighter_name", "archetype", "sig_landed_per_min", "sig_absorbed_per_min",
    "head_pct", "reach_in", "stance", "finish_rate", "ko_losses",
]
DRAW_FIGHT_FIELDS = ["result", "method_group", "opponent_name", "event_name", "event_date", "end_round", "end_time_s"]
FONT_DIR = Path(__file__).parent / "static" / "fonts"
FRAME_HEIGHT = 760  # first paint only; the frame then reports its real height


def _for_drawing(payload: dict) -> dict:
    return {
        "params": {k: payload["params"].get(k) for k in DRAW_PARAMS},
        "fights": [{k: f.get(k) for k in DRAW_FIGHT_FIELDS} for f in payload["fights"]],
    }


def _without_comments(js: str) -> str:
    """Drop comments so the page source doesn't narrate how stats shape the print."""
    js = re.sub(r"/\*.*?\*/\n?", "", js, flags=re.DOTALL)
    js = re.sub(r"(?m)^[ \t]*//[^\n]*\n", "", js)
    return re.sub(r"(?m)[ \t]+//[^\n]*$", "", js)


def component_args(a: dict, b: dict, match: dict | None) -> dict:
    score = match.get("score") if match else None
    return {
        "a": _for_drawing(a),
        "b": _for_drawing(b),
        "score": f"{score}%" if score is not None else "–",
        "match": match,
    }


INDEX_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<style>
  @font-face { font-family: "Familjen Grotesk"; font-weight: 400 700; font-style: normal; font-display: swap;
               src: url("./familjen-grotesk.woff2") format("woff2"); }
  :root { --ink: #111418; --soft: #3b424c; --rule: #c5cad1; --gap: 32px; }
  * { box-sizing: border-box; }
  body { margin: 0; background: transparent; color: var(--ink);
         font: 16px/1.4 "Familjen Grotesk", "Helvetica Neue", Arial, sans-serif; overflow: hidden; }
  button { font: inherit; color: inherit; }
  button:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
  .sheet { display: grid; grid-template-columns: 5fr 2fr 5fr; column-gap: var(--gap); align-items: start; }
  .sheet > section { display: contents; }
  .name { grid-row: 1; align-self: end; margin: 0; padding: 20px 0 14px; font-size: clamp(30px, 4vw, 52px); font-weight: 600;
          line-height: 1.02; letter-spacing: -0.022em; overflow-wrap: anywhere; }
  #a .name, #a .print { grid-column: 1; }
  #b .name, #b .print { grid-column: 3; }
  .print { grid-row: 2; position: relative; width: 100%; aspect-ratio: 300 / 375; background: #fff; }
  .print canvas, .print svg { position: absolute; inset: 0; width: 100%; height: 100%; }
  .print svg { display: none; }
  body.forensic .print svg { display: block; }
  .score { grid-column: 2; grid-row: 2; align-self: center; text-align: left; }
  .score .pct { font-size: clamp(48px, 7.4vw, 108px); font-weight: 600; line-height: 1; letter-spacing: -0.035em;
                font-variant-numeric: tabular-nums; margin-left: -0.04em; }
  .score .label { margin-top: 6px; font-size: 17px; color: var(--soft); }
  #forensic { display: inline-flex; align-items: center; gap: 9px; margin-top: 28px; padding: 6px 0; border: 0;
              background: none; cursor: pointer; font-size: 16px; text-align: left; }
  #forensic .box { flex: none; width: 18px; height: 18px; border: 1.5px solid var(--ink); background: #fff; position: relative; }
  #forensic[aria-pressed="true"] .box { background: var(--ink); }
  #forensic[aria-pressed="true"] .box::after { content: ""; position: absolute; left: 4px; top: 0; width: 5px; height: 10px;
      border: solid #fff; border-width: 0 2px 2px 0; transform: rotate(45deg); }
  .legend { display: none; grid-column: 1 / -1; margin: 16px 0 0; font-size: 14px; color: var(--soft); }
  body.forensic .legend { display: flex; flex-wrap: wrap; gap: 4px 20px; }
  .legend span { display: inline-flex; align-items: center; gap: 6px; }
  .legend svg { width: 14px; height: 14px; flex: none; }
  .m { cursor: zoom-in; }
  .m * { pointer-events: all; }
  .m:hover * { stroke-width: 3; }
  #tip { position: absolute; display: none; z-index: 5; max-width: 260px; pointer-events: none; background: #fff;
         border: 1px solid var(--ink); padding: 8px 10px; font-size: 14px; line-height: 1.35; }
  #tip strong { display: block; margin-bottom: 2px; }
  #tip .fine { color: var(--soft); font-size: 13px; margin-top: 4px; }
  #explain, #match { display: none; }
  body.forensic #explain, body.forensic #match { display: block; }
  .panel { margin: 56px 0 0; overflow-x: auto; }
  .panel + .panel { margin-top: 48px; }
  .panel h3 { margin: 0 0 10px; font-size: 24px; font-weight: 600; letter-spacing: -0.012em; }
  .panel table { width: 100%; border-collapse: collapse; font-size: 16px; }
  .panel th, .panel td { text-align: left; padding: 10px 0 10px 16px; border-bottom: 1px solid var(--rule); vertical-align: top; }
  .panel th:first-child, .panel td:first-child { padding-left: 0; }
  .panel thead th { font-weight: 600; border-bottom: 1.5px solid var(--ink); vertical-align: bottom; }
  .panel td.val, .panel th.val { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .panel .num { text-align: right; }
  .panel .fine { display: block; color: var(--soft); font-size: 14px; }
  .panel p.fine { margin: 12px 0 0; }
  .panel .src { display: none; color: var(--soft); font-size: 14px; }
  .panel tfoot td { border-bottom: none; padding-top: 6px; padding-bottom: 6px; color: var(--soft); }
  .panel tfoot tr:first-child td { border-top: 1.5px solid var(--ink); padding-top: 12px; }
  .panel tfoot tr.total td { font-weight: 600; font-size: 28px; line-height: 1.1; color: var(--ink);
                             border-top: 1px solid var(--rule); padding-top: 12px; }
  @media (max-width: 640px) {
    :root { --gap: 12px; }
    .sheet { grid-template-columns: 1fr 1fr; }
    #a .name, #a .print { grid-column: 1; }
    #b .name, #b .print { grid-column: 2; }
    .name { font-size: clamp(22px, 7vw, 30px); padding: 14px 0 10px; }
    .score { grid-column: 1 / -1; grid-row: 3; margin-top: 20px; padding-top: 14px; border-top: 1px solid var(--rule);
             display: grid; grid-template-columns: auto 1fr; align-items: baseline; column-gap: 14px; }
    .score .pct { font-size: 56px; }
    .score .label { margin: 0; }
    #forensic { grid-column: 1 / -1; margin-top: 10px; }
    .legend { grid-row: 4; }
    .panel { margin-top: 40px; }
    .panel h3 { font-size: 21px; }
    .panel table { font-size: 15px; }
    .panel th, .panel td { padding: 9px 0 9px 10px; }
    #explain th:nth-child(2), #explain td:nth-child(2) { display: none; }
    #explain .src { display: block; }
    #explain td.val { white-space: normal; }
    .panel tfoot tr.total td { font-size: 24px; }
  }
</style></head>
<body class="forensic">
<main class="sheet">
  <section id="a" aria-label="First fighter"><h2 class="name"></h2><div class="print"><canvas class="ink"></canvas><canvas class="strokes"></canvas><svg></svg></div></section>
  <div class="score"><div class="pct" id="score"></div><div class="label">style match</div>
    <button id="forensic" type="button" aria-pressed="true"><span class="box" aria-hidden="true"></span>Forensic view</button></div>
  <section id="b" aria-label="Second fighter"><h2 class="name"></h2><div class="print"><canvas class="ink"></canvas><canvas class="strokes"></canvas><svg></svg></div></section>
  <div class="legend" aria-label="Key to the marks">
    <span><svg viewBox="0 0 14 14"><circle cx="7" cy="7" r="5.5" fill="none" stroke="#111418" stroke-width="2"/></svg>win</span>
    <span><svg viewBox="0 0 14 14"><rect x="1.5" y="1.5" width="11" height="11" fill="none" stroke="#111418" stroke-width="2"/></svg>loss</span>
    <span><svg viewBox="0 0 14 14"><path d="M7 .5L13.5 7L7 13.5L.5 7Z" fill="none" stroke="#111418" stroke-width="2"/></svg>draw or other</span>
    <span><svg viewBox="0 0 14 14"><rect width="14" height="14" fill="#d62828"/></svg>KO/TKO</span>
    <span><svg viewBox="0 0 14 14"><rect width="14" height="14" fill="#2563eb"/></svg>submission</span>
    <span><svg viewBox="0 0 14 14"><rect width="14" height="14" fill="#6b7280"/></svg>decision</span>
    <span>One mark per fight, oldest nearest the core. Hover or tap a mark for the fight.</span>
  </div>
</main>
<div id="explain" class="panel"></div>
<div id="match" class="panel"></div>
<div id="tip" role="tooltip"></div>
<script type="module">
import { drawPrint, explainRows, markNote } from "./renderer.js";

const send = (type, data = {}) => window.parent.postMessage({ isStreamlitMessage: true, type, ...data }, "*");
const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const shown = { a: null, b: null };
const current = { a: null, b: null };
const resize = () => send("streamlit:setFrameHeight", { height: Math.ceil(document.body.getBoundingClientRect().height) });
new ResizeObserver(resize).observe(document.body);
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text != null) e.textContent = text; if (cls) e.className = cls; return e; };

function buildExplainer() {
  const box = document.getElementById("explain");
  if (!current.a || !current.b) return;
  const rowsA = explainRows(current.a.params, current.a.fights), rowsB = explainRows(current.b.params, current.b.fights);
  const table = el("table"), head = el("tr");
  for (const [h, cls] of [["Print feature"], ["Comes from"], [current.a.params.fighter_name, "num"], [current.b.params.fighter_name, "num"]]) head.append(el("th", h, cls));
  table.append(el("thead")); table.tHead.append(head);
  const body = el("tbody");
  rowsA.forEach((r, k) => {
    const tr = el("tr"), feat = el("td");
    feat.append(el("strong", r.feature), el("span", r.source, "src"), el("span", r.effect, "fine"));
    tr.append(feat, el("td", r.source), el("td", r.value, "val num"), el("td", rowsB[k].value, "val num"));
    body.append(tr);
  });
  table.append(body);
  box.replaceChildren(el("h3", "How each print is made"), table);
}

function buildMatch(match) {
  const box = document.getElementById("match");
  const title = el("h3", "How the style match is made");
  if (!match) { box.replaceChildren(title, el("p", "No style stats for these fighters yet, so there is no score.", "fine")); return; }
  const dash = v => (v == null ? "–" : String(v));
  const table = el("table"), head = el("tr");
  const headings = [["Style stat (UFC percentile)"], [current.a.params.fighter_name, "num"],
                    [current.b.params.fighter_name, "num"], ["Gap", "num"]];
  for (const [h, cls] of headings) head.append(el("th", h, cls));
  table.append(el("thead")); table.tHead.append(head);
  const body = el("tbody");
  for (const r of match.rows) {
    const tr = el("tr");
    tr.append(el("td", r.label), el("td", dash(r.a), "val num"), el("td", dash(r.b), "val num"), el("td", dash(r.gap), "val num"));
    body.append(tr);
  }
  table.append(body);
  const foot = el("tfoot");
  const line = (label, value, cls) => {
    const tr = el("tr", null, cls), td = el("td", label); td.colSpan = 3;
    tr.append(td, el("td", value, "val num")); foot.append(tr);
  };
  const [styleA, styleB] = match.archetypes;
  if (match.score == null) {
    line(`Only ${match.shared} stat${match.shared === 1 ? "" : "s"} both fighters have; ${match.min_shared} are needed for a score`, "–");
    line("Style match", "–", "total");
  } else {
    line(`Average gap over the ${match.shared} stats both fighters have`, match.avg_gap.toFixed(1));
    line("100 − average gap", match.base.toFixed(1));
    line(match.penalty ? `Different style labels (${styleA} vs ${styleB})` : `Same style label (${styleA})`,
         match.penalty ? `−${match.penalty}` : "0");
    line("Style match", `${match.score}%`, "total");
  }
  table.append(foot);
  box.replaceChildren(title, table,
    el("p", "Each stat is a percentile: the share of established UFC fighters at or below this fighter. The gap is how far apart the two are.", "fine"));
}

const tip = document.getElementById("tip");
function showTip(slot, mark, event) {
  const { fights } = current[slot];
  const i = Number(mark.dataset.i), note = markNote(fights[i], i, fights.length);
  const heading = el("strong", note.heading); heading.style.color = note.color;
  const lines = note.lines.map((line, k) => el("div", line, k === note.lines.length - 1 ? "fine" : null));
  tip.replaceChildren(heading, ...lines);
  tip.style.display = "block";
  const x = Math.min(event.clientX + 14, document.body.clientWidth - tip.offsetWidth - 4);
  const y = event.clientY + 14 + tip.offsetHeight > window.innerHeight ? event.clientY - tip.offsetHeight - 10 : event.clientY + 14;
  tip.style.left = Math.max(4, x) + "px";
  tip.style.top = Math.max(4, y) + window.scrollY + "px";
}
for (const slot of ["a", "b"]) {
  const svg = document.querySelector(`#${slot} svg`);
  const onMark = event => { const mark = event.target.closest(".m"); if (mark) showTip(slot, mark, event); else tip.style.display = "none"; };
  svg.addEventListener("pointermove", onMark);
  svg.addEventListener("click", onMark);
  svg.addEventListener("pointerleave", () => { tip.style.display = "none"; });
}
const scoreEl = () => document.getElementById("score");
let scoreRun = 0, scoreNow = 0;

function countTo(score) {
  const target = parseInt(score, 10);
  const run = ++scoreRun;
  if (Number.isNaN(target) || calm) { scoreEl().textContent = score; scoreNow = Number.isNaN(target) ? 0 : target; return; }
  const from = scoreNow, start = performance.now(), duration = 1800;
  const step = now => {
    if (run !== scoreRun) return;
    const t = Math.min(1, (now - start) / duration), eased = t * t * (3 - 2 * t);
    scoreNow = Math.round(from + (target - from) * eased);
    scoreEl().textContent = scoreNow + "%";
    if (t < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

window.addEventListener("message", event => {
  if (!event.data || event.data.type !== "streamlit:render") return;
  const args = event.data.args;
  countTo(args.score);
  for (const slot of ["a", "b"]) {
    const { params, fights } = args[slot];
    current[slot] = args[slot];
    if (shown[slot] === params.fighter_id) continue;
    shown[slot] = params.fighter_id;
    const fig = document.getElementById(slot);
    fig.querySelector(".name").textContent = params.fighter_name;
    fig.setAttribute("aria-label", params.fighter_name);
    drawPrint(fig.querySelector("canvas.ink"), fig.querySelector("svg"), params, fights,
              { strokes: fig.querySelector("canvas.strokes"), animate: !calm });
  }
  buildExplainer();
  buildMatch(args.match);
  resize();
});
document.getElementById("forensic").addEventListener("click", event => {
  const on = document.body.classList.toggle("forensic");
  event.currentTarget.setAttribute("aria-pressed", String(on));
  if (!on) tip.style.display = "none";
  resize();
});
send("streamlit:componentReady", { apiVersion: 1 });
</script>
</body></html>
"""


@cache
def build_component_dir() -> Path:
    """Write the component's page and a comment-free copy of the renderer to a folder Streamlit serves."""
    folder = Path(tempfile.mkdtemp(prefix="fighterprints-component-"))
    (folder / "index.html").write_text(INDEX_HTML)
    # Not served as fingerprint.js: ad blockers block that name as a tracking script, and the frame never loads.
    (folder / "renderer.js").write_text(_without_comments(RENDERER.read_text()))
    shutil.copy(FONT_DIR / "familjen-grotesk.woff2", folder / "familjen-grotesk.woff2")  # the frame has its own origin path
    return folder


@cache
def _component():
    return components.declare_component("fighterprints", path=str(build_component_dir()))


def show_prints(a: dict, b: dict, match: dict | None) -> None:
    """Draw both prints and the score. The stable key keeps the same frame alive across picks."""
    _component()(**component_args(a, b, match), key="prints", default=None, height=FRAME_HEIGHT)
