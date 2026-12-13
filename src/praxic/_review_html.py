"""Static shell and offline controls for the visual review."""

from base64 import b64encode
from hashlib import sha256

HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="color-scheme" content="dark">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-SCRIPT_HASH'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Praxic review</title>
<style>
:root{color-scheme:only dark;--paper:#101417;--panel:#171d21;--raised:#1d252a;--line:#2c373e;
--ink:#eef3f6;--muted:#a4b3bd;--b:#61dfc2;--a:#89afff;--warm:#f8b475;
background:var(--paper);accent-color:var(--b)}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,sans-serif;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{width:min(1360px,94%);margin:auto;padding-bottom:48px}
header,.bar,.legend{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{border-bottom:1px solid var(--line);padding:16px 0}
header strong{font-size:19px;letter-spacing:-.7px}header span,.muted,small{color:var(--muted)}
header button{margin-left:auto}
#toggle:after{content:"";display:inline-block;width:6px;height:6px;margin:0 3px 3px 12px;
border:solid var(--muted);border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
#toggle[aria-expanded=true]:after{transform:rotate(225deg);margin-bottom:0}
h1,h2,p{margin:0}h1{font-size:2rem;letter-spacing:-.04em;line-height:1.2}
h2{font-size:18px;letter-spacing:-.02em}
#intro{margin:26px 0 22px}#intro p{margin-top:7px}
#status{font-size:12px;text-transform:uppercase;letter-spacing:.07em;font-weight:650}
.eyebrow,th{font-size:13px;font-weight:650}
#status{background:var(--raised);padding:5px 10px;border-radius:5px}
#workspace:not([hidden]){display:grid;grid-template-columns:minmax(240px,23%) minmax(0,1fr);gap:18px;align-items:start}
section,aside{background:var(--panel);border:1px solid var(--line);border-radius:10px;min-width:0}
section{padding:20px}#issues,#audit{margin-bottom:16px}
#chart{margin-bottom:16px}
.bar{justify-content:space-between}
button,select{cursor:pointer;background:var(--raised);color:inherit;border:1px solid var(--line);
border-radius:6px;padding:7px 10px;font:inherit;font-size:14px;max-width:100%}
button:hover,select:hover,header button[aria-expanded=true]{border-color:var(--b)}
option{background:var(--raised);color:var(--ink)}
label:not([hidden]){display:flex;gap:8px;align-items:center;font-size:14px;cursor:pointer;min-height:36px}
input{margin:0;width:16px;height:16px;cursor:pointer}
label:has(:disabled),input:disabled{color:var(--muted);cursor:default}
#empty p{margin:6px 0 16px}
#label,#list b{white-space:pre-wrap}
#list button:hover{background:var(--raised)}
:focus-visible{outline:3px solid var(--a);outline-offset:2px}
aside .bar{padding:16px}aside select{width:100%}
#list{max-height:65vh;overflow:auto;border-radius:0 0 9px 9px}
#list button{display:block;width:100%;background:var(--panel);text-align:left;padding:14px;border:0;border-top:1px solid var(--line);
border-radius:0;border-left:3px solid transparent}
#list button:focus-visible{outline-offset:-3px}
#list [aria-pressed=true],tr.chosen{background:color-mix(in srgb,var(--b) 9%,var(--panel))}
#list [aria-pressed=true]{border-left-color:var(--b)}
#list .bar{padding:5px 0 0;font-size:13px}
#list b{font-size:15px}
.improved,.comparable,.candidate{color:var(--b)}
.regressed,.unmet,.incomplete{color:var(--warm)}
.baseline{color:var(--a)}
.legend{padding:12px 0 16px;margin-bottom:10px;border-bottom:1px solid var(--line);font-size:14px;gap:8px 22px}
.legend span{display:flex;align-items:center;gap:7px}
.legend span:before{content:"";width:20px;border-top:2px dashed;flex:none}
.legend b{white-space:pre-wrap}
#plot{width:100%;height:300px;display:block;color:var(--muted);font:12px system-ui}
#plot text{fill:currentColor}#plot .grid{stroke:var(--line)}
#plot .bound{stroke:var(--warm);stroke-dasharray:6 4;stroke-width:1.6}
#plot .point{cursor:pointer}#plot .point:hover,#plot .point:focus-visible{stroke:var(--ink);stroke-width:2.5}
#x{text-align:center}
.eyebrow,th{color:var(--muted)}
#result{font-weight:600}
#result:first-letter,#list .bar span:first-child:first-letter{text-transform:uppercase}
#note{margin-top:12px;font-size:13px}
.scroll{overflow:auto;margin-top:14px;border:1px solid var(--line);border-radius:7px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:right;padding:6px 12px;border-bottom:1px solid var(--line);white-space:nowrap}
th{background:var(--raised);padding-block:10px}
th:first-child,td:first-child,th:nth-last-child(-n+2),td:nth-last-child(-n+2){text-align:left}
tbody tr:last-child td{border-bottom:0}
td:nth-last-child(2){color:var(--muted)}
.chosen td:nth-last-child(2){color:var(--ink);font-weight:600}
tbody tr:hover{background:var(--raised)}
td:first-child{white-space:pre-wrap;min-width:110px;max-width:22rem}
th{white-space:normal;min-width:6rem;max-width:18rem}
tr.inspected{outline:2px solid var(--a);outline-offset:-2px}
td button{font:inherit;text-decoration:underline;text-underline-offset:3px;padding:6px 4px;border:0;background:none;color:var(--a)}
td button:hover,summary:hover{color:var(--b)}
pre,code{font:13px/1.6 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
pre{background:var(--paper);padding:14px;border-radius:6px}#audit p,#detail{margin-top:12px}
summary{cursor:pointer}#audit details{margin-top:16px}
#detail{scroll-margin:20px}#detail:focus-visible{outline-offset:6px}
#issues ul{padding-left:22px;margin-bottom:0}
#issues li+li{margin-top:6px}
@media(max-width:800px){
#workspace:not([hidden]){display:block}aside{margin-bottom:12px}#list{max-height:175px}
h1{font-size:1.55rem}
section{padding:14px}header{gap:7px;font-size:13px}#plot{height:250px}
#intro{margin:18px 0}#list button{padding:10px}.legend{gap:6px 12px}
button,select,label{min-height:42px}
aside .bar{padding:12px}aside select{width:auto}
#chart>.bar{gap:6px}
#intro .bar{gap:8px}
#intro p,#hint{font-size:14px}}
@media(max-width:600px){
.legend{align-items:flex-start;flex-direction:column}
#intro .bar{align-items:flex-start;flex-direction:column-reverse}
#chart>.bar:first-child{display:block}
#result{display:block;margin-top:4px}
thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
table,tbody{display:block}
tbody tr{display:grid;grid-template-columns:1fr auto;align-items:center;padding:8px 12px;border-bottom:1px solid var(--line)}
tbody tr:last-child{border:0}
td{border:0;padding:2px 0;white-space:normal;min-width:0}
td:first-child{min-width:0;max-width:none;font-weight:600}
td:last-child{grid-area:1/2;text-align:right}
td:not(:first-child,:last-child){grid-column:1/-1;display:flex;justify-content:space-between;gap:12px}
td[data-field]:before{content:attr(data-field);color:var(--muted);text-align:left}
td:nth-last-child(2){margin:4px 0 6px}
.scroll{overflow:visible}}
</style></head>
<body><main>
<header><svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
<rect width="26" height="26" rx="6" fill="var(--b)"/>
<path d="M5 19L10 11L15 14L21 6" fill="none" stroke="var(--panel)" stroke-width="2.5"/>
</svg><strong>Praxic</strong><span>Review</span>
<button id="toggle" aria-expanded="false" aria-controls="audit">Provenance</button></header>
<noscript>Enable JavaScript to inspect this offline review.</noscript>
<div id="intro"><div class="bar"><h1 id="title"></h1><span id="status"></span></div>
<p class="muted" id="question"></p></div>
<section id="audit" hidden><h2>Provenance</h2></section>
<section id="issues" hidden></section>
<div id="workspace" hidden>
<aside><div class="bar"><h2>Cases</h2><span id="count" class="muted" role="status"></span>
<select id="filter" aria-label="Filter cases">
<option value="">All outcomes</option><option value="regressed">Regressions</option>
<option value="unmet">Unmet bounds</option><option value="improved">Improvements</option>
<option value="unchanged">Unchanged</option></select></div>
<div id="list"></div></aside>
<div style="min-width:0">
<section id="empty" hidden><h2>No matching cases</h2>
<p class="muted">No cases match this filter.</p><button id="reset">Show all cases</button></section>
<div id="case">
<section id="chart">
<div class="bar" aria-live="polite"><h2 id="label"></h2><span id="result"></span></div>
<div class="legend" id="legend"></div>
<div class="bar"><span class="eyebrow" id="y"></span>
<label><input type="checkbox" id="log"> Log quality</label></div>
<svg id="plot" role="group" aria-describedby="note"></svg>
<p class="eyebrow" id="x"></p><p class="muted" id="note"></p>
</section>
<section><div class="bar"><h2>Observations</h2><span class="muted" id="hint"></span></div>
<div class="scroll" tabindex="0" role="region" aria-label="Observation table">
<table aria-label="Observed data for the current case"><thead><tr id="columns"></tr></thead>
<tbody id="rows"></tbody></table></div>
<div id="detail" hidden tabindex="-1"><div class="bar"><h2 id="rowTitle"></h2><button id="back">Back to observation</button></div><pre id="raw"></pre></div>
</section></div></div></div></main>
<script type="application/json" id="data">"""

SCRIPT = r"""
'use strict';
const $ = id => document.getElementById(id);
const {review:r, cases, bound} = JSON.parse($('data').textContent);
const roles = ['baseline','candidate'];
const target = r.target !== null;
const metric = target ? 'cost' : 'quality';
const units = r.checks?.units;
const indexName = r.source === 'csv' ? 'Record' : 'Branch';
const rule = (target ? 'Target · ' + r.quality + (r.better === 'lower' ? ' ≤ ' : ' ≥ ')
                     : 'Budget · ' + r.cost + ' ≤ ') + bound;
const add = (parent, tag, text, cls='') => {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = cls;
  parent.append(node);
  return node;
};
$('title').textContent = r.baseline + ' vs ' + r.candidate;
$('status').textContent = $('status').className = r.status;
$('question').textContent = rule + '   ·   ' + (target ? 'Lowest ' + r.cost : 'Best ' + r.quality)
  + '   ·   ' + (target ? 'Δ = ' : r.better + ' is better   ·   Δ = ') + r.candidate + ' − ' + r.baseline;
$('toggle').onclick = () => {
  $('audit').hidden = !$('audit').hidden;
  $('toggle').setAttribute('aria-expanded', !$('audit').hidden);
};
add($('audit'),'p',r.protocol.name + ' · ' + r.protocol.format + ' v' + r.protocol.version);
for (const [name, hash] of [['Protocol',r.protocol.sha256],[r.source === 'csv' ? 'CSV' : 'report.json',r.source_sha256]]) {
  add($('audit'),'p',name + ' SHA-256','eyebrow');
  add($('audit'),'code',hash ?? 'Unavailable for in-memory protocol');
}
if (r.checks) {
  const checks = add($('audit'),'details','');
  add(checks,'summary','Protocol checks');
  add(checks,'pre',JSON.stringify(r.checks,null,2));
}
if (r.issues.length) {
  $('issues').hidden = false;
  const incomplete = r.status === 'incomplete';
  const block = incomplete ? $('issues') : add($('issues'),'details','');
  add(block,incomplete ? 'h2' : 'summary',incomplete ? 'Incomplete review · No comparisons available'
    : 'Unmet bounds (' + r.issues.length + ')','unmet');
  const ul = add(block,'ul','');
  for (const issue of r.issues) add(ul,'li',issue);
}
let active;
const plot = $('plot');
const all = c => roles.flatMap(role => c[role]);
const delta = c => c.delta === null ? 'Bound unmet' :
  (c.delta.startsWith('-') || c.direction === 'unchanged' ? '' : '+') + c.delta + ' ' + units[metric];
const column = role => units[role] && units[role] !== r[role] ? r[role] + ' (' + units[role] + ')' : r[role];

function inspect(p, origin) {
  $('back').onclick = () => {
    const source = $('row-' + p.index).querySelector('button');
    (origin.isConnected ? origin : source).focus();
  };
  $('detail').hidden = false;
  $('rowTitle').textContent = indexName + ' ' + p.index + ' · Review fields';
  $('raw').textContent = p.row;
  document.querySelectorAll('.inspected').forEach(el => el.classList.remove('inspected'));
  $('row-' + p.index).classList.add('inspected');
  $('detail').focus();
}

function show(c) {
  active = c;
  $('empty').hidden = !!c;
  $('case').hidden = !c;
  if (!c) return;
  $('label').textContent = c.label;
  $('result').textContent = c.direction === 'unmet' ? delta(c) : c.direction + ' · Δ ' + delta(c);
  $('result').className = c.direction;
  $('detail').hidden = true;
  $('rows').replaceChildren();
  $('legend').replaceChildren();
  for (const role of roles) {
    const chosen = c[role].find(p => p.selected);
    const text = (role === 'baseline' ? '● ' : '◆ ') + r[role];
    add($('legend'),'b',text + ' · ' + (chosen ? chosen[metric] + ' ' + units[metric] : 'unmet'),role);
    for (const p of c[role]) {
      const row = add($('rows'),'tr','',p.selected ? 'chosen' : '');
      row.id = 'row-' + p.index;
      add(row,'td',text,role);
      for (const field of ['progress','cost','quality']) {
        add(row,'td',p[field]).dataset.field = r[field];
      }
      add(row,'td',p.selected ? 'Selected' : p.excluded ? 'Excluded · ' + p.failures.join(', ') : 'Observed');
      const button = add(add(row,'td',''),'button',indexName + ' ' + p.index);
      button.onclick = () => inspect(p,button);
    }
  }
  add($('legend'),'span',rule,'unmet');
  const qualities = all(c).filter(p => !p.excluded).map(p => Number(p.quality));
  $('log').parentElement.hidden = !qualities.length;
  if (target) qualities.push(Number(bound));
  const positive = qualities.every(v => v>0);
  $('log').disabled = !positive;
  $('log').checked = positive && qualities.reduce((a,b) => Math.max(a,b),0) /
    qualities.reduce((a,b) => Math.min(a,b),Infinity) >= 100;
  draw();
}

function filter() {
  const visible = cases.filter(c => !$('filter').value || c.direction === $('filter').value);
  $('count').textContent = visible.length + ' of ' + cases.length;
  $('list').replaceChildren();
  const current = visible.includes(active) ? active : visible[0];
  for (const c of visible) {
    const button = add($('list'),'button','');
    button.setAttribute('aria-pressed',c === current);
    add(button,'b',c.label);
    const line = add(button,'span','','bar');
    add(line,'span',c.direction,c.direction);
    if (c.delta !== null) add(line,'span','Δ ' + c.delta,'muted');
    button.onclick = () => {
      for (const item of $('list').children) item.setAttribute('aria-pressed',item === button);
      show(c);
    };
  }
  show(current);
}

function svg(tag, attrs, text='') {
  const el = document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  el.textContent = text;
  plot.append(el);
  return el;
}
function scale(values, start, end, log) {
  const convert = log ? Math.log10 : Number;
  let lo = Infinity, hi = -Infinity;
  for (const v of values) {
    const n = convert(v);
    lo = Math.min(lo,n);
    hi = Math.max(hi,n);
  }
  const span = hi-lo;
  if (!Number.isFinite(span)) return null;
  // Do not collapse distinct exact integer values onto one browser number.
  const seen = new Map();
  for (const value of values) {
    const n = convert(value);
    if (seen.has(n) && seen.get(n) !== value && /^-?\d+$/.test(value) && /^-?\d+$/.test(seen.get(n))) return null;
    seen.set(n,value);
  }
  const at = v => start + (span ? (convert(v)-lo)/span : 0.5)*(end-start);
  const ticks = [];
  if (!span) ticks.push(values[0]);
  else if (log && span >= 2) {
    for (let e = Math.ceil(lo); e <= hi; e += Math.ceil(span/6)) ticks.push(10**e);
  } else if (!log && span >= 1e-300) {
    const base = 10**Math.floor(Math.log10(span/5));
    const step = [1,2,5,10].find(n => n*base >= span/5)*base;
    const first = Math.ceil(lo/step)*step;
    for (let i=0; i<=6 && first+i*step<=hi; i++) ticks.push(first+i*step);
  } else {
    for (let i=0;i<=4;i++) {
      const n = lo + span*(i/4);
      ticks.push(log ? 10**n : n);
    }
  }
  return ticks.every(v => Number.isFinite(at(v))) ? {at,ticks} : null;
}

function draw() {
  if (!active) return;
  plot.style.display = '';
  if (!plot.clientWidth) return;
  plot.replaceChildren();
  const shown = all(active).filter(p => !p.excluded);
  const w = plot.clientWidth, h = plot.clientHeight;
  const right = w-24, top = 18, bottom = h-32;
  const xs = shown.map(p => p.cost), ys = shown.map(p => p.quality);
  (target ? ys : xs).push(bound);
  const y = scale(ys,bottom,top,$('log').checked);
  const labels = (y?.ticks ?? []).map(v => svg('text',{'text-anchor':'end'},tick(v)));
  const left = Math.max(32,...labels.map(label => label.getComputedTextLength()+12));
  const x = scale(xs,left,right,false);
  if (!shown.length || !x || !y) {
    $('note').textContent = shown.length ? 'Outside chart precision or range. See exact values below.' : 'All observations excluded.';
    plot.style.display = 'none';
    return;
  }
  $('note').textContent = 'Rings mark selected observations. Lines follow ' + r.progress +
    ' order. Select a point or ' + indexName.toLowerCase() + ' to inspect its fields.' +
    ($('log').disabled ? ' Log scale requires positive quality values and a positive target when present.' : '') +
    (shown.length < all(active).length ? ' Excluded rows appear only in the table.' : '');
  function tick(value) {
    const n = Number(value);
    return n && (Math.abs(n) <= 0.001 || Math.abs(n) >= 1e5)
      ? Number(n.toPrecision(3)).toExponential().replace('e+','e')
      : String(Number(n.toPrecision(4)));
  }
  for (const [i,v] of y.ticks.entries()) {
    const py = y.at(v);
    svg('line',{x1:left,x2:right,y1:py,y2:py,class:'grid'});
    labels[i].setAttribute('x',left-10);
    labels[i].setAttribute('y',py+4);
  }
  let lastRight = 0;
  for (const v of x.ticks) {
    const px = x.at(v);
    svg('line',{x1:px,x2:px,y1:top,y2:bottom,class:'grid'});
    const label = svg('text',{x:px,y:bottom+22,'text-anchor':'middle'},tick(v));
    const width = label.getComputedTextLength();
    const center = Math.min(px,w-width/2-2);
    if (center-width/2 < lastRight) label.remove();
    else {
      label.setAttribute('x',center);
      lastRight = center+width/2+8;
    }
  }
  const limit = target ? y.at(bound) : x.at(bound);
  svg('line',target ? {x1:left,x2:right,y1:limit,y2:limit,class:'bound'}
                    : {x1:limit,x2:limit,y1:top,y2:bottom,class:'bound'});
  for (const role of roles) {
    const points = active[role].filter(p => !p.excluded).map(p => ({p,x:x.at(p.cost),y:y.at(p.quality)}));
    const color = role === 'baseline' ? 'var(--a)' : 'var(--b)';
    svg('polyline',{points:points.map(q => q.x+','+q.y).join(' '),fill:'none',stroke:color,'stroke-width':2.4});
    for (const {p,x,y} of points) {
      if (p.selected) svg('circle',{cx:x,cy:y,r:10,fill:'var(--panel)',stroke:color,'stroke-width':2});
      const title = [role,r[role],indexName+' '+p.index,r.cost+' '+p.cost,r.quality+' '+p.quality,
                     r.progress+' '+p.progress,p.selected ? 'selected' : ''].join(' ');
      const node = svg('path',{d:role === 'baseline' ? 'M-6 0a6 6 0 1 0 12 0a6 6 0 1 0 -12 0' : 'M0 -8L8 0L0 8L-8 0Z',
        transform:'translate('+x+' '+y+')',fill:color,stroke:'var(--panel)','stroke-width':1.5,
        class:'point',role:'button',tabindex:0,'aria-label':title});
      const tooltip = document.createElementNS(plot.namespaceURI,'title');
      tooltip.textContent = title;
      node.append(tooltip);
      node.onclick = () => inspect(p,node);
      node.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); inspect(p,node); }
      };
    }
  }
}
if (cases.length) {
  $('workspace').hidden = false;
  $('x').textContent = 'Cost · ' + column('cost');
  $('y').textContent = 'Quality · ' + column('quality');
  plot.setAttribute('aria-label',column('quality') + ' versus ' + column('cost'));
  $('hint').textContent = 'Progress · ' + column('progress');
  for (const heading of [r.method,r.progress,r.cost,r.quality,'Status','Source']) add($('columns'),'th',heading);
  $('filter').onchange = filter;
  $('reset').onclick = () => {
    $('filter').value = '';
    filter();
    $('filter').focus();
  };
  $('log').onchange = draw;
  window.addEventListener('resize',draw);
  filter();
}
"""
HEAD = HEAD.replace("SCRIPT_HASH", b64encode(sha256(SCRIPT.encode()).digest()).decode())
TAIL = "</script>\n<script>" + SCRIPT + "</script></body></html>\n"
