'use strict';
const $ = id => document.getElementById(id);
const token = location.hash.slice(1) || sessionStorage.getItem('session');
sessionStorage.setItem('session', token);
history.replaceState(null, '', '/');
let project, tab, selected, report, rows = [], metric, search = '', branch = 0, dirty = false;
const entries = obj => Object.entries(obj || {});
const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[c]);
const json = value => JSON.stringify(value, null, 2);
const options = (values, active) => values.map(v =>
  `<option ${v === active ? 'selected' : ''}>${esc(v)}</option>`).join('');
const pairs = obj => '<dl>' + entries(obj).map(([k,v]) =>
  `<dt>${esc(k)}</dt><dd>${esc(typeof v === 'object' ? json(v) : v)}</dd>`).join('') + '</dl>';
function status(text = '', error = false) {
  $('notice').hidden = !text;
  $('notice').textContent = text;
  $('notice').className = error ? 'error' : '';
}
let directory = '', runningDirectory = '', workflowFile = '', runningFile = '';
async function api(action, body = {}) {
  const res = await fetch('/api/' + action, {method:'POST',
    headers:{'X-Praxic':token, 'Content-Type':'application/json'},
    body:JSON.stringify({_directory:directory, _workflow:workflowFile, revision:project?.revision, ...body})});
  const data = await res.json();
  if (!res.ok) throw Error(data.error);
  return data;
}
function bind(id, fn) {
  $(id).onclick = async event => {
    try { await fn(event); } catch (e) { status(e.message, true); }
  };
}
function inspect(title, data) {
  $('title').textContent = title;
  $('details').textContent = json(data);
  $('modal').showModal();
}
function applyProject(data) {
  project = data;
  document.title = data.project + ' · Praxic Studio';
  $('name').textContent = data.project;
  $('runtime').textContent = data.python.split('/').slice(-3).join('/');
  $('runtime').title = data.python;
}
async function openDocument(name, path) {
  if (dirty && !confirm('Discard unsaved changes?')) return;
  dirty = false;
  const parts = path.split('/');
  const file = parts.pop();
  if (name === 'experiment' || name === 'review') {
    const run = name === 'review' ? parts.pop() : '';
    const folder = run && ['runs','results'].includes(parts.at(-1)) ? parts.pop() : '';
    const next = parts.join('/');
    const filename = name === 'experiment' && file !== 'workflow.json' ? file : '';
    const state = await api('state', {_directory:next, _workflow:filename});
    workflowFile = filename;
    directory = next;
    applyProject(state);
    if (run) report = [folder,run].filter(Boolean).join('/');
    selected = null;
    resetHistory();
  } else {
    project.monitor = name === 'queue' && file === 'status.json';
    project.target = name === 'modules' || project.monitor ? parts.join('/') || '.' : path;
    project.create = false;
  }
  return openTab(name, true);
}
async function openTab(name, preserveTarget=false) {
  if (dirty && !confirm('Discard unsaved changes?')) return;
  if (draftChanged && tab === 'experiment') {
    applyProject(await api('state'));
    resetHistory();
  }
  if (name === 'workspace' && (directory || workflowFile)) {
    applyProject(await api('state', {_directory:'',_workflow:''}));
    directory = workflowFile = '';
    selected = null;
    resetHistory();
  }
  if (!preserveTarget && name !== project.view) {
    project.target = '';
    project.create = project.monitor = false;
  }
  project.view = name;
  dirty = false;
  tab = name;
  status(project.warning);
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('active', b.id === tab));
  if (tab === 'settings') await settingsView();
  if (tab === 'modules') { mod = null; await modulesView(); }
  if (tab === 'queue') await queueView();
  if (tab === 'workspace') {
    await workspaceView();
    if ($('wsRestore')) {
      $('wsRestore').insertAdjacentHTML('beforebegin','<button id="library">Starter library</button>');
      bind('library',starterLibrary);
    }
  }
  if (tab === 'study') await studyView();
  if (tab === 'experiment') experiment();
  if (tab === 'cluster') cluster();
  if (tab === 'review') {
    project.reports = (await api('state')).reports;
    await review();
  }
}
window.onbeforeunload = e => { if (dirty) { e.preventDefault(); e.returnValue = true; } };
function workflowGraph(inputs, nodes) {
  const edges = nodes.flatMap(([to, node]) => entries(node.inputs).flatMap(([port, value]) =>
    [value].flat().map(ref => ({from: ref.startsWith('inputs.') ? ref : ref.split('.')[0], to, port, ref}))));
  const levels = new Map(inputs.map(([key]) => ['inputs.'+key, 0]));
  const parents = new Map(nodes.map(([name]) => [name, []]));
  for (const edge of edges) parents.get(edge.to).push(edge.from);
  // A file can declare a consumer before its producer.
  while (parents.size) {
    const before = parents.size;
    for (const [name, deps] of parents) {
      if (!deps.every(key => levels.has(key))) continue;
      levels.set(name, Math.max(-1, ...deps.map(key => levels.get(key))) + 1);
      parents.delete(name);
    }
    if (parents.size === before) throw Error('Cannot resolve workflow connections.');
  }
  const columns = [];
  const marked = new Set(picking ? pathNames() : [selected]);
  const pair = project.workflow.comparison;
  for (const [name, level] of levels) {
    const input = name.startsWith('inputs.');
    const note = input ? project.workflow.inputs[name.slice(7)].path :
      project.modules?.[name]?.label || project.workflow.nodes[name].module;
    const side = pair?.paths.findIndex(p=>p.stages.includes(name) || p.check===name) ?? -1;
    const label = input ? 'Input' : pair?.paths[side]?.check === name ? 'Check' :
      project.modules?.[name]?.operation || 'Stage';
    (columns[level] ??= []).push(`<button class="node ${marked.has(name) ? 'selected' : ''}"
      data-key="${esc(name)}" title="${esc(name+' · '+note)}" aria-pressed="${marked.has(name)}">
      <small>${side<0?'':(side?'B':'A')+' · '}${esc(label)}</small><div>${esc(name)}</div><span>${esc(note)}</span></button>`);
  }
  const graph = $('graph');
  graph.innerHTML = '<div class="levels">' + columns.map(cards =>
    '<div class="stack">'+cards.join('')+'</div>').join('') + '</div>';
  const origin = graph.getBoundingClientRect();
  const boxes = new Map([...graph.querySelectorAll('.node')].map(button =>
    [button.dataset.key, button.getBoundingClientRect()]));
  const incoming = new Map(), offsets = new Map();
  for (const {to} of edges) incoming.set(to, (incoming.get(to) || 0) + 1);
  let lanes = 0;
  const wires = edges.map(({from, to, port, ref}) => {
    const a = boxes.get(from), b = boxes.get(to);
    const index = offsets.get(to) || 0;
    offsets.set(to, index+1);
    const x = a.right-origin.left, y = a.top-origin.top+a.height/2;
    const end = b.left-origin.left, dest = b.top-origin.top+b.height*(index+1)/(incoming.get(to)+1);
    const mid = (x+end)/2;
    let path = `M${x} ${y} C${mid} ${y} ${mid} ${dest} ${end} ${dest}`;
    // Route wires that skip a column below it, clear of intervening modules.
    if (levels.get(to) > levels.get(from)+1) {
      const lane = origin.height+18+lanes++*9;
      path = `M${x} ${y} C${x+48} ${y} ${x+8} ${lane} ${x+56} ${lane} H${end-56}
        C${end-8} ${lane} ${end-48} ${dest} ${end} ${dest}`;
    }
    return `<g class="${marked.has(from) || marked.has(to) ? 'linked' : ''}">
      <title>${esc(ref+' → '+to+'.'+port)}</title><path d="${path}"/>
      <circle cx="${x}" cy="${y}" r="4"/><circle cx="${end}" cy="${dest}" r="4"/></g>`;
  });
  const height = origin.height + (lanes ? 18 + lanes*9 : 0);
  graph.insertAdjacentHTML('beforeend', `<svg width="${origin.width}" height="${height}" aria-hidden="true">${wires.join('')}</svg>`);
  if (lanes) graph.insertAdjacentHTML('beforeend', `<svg class="lane-space" width="1" height="${height-origin.height}" aria-hidden="true"></svg>`);
}

function experiment() {
  fieldChanged = false;
  const w = project.workflow;
  if (!w) {
    $('main').innerHTML = `<h1>Experiment</h1><section class="start-graph">
      <h2>Bring a working method into this project</h2>
      <p>Start with a command, Python function or C++ library in the project folder. Review its inputs, settings and results before adding a stage.</p>
      <div class="actions"><button id="importFirst" class="primary">Import method</button>
      <button id="blankFlow">Start blank workflow</button></div></section>
      ${project.scripts.length ? '<section><h2>Python scripts</h2><p>Run these with the project’s own tools. Open Review to inspect saved results.</p>'+
        project.scripts.map(s => '<pre>experiments/' + esc(s) + '</pre>').join('')+'</section>':''}`;
    bind('blankFlow', () => { project.workflow = {praxic_workflow:1,nodes:{}}; experiment(); });
    bind('importFirst', importMethod);
    return;
  }
  const nodes = entries(w.nodes), inputs = entries(w.inputs);
  const items = [...inputs.map(([k,v]) => ['inputs.'+k,v]), ...nodes];
  if (!items.some(([k]) => k === selected)) selected = nodes[0]?.[0] || items[0]?.[0];
  const count = Object.values(w.sweeps || {}).reduce((n,a) => n*a.length,1);
  const module = project.modules?.[selected];
  const position = $('graph')?.parentElement.scrollLeft || 0;
  const launch = ['runName','cores','budget'].map(id=>[id,$(id)?.value || '']);
  $('main').innerHTML = `<div class="bar graph-heading"><div><h1>Workflow</h1>
    <span>${inputs.length} ${inputs.length===1?'input':'inputs'} · ${nodes.length} ${nodes.length===1?'stage':'stages'} · ${count} ${count===1?'branch':'branches'}</span></div>
    <div class="actions"><button id="publish">Save graph</button><button id="plan">Plan</button>
    <button class="primary" id="run">▶ &nbsp; Run locally</button></div></div>
    <div class="grid"><div>
    <section class="flow"><div id="graph"></div></section>
    ${w.comparison ? ruleSummary(w.comparison) : ''}
    <section class="connections"><h2>Connections</h2><div class="scroll"><table><thead><tr><th>Source</th><th>Destination</th></tr></thead><tbody>
    ${nodes.flatMap(([k,v]) => entries(v.inputs).map(([port,src]) =>
      `<tr><td>${esc(src)}</td><td>→ &nbsp; ${esc(k+'.'+port)}</td></tr>`)).join('')}</tbody></table></div></section>
    </div><aside class="stage-inspector">
    ${picking ? '<h3>Selection</h3><h2>'+pathNames().length+' stages</h2><p>Click stages to add or remove them. Include conversions in the path.</p>' :
      selected ? '<h3>'+(module?'Stage':'Input')+'</h3><h2>'+esc(selected)+'</h2>' : '<h2>Build your workflow</h2><p>Import a method or add an existing module to start.</p>'}
    ${module && !picking ? '<p>'+esc(module.description)+'</p><small class="implementation">Implementation · '+esc(w.nodes[selected].module)+'</small>' : ''}
    ${selected && !module && !picking ? pairs(w.inputs[selected.slice(7)]) : ''}
    <div id="nodeSettings"></div>
    <div class="stage-actions"></div></aside></div>
    <details id="runOptions"><summary>Run options and advanced editing</summary><div class="actions">
    <label>Run folder<input id="runName" placeholder="Auto"></label>
    <label>Cores<input id="cores" type="number" min="1" placeholder="Auto"></label>
    <label>New stages<input id="budget" type="number" min="0" placeholder="Default"></label>
    <button id="source">Edit JSON</button><button id="outputs">Results & labels</button>
    <button id="approval">Prepare agent job</button></div></details>`;
  for (const [id,value] of launch) $(id).value=value;
  if (launch.some(([,v])=>v)) $('runOptions').open=true;
  workflowTools();
  workflowGraph(inputs, nodes);
  $('graph').parentElement.scrollLeft = position;
  document.querySelectorAll('.node').forEach(b=>b.onclick=e=>chooseStage(b.dataset.key,e.shiftKey));
  if (module && !picking) stageInspector(w,module);
  if (w.comparison) bind('editRule', editRule);
  bind('source', () => {
    if (fieldChanged) throw Error('Save settings before opening the source.');
    $('main').innerHTML = '<div class="bar"><h1>workflow.json</h1><div class="actions"><button id="cancel">Cancel</button><button class="primary" id="save">Validate and save</button></div></div><textarea aria-label="Workflow JSON" id="editor" spellcheck="false"></textarea>';
    $('editor').value = json(w);
    $('editor').oninput = () => dirty = true;
    bind('cancel', () => openTab('experiment'));
    bind('save', () => save(JSON.parse($('editor').value)));
  });
  bind('plan', async () => {
    if (fieldChanged) throw Error('Apply your settings before planning.');
    if (draftChanged) inspect('Draft plan', await api('flow-plan',{workflow:w}));
    else await execute('plan');
  });
  bind('run', () => execute('run'));
}
async function save(workflow) {
  const previous = project.workflow;
  applyProject(await api('save',{workflow}));
  if (previous && json(previous)!==json(workflow)) remember(previous);
  draftChanged = false;
  dirty = false; experiment(); status('Workflow validated and saved.');
}
async function execute(action, args = {}) {
  if (dirty) throw Error('Save your changes first.');
  const root = directory;
  if (action === 'run') {
    const plan = await api('plan');
    const limit = $('budget')?.value;
    const out = $('runName')?.value.trim();
    if (out) args.out = out;
    const cores = $('cores')?.value;
    if (limit) args['max-new-stage-executions'] = limit;
    if (cores) args.cores = cores;
    args['expect-settings'] = plan.settings_sha256;
    args['expect-snapshot'] ??= plan.snapshot_id;
    if (directory !== root || tab !== 'experiment' && tab !== 'review') return;
    if (!confirm('Execute trusted code in '+project.project+'?\n'+plan.order.join(' → ')+
      '\n'+(args.select ? 'One selected point' : plan.branches+(plan.branches===1?' branch':' branches'))+
      ' · '+(cores || plan.cores)+(Number(cores || plan.cores)===1?' core · ':' cores · ')+(limit || 'configured')+' new stage budget')) return;
    runningDirectory = root;
    runningFile = workflowFile;
    $('job').hidden = false;
  }
  status({plan:'Planning…',run:'Running workflow…',render:'Preparing Slurm files…'}[action]);
  let result;
  try { result = await api(action,args); }
  finally { if (action === 'run') $('job').hidden = true; }
  if (root !== directory) return;
  status();
  if (action !== 'run') return inspect(action === 'plan' ? 'Execution plan' : 'Slurm files prepared · not submitted',result);
  if (dirty || !['experiment','review'].includes(tab)) {
    project.reports = (await api('state')).reports;
    status('Run saved in '+result.out);
    return;
  }
  applyProject(await api('state'));
  report = result.out;
  await openTab('review');
  status(`Saved ${result.branches} ${result.branches===1?'branch':'branches'} in ${result.out} · ${result.cache_hits} cache hits · ${result.cache_misses} misses`);
}
function cluster() {
  $('main').innerHTML = `<h1>Slurm array</h1><section><h2>Prepare a job</h2>
    <p>Render on the shared filesystem where workers will run. Review the generated paths and script before submitting with sbatch.</p>
    <div class="fields">${['cpus','gpus','mem','time','max-concurrent','max-new-stage-executions'].map((k,i) =>
      `<label>${['CPUs','GPUs','Memory','Time','Concurrent tasks','New stages per task'][i]}<input id="${k}" value="${[1,0,'2G','00:20:00',2,Object.keys(project.workflow?.nodes || {}).length][i]}"></label>`).join('')}</div>
    <button id="render" class="primary" ${project.workflow?'':'disabled'}>Render array</button>
    <p>${project.workflow?'':'This requires workflow.json. For Python experiments use praxic slurm render.'}</p></section>`;
  bind('render', () => execute('render',Object.fromEntries([...document.querySelectorAll('input')].map(e=>[e.id,e.value]))));
}
let evidence, cycles = false;
function matchingBranch(check) {
  const keys = String(check.scope).split(' ').map(part => part.split('='));
  if (!keys.every(pair => pair.length === 2)) return;
  const matches = evidence.rows.flatMap((row,i) =>
    keys.every(([k,v]) => Object.hasOwn(row,k) && row[k] === v) ? [i] : []);
  if (matches.length === 1) return matches[0];
}
function showChecks() {
  $('title').textContent = 'Saved checks';
  const checks = evidence.checks.checks;
  $('details').innerHTML = checks.slice().sort((a,b) => Number(a.status==='pass')-Number(b.status==='pass')).map(c=>{
    const i = matchingBranch(c);
    return `<article>${i === undefined ? '' : '<button data-branch="'+i+'">Inspect branch '+esc(evidence.rows[i].branch ?? i)+'</button>'}
      <em>${esc(c.status)}</em> · ${esc(c.name)}<br>${esc(c.scope)}<br>${esc(c.message)}</article>`;
  }).join('');
  $('details').querySelectorAll('button').forEach(button => button.onclick = () => {
    cycles = false; branch = Number(button.dataset.branch); search = '';
    $('modal').close(); renderReview();
  });
  $('modal').showModal();
}
async function review() {
  if (!project.reports.length) {
    $('main').innerHTML = '<h1>Review</h1><section>No saved runs yet. Run a workflow or open a project with saved reports.</section>';
    return;
  }
  if (!project.reports.includes(report)) report = project.reports[0];
  const requested = report;
  const data = await api('report',{name:requested});
  if (tab !== 'review' || requested !== report) return;
  evidence = data;
  cycles = false;
  renderReview();
}
function renderReview() {
  rows = cycles ? evidence.cycles : evidence.rows;
  const checks = evidence.checks?.checks;
  const notices = checks?.filter(c => c.status !== 'pass').length;
  const noun = cycles ? 'cycles' : 'branches';
  const keys = Object.keys(rows[0] || {});
  const numeric = keys.filter(k => rows.some(r => r[k] && Number.isFinite(Number(r[k]))));
  const metrics = [...numeric.filter(k => k.startsWith('res.')), ...numeric.filter(k => !k.startsWith('res.'))];
  if (!metrics.includes(metric)) metric = metrics[0];
  $('main').innerHTML = `<div class="bar"><div><h1>Review</h1><span id="summary"></span></div>
    <div class="fields"><label>Saved run<select id="reports">${options(project.reports,report)}</select></label>
    <label>Metric<select id="metric">${options(metrics,metric)}</select></label>
    <label>Filter ${noun}<input type="search" id="search" placeholder="Search values" value="${esc(search)}"></label></div></div>
    <div id="scorecard" hidden></div><div class="grid"><div><section><div class="bar"><h2 id="measure"></h2><div class="actions">
    ${evidence.cycles ? '<button id="switchRows">'+(cycles?'Branches':'Cycles')+'</button>' : ''}
    ${checks ? '<button id="checks">'+checks.length+' checks · '+notices+' non-pass</button>' : ''}
    </div></div><div id="chart"></div></section>
    <section><div class="scroll" id="table"></div></section></div><aside id="inspector"></aside></div>`;
  if ($('checks')) bind('checks', showChecks);
  if ($('switchRows')) bind('switchRows', () => {
    cycles = !cycles; branch = 0; search = ''; metric = null; renderReview();
  });
  $('reports').onchange = e => {
    report = e.target.value; search = ''; branch = 0; metric = null;
    review().catch(e=>status(e.message,true));
  };
  $('metric').onchange = e => { metric = e.target.value; draw(); };
  $('search').oninput = e => { search = e.target.value; draw(); };
  draw();
}
function draw() {
  const view = rows.map((r,i) => i).filter(i =>
    !search || Object.values(rows[i]).join(' ').toLowerCase().includes(search.toLowerCase()));
  if (!view.includes(branch)) branch = view[0];
  $('summary').textContent = `${view.length} of ${rows.length} ${cycles ? "cycles" : "branches"}${rows[0] && Object.hasOwn(rows[0],"error") ? " · "+view.filter(i=>rows[i].error).length+" with errors" : ""}`;
  $('measure').textContent = metric || 'No numeric observations';
  const points = view.filter(i => rows[i][metric] && Number.isFinite(+rows[i][metric]));
  const values = points.map(i => +rows[i][metric]);
  const low = values.reduce((a,b)=>Math.min(a,b),0), high = values.reduce((a,b)=>Math.max(a,b),0);
  const y = v => 210 - (v-low)/(high-low || 1)*190;
  const width = 790 / points.length;
  const ticks = Array.from({length:5},(_,i)=>low+(high-low || 1)*i/4);
  $('chart').innerHTML = points.length ? `<svg class="chart" viewBox="0 0 900 245" role="img" aria-label="Metric by branch">
    ${ticks.map(v=>`<line x1="90" x2="890" y1="${y(v)}" y2="${y(v)}"/><text x="0" y="${y(v)+4}">${v.toPrecision(3)}</text>`).join('')}
    ${points.map((i,n)=>{
      const x = 95 + width*(n+.5), v = +rows[i][metric], w = Math.min(60,width*.75);
      return `<rect data-row="${i}" x="${x-w/2}" y="${Math.min(y(v),y(0))}" width="${w}" height="${Math.max(1,Math.abs(y(v)-y(0)))}" rx="2"><title>Branch ${esc(rows[i].branch ?? i)} · ${v}</title></rect>
        ${n % Math.ceil(points.length/14) === 0 ? `<text x="${x}" y="234" text-anchor="middle">${esc(cycles ? rows[i].cycle : rows[i].branch ?? i)}</text>` : ''}`;
    }).join('')}</svg>` : '<p>No matching numeric values.</p>';
  const columns = [...new Set(['branch', metric, ...Object.keys(rows[0] || {}).slice(0,6)].filter(k => k && rows[0] && Object.hasOwn(rows[0], k)))];
  $('table').innerHTML = '<table><thead><tr>'+columns.map(k=>'<th>'+esc(k)+'</th>').join('')+
    '</tr></thead><tbody>'+view.map(i=>`<tr tabindex="0" data-row="${i}">`+
      columns.map(k=>'<td>'+esc(rows[i][k])+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
  document.querySelectorAll('[data-row]').forEach(el => {
    el.onclick = () => { branch = +el.dataset.row; highlight(); };
    el.onkeydown = e => { if (e.key === 'Enter') el.click(); };
  });
  highlight();
}
function highlight() {
  document.querySelectorAll('[data-row]').forEach(el =>
    el.classList.toggle(el.tagName === 'rect' ? 'picked' : 'selected', +el.dataset.row === branch));
  const row = rows[branch];
  $('inspector').scrollTop = 0;
  $('inspector').innerHTML = row ? `<h3>Branch inspector</h3><h2>Branch ${esc(row.branch ?? branch)}</h2>
    <em>${esc(metric)} &nbsp; ${esc(row[metric])}</em>${pairs(row)}` : 'No branch selected';
  if (row && !evidence.cycles) reviewTools(row);
  displayScores(row);
}
for (const button of document.querySelectorAll('nav button')) bind(button.id, () => openTab(button.id));
bind('stopRun', () => api('stop', {_directory:runningDirectory,_workflow:runningFile}));
window.addEventListener('DOMContentLoaded', async () => {
  try {
    const data = await api('state');
    applyProject(data);
    await openTab(data.view || (!data.workflow && data.reports.length ? 'review' : 'experiment'), true);
    $('job').hidden = !(await api('running')).running;
  } catch (e) { status(e.message,true); }
});
