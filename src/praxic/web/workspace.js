'use strict';

async function workspaceView() {
  const routes = {workflow:'experiment', module:'modules', study:'study', 'queue-plan':'queue',
    'queue-status':'queue', run:'review'};
  let scan, chosen;
  $('main').innerHTML = `<div class="bar"><div><h1>Workspace</h1><span id="wsSummary">Scanning…</span></div>
    <div class="actions"><button id="wsDetails">Scan details</button><button id="wsRefresh">Refresh</button>
    <button id="wsRestore">Restore project</button></div></div>
    <div class="grid"><div><section>
    <div class="fields"><label>Find a document<input type="search" id="wsSearch" placeholder="Name, type or path"></label>
    <label>Document type<select id="wsKind"></select></label></div>
    <div class="scroll"><table><thead><tr><th>Name</th><th>Type</th><th>Path</th></tr></thead>
    <tbody id="wsList"></tbody></table></div></section><div id="wsResult"></div></div>
    <aside id="wsSelection"></aside></div>`;
  const list = $('wsList'), result = $('wsResult'), inspector = $('wsSelection');
  const limits = {max_files:1000, max_depth:8};
  const call = (action, data = {}) => api('workspace-'+action, {...limits, item:chosen, ...data});
  const matching = kind => scan.items.filter(d => d.kind === kind);
  const byPath = path => scan.items.find(d => d.path === path);
  const show = html => {
    result.innerHTML = '<section>'+html+'</section>';
    result.scrollIntoView({block:'nearest'});
  };
  const button = (id, label) => `<button id="ws${id}">${esc(label)}</button>`;
  const picker = (id, label, docs, active = '') => `<label>${label}<select id="ws${id}">
    ${options(['', ...docs.map(d => d.path)],active)}</select></label>`;
  const get = id => byPath($('ws'+id).value);
  const input = (id, label, value) => `<label>${esc(label)}<input id="ws${id}" value="${esc(value)}"></label>`;
  async function refresh() {
    const next = await call('scan');
    if (!list.isConnected) return;
    scan = next;
    $('wsSummary').textContent = `${scan.items.length} documents · ${scan.scanned} JSON files scanned · ${scan.skipped_count} skipped` +
      (scan.truncated ? ' · partial scan' : '') + (scan.diagnostics.length ? ' · check scan details' : '');
    $('wsKind').innerHTML = options(['All types', ...new Set(scan.items.map(d => d.kind).sort())], $('wsKind').value);
    chosen = byPath(chosen?.path) || matching('workflow')[0];
    filter();
  }
  function filter() {
    const query = $('wsSearch').value.toLowerCase(), kind = $('wsKind').value;
    const items = scan.items.filter(d => (kind === 'All types' || d.kind === kind) &&
      [d.title, d.kind, d.path].join(' ').toLowerCase().includes(query));
    list.innerHTML = items.map(d => `<tr tabindex="0"><td>${esc(d.title)}</td><td>${esc(d.kind)}</td>
      <td>${esc(d.path)}</td></tr>`).join('') || '<tr><td colspan="3">No matching documents.</td></tr>';
    items.forEach((d,i) => {
      const row = list.rows[i];
      row.dataset.path = d.path;
      row.onclick = () => select(d);
      row.onkeydown = e => { if (e.key === 'Enter') select(d); };
    });
    select(items.includes(chosen) ? chosen : items[0]);
  }
  function reveal(path) {
    chosen = byPath(path);
    $('wsSearch').value = '';
    $('wsKind').value = 'All types';
    filter();
    list.querySelector('.selected')?.scrollIntoView({block:'nearest'});
  }
  function select(d) {
    chosen = d;
    result.replaceChildren();
    for (const row of list.rows) row.classList.toggle('selected', !!d && row.dataset.path === d.path);
    if (!d) { inspector.textContent = 'Select a document to inspect it.'; return; }
    const route = routes[d.kind];
    const sources = scan.items.filter(s => (s.kind === 'run' && s.sha256 === d.report_sha256) ||
      (s.kind === 'table-provenance' && s.sha256 === d.table_provenance_sha256));
    const evidence = ['figure-provenance','table-provenance','citation'].includes(d.kind);
    const compare = ['workflow','impact-snapshot'].includes(d.kind) || (d.kind === 'run' && d.snapshot_id);
    inspector.innerHTML = `<h3>${esc(d.kind)}</h3><h2>${esc(d.title)}</h2><pre>${esc(d.path)}</pre>
      <div class="actions">${route ? button('Open','Open') : ''}${button('JSON','View JSON')}
      ${compare ? button('Changes','Check changes') : ''}
      ${d.kind === 'workflow' ? button('Share','Share project') : ''}
      ${evidence ? button('Check','Check '+d.kind.split('-')[0]) : ''}
      ${sources.map((s,i) => button('Source'+i,'Show source '+(s.kind === 'run'?'run':'table'))).join('')}</div>
      ${pairs({...d.summary, 'SHA-256':d.sha256})}`;
    if (route) bind('wsOpen', async () => { await call('read'); await openDocument(route,d.path); });
    bind('wsJSON', async () => {
      const data = await call('read');
      $('title').textContent = d.path + (data.truncated ? ' (truncated)' : '');
      $('details').textContent = data.text;
      $('modal').showModal();
    });
    if (compare) bind('wsChanges', () => changes(d));
    if (d.kind === 'workflow') bind('wsShare', () => share(d));
    if (evidence) bind('wsCheck', async () => {
      const data = await call('check');
      if (chosen !== d) return;
      const record = data.record;
      show(`<h2>Evidence check · ${esc(data.result.status)}</h2>${pairs(data.sources)}
        ${record ? '<p>Matches the saved source. Scientific validity still requires review.</p>' : ''}
        ${record?.points ? `<h2>${esc(record.figure.title)}</h2>
          <svg id="wsPlot" width="100%" tabindex="0" role="group" fill="#c6d6e0" font-size="13"
            aria-label="Verified figure. Select with arrow keys and press Enter to inspect a branch."></svg>
          <p>Click a point again to cycle overlaps. Use arrow keys to select and Enter to inspect.</p>
          <div class="bar"><em id="wsPoint" aria-live="polite"></em>${button('PointBranch','Open branch')}</div>
          ${record.figure.notes.map(note=>'<p>'+esc(note)+'</p>').join('')}` : ''}
        ${record ? '<details><summary>Verification details</summary><pre>'+esc(json(data.result))+'</pre></details>' :
          '<pre>'+esc(json(data.result))+'</pre>'}${record ? button('Verified','Inspect verified values') : ''}`);
      if (record) {
        bind('wsVerified', () => inspect(d.title, record.points || record.rows || record));
        const values = record.points || record.rows || [record];
        const headings = record.points ? ['X','Y'] : record.table?.columns || [record.output.join(' / ')];
        const cell = c => esc(c.value ?? c.content_id ?? c.text);
        result.querySelector('section').insertAdjacentHTML('beforeend', `<h3>Open a source branch</h3>
          <div class="scroll"><table><thead><tr><th>Branch</th>${headings.map(k=>'<th>'+esc(k)+'</th>').join('')}</tr></thead>
          <tbody>${values.map((row,i) => {
            const cells = row.cells || (row.x ? [row.x,row.y] : [row.result]);
            return '<tr><td>'+button('Branch'+i,row.branch)+'</td>'+cells.map(c=>'<td>'+cell(c)+'</td>').join('')+'</tr>';
          }).join('')}</tbody></table></div>`);
        const run = byPath(data.sources.run);
        values.forEach((row,i) => bind('wsBranch'+i, async () =>
          inspect('Branch '+row.branch,await call('branch',{item:run, branch:row.branch}))));
        if (record.points) {
          figurePlot(record);
          $('wsPlot').scrollIntoView({block:'center'});
        }
      }
    });
    sources.forEach((s,i) => bind('wsSource'+i, () => reveal(s.path)));
  }
  function figurePlot(record) {
    // Draw only from verified data. Never load the project's SVG into the document.
    const {figure, points, coincident} = record;
    const {left, top, right, bottom} = figure.plot_area;
    const {x, y} = figure.axes;
    const axis = a => a.label + (a.unit ? ' ('+a.unit+')' : '') + (a.scale==='linear' ? '' : ' · '+a.scale);
    const label = p => `Branch ${p.branch} · ${figure.series[p.series].label} · ${x.column} = ${p.x.text} · ${y.column} = ${p.y.text}`;
    const plot = $('wsPlot');
    const height = Math.max(bottom+70, top+figure.series.length*23+28);
    plot.setAttribute('viewBox',`0 ${top-24} ${figure.width} ${height-top+24}`);
    function draw(tag, attrs, text, parent=plot) {
      const node = document.createElementNS('http://www.w3.org/2000/svg',tag);
      for (const [k,v] of entries(attrs)) node.setAttribute(k,v);
      if (text !== undefined) node.textContent = text;
      parent.append(node);
      return node;
    }
    const grid = '#34464f';
    for (const tick of x.ticks) {
      draw('line',{x1:tick.position,y1:top,x2:tick.position,y2:bottom,stroke:grid});
      draw('text',{x:tick.position,y:bottom+23,'text-anchor':'middle'},tick.label);
    }
    for (const tick of y.ticks) {
      draw('line',{x1:left,y1:tick.position,x2:right,y2:tick.position,stroke:grid});
      draw('text',{x:left-10,y:tick.position+4,'text-anchor':'end'},tick.label);
    }
    draw('text',{x:(left+right)/2,y:bottom+51,'text-anchor':'middle'},axis(x));
    draw('text',{transform:`translate(18 ${(top+bottom)/2}) rotate(-90)`,'text-anchor':'middle'},axis(y));
    for (const series of figure.series) {
      const cy = top+14+series.series*23;
      draw('circle',{cx:right+26,cy,r:5,fill:series.color});
      const legend = draw('text',{x:right+40,y:cy+4},series.label.length>27 ? series.label.slice(0,26)+'…' : series.label);
      draw('title',{},series.label,legend);
      if (figure.style === 'line') {
        const coords = series.points.map(i=>points[i].position).sort((a,b)=>a.x-b.x);
        draw('polyline',{points:coords.map(c=>c.x+','+c.y).join(' '),fill:'none',
          stroke:series.color,'stroke-width':2,'stroke-dasharray':series.dash || 'none'});
      }
    }
    let active = -1;
    const ring = draw('circle',{r:11,stroke:'#e8fff9','stroke-width':2,fill:'none','pointer-events':'none'});
    function pick(i) {
      if (active >= 0) $('wsBranch'+active).closest('tr').classList.remove('selected');
      active = (i+points.length)%points.length;
      const p = points[active];
      $('wsBranch'+active).closest('tr').classList.add('selected');
      ring.setAttribute('cx',p.position.x);
      ring.setAttribute('cy',p.position.y);
      $('wsPoint').textContent = label(p);
    }
    points.forEach((p,i) => {
      const dot = draw('circle',{cx:p.position.x,cy:p.position.y,r:7,fill:figure.series[p.series].color,
        'data-point':i,stroke:'#101518',cursor:'pointer'});
      draw('title',{},label(p),dot);
      dot.onclick = () => {
        plot.focus({preventScroll:true});
        const group = coincident.find(g => g.includes(i)) || [i];
        pick(group[(group.indexOf(active)+1)%group.length]);
      };
    });
    plot.onkeydown = e => {
      if (e.key.startsWith('Arrow')) {
        e.preventDefault();
        pick(active + (['ArrowLeft','ArrowUp'].includes(e.key) ? -1 : 1));
      } else if (e.key === 'Enter') $('wsBranch'+active).click();
    };
    bind('wsPointBranch', () => $('wsBranch'+active).click());
    pick(0);
  }
  function changes(d) {
    const workflows = matching('workflow');
    const snapshots = matching('impact-snapshot').filter(s => d.kind !== 'run' || s.snapshot_id === d.snapshot_id);
    if (!workflows.length || !snapshots.length) {
      show('<p>Scan a workspace containing the workflow and its saved snapshot. Record one with praxic workflow run --record-impact.</p>');
      return;
    }
    const initial = docs => docs.includes(d) ? d.path : docs.length === 1 ? docs[0].path : '';
    show(`<h2>Check changes</h2>${picker('Workflow','Workflow',workflows,initial(workflows))}
      ${picker('Snapshot','Saved snapshot',snapshots,initial(snapshots))}${button('Compare','Compare')}`);
    bind('wsCompare', async () => {
      const workflow = get('Workflow'), snapshot = get('Snapshot');
      if (!workflow || !snapshot) throw Error('Choose a workflow and a snapshot.');
      const data = await call('compare',{workflow,snapshot});
      if (chosen !== d) return;
      const {review} = data.workspace;
      show(`<h2>${data.changed ? 'Potential impact' : 'No declared changes'}</h2>
        <p>${esc(workflow.path)} · ${esc(snapshot.path)}</p>${pairs(data.affected)}
        <h3>${review.length} items to review</h3>${review.map((r,i) =>
          `<article>${button('Affected'+i,r.description[1])} ${esc(r.description[2])}</article>`).join('')}
        ${button('Impact','Changes and warnings')}`);
      bind('wsImpact', () => inspect('Changes and warnings',data));
      review.forEach((r,i) => bind('wsAffected'+i, () => reveal(r.path)));
    });
  }
  function inventory(index) {
    return `<div class="scroll"><table><thead><tr><th>File</th><th>Bytes</th><th>Included</th></tr></thead>
      <tbody>${index.files.map(f => `<tr><td>${esc(f.path)}</td><td>${esc(f.size)}</td><td>${f.included?'Yes':'Hash only'}</td></tr>`).join('')}
      </tbody></table></div>${button('Hashes','View file hashes')}`;
  }
  function share(d) {
    show(`<h2>Share project</h2><p>Choose optional documents. Check permissions before including data.</p>
      ${picker('Protocol','Review protocol',matching('review-protocol'))}
      ${picker('Settings','Project settings',matching('config'))}${picker('Preset','Preset',matching('preset'))}
      <label><input id="wsInclude" type="checkbox"> Include raw inputs</label>${button('Preview','Preview inventory')}`);
    bind('wsPreview', async () => {
      const params = {include_inputs:$('wsInclude').checked, protocol:get('Protocol'),
        settings:get('Settings'), preset:get('Preset')};
      const expected = await call('preview',params);
      if (chosen !== d) return;
      show(`<h2>Review inventory</h2>${inventory(expected)}
        ${input('Archive','New archive in this workspace','project.praxic')}${button('Pack','Create archive')}`);
      bind('wsHashes', () => inspect('Project inventory',expected));
      bind('wsPack', async () => {
        const archive = $('wsArchive').value;
        await call('pack',{...params, archive, expected});
        show(`<h2>Archive created</h2><pre>${esc(archive)}</pre>`);
      });
    });
  }
  function restore() {
    show(`<h2>Restore project</h2>${input('Archive','Archive in this workspace','project.praxic')}
      ${button('Inspect','Inspect archive')}`);
    bind('wsInspect', async () => {
      const archive = $('wsArchive').value;
      const expected = await call('inspect',{archive});
      const missing = expected.files.filter(f => !f.included);
      show(`<h2>${esc(archive)}</h2><p>Integrity verified. Check the publisher and read the code before running.</p>
        ${inventory(expected)}${missing.map((f,i)=>input('Input'+i,'Local input · '+f.input, f.path)).join('')}
        ${input('Destination','New folder in this workspace','project-copy')}${button('Extract','Restore to folder')}`);
      bind('wsHashes', () => inspect('Project inventory',expected));
      bind('wsExtract', async () => {
        const destination = $('wsDestination').value;
        const inputs = Object.fromEntries(missing.map((f,i)=>[f.input,$('wsInput'+i).value]));
        await call('restore',{archive, expected, destination, inputs});
        await refresh();
        reveal(destination+'/workflow.json');
        status('Restored '+destination);
      });
    });
  }
  await refresh();
  if (!list.isConnected) return;
  $('wsSearch').oninput = filter;
  $('wsKind').onchange = filter;
  bind('wsRefresh', refresh);
  bind('wsRestore', restore);
  bind('wsDetails', () => {
    const {items, ...details} = scan;
    show(`<h2>Scan details</h2><div class="fields">${input('Limit','Maximum JSON files',limits.max_files)}
      ${input('Depth','Maximum depth',limits.max_depth)}${button('Rescan','Rescan')}</div>
      <div class="scroll"><pre>${esc(json(details))}</pre></div>`);
    bind('wsRescan', async () => {
      limits.max_files = Number($('wsLimit').value);
      limits.max_depth = Number($('wsDepth').value);
      await refresh();
    });
  });
}
