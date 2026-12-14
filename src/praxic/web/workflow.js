'use strict';
const past = [], future = [];
let draftChanged = false, fieldChanged = false;
function resetHistory() { clearSelection(); past.length = future.length = 0; draftChanged = false; }
function remember(previous) {
  past.push(structuredClone(previous));
  if (past.length > 50) past.shift();
  future.length = 0;
}
async function stage(workflow, node, from, to) {
  const current = project, before = project.workflow;
  const checked = await api('flow-edit', {workflow});
  if (project !== current || before !== project.workflow || tab !== 'experiment') throw Error('The active graph changed. Try again.');
  clearSelection();
  if (from) {
    to.push(project.workflow);
    from.pop();
  } else remember(before || {praxic_workflow:1,nodes:{}});
  Object.assign(project, checked);
  selected = node;
  draftChanged = dirty = true;
  experiment();
  status('Unsaved workflow. Save the graph before executing it.');
}
function formDialog(title, fields, submit, callback, preview='') {
  const dialog = document.createElement('dialog');
  dialog.id = 'flowDialog';
  dialog.innerHTML = `<form><h2>${esc(title)}</h2>${preview ? '<pre>'+esc(preview)+'</pre>' : ''}
    ${fields.map(([name,label,value='',type='text'])=>`<label>${esc(label)}${type==='json'
      ? '<textarea name="'+name+'">'+esc(json(value))+'</textarea>'
      : type==='select' ? '<select name="'+name+'">'+options(value)+'</select>'
      : '<input name="'+name+'" type="'+type+'" value="'+esc(value)+'">'}</label>`).join('')}
    <p role="alert"></p><div class="actions"><button type="button">Cancel</button>
    <button class="primary">${esc(submit)}</button></div></form>`;
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.querySelector('form').onsubmit = async e => {
    e.preventDefault();
    const button = dialog.querySelector('.primary');
    button.disabled = true;
    try {
      await callback(Object.fromEntries(new FormData(e.target)));
      dialog.close();
    } catch (error) {
      dialog.querySelector('p').textContent = error.message;
      button.disabled = false;
    }
  };
  dialog.showModal();
}
let graphEvents;
function workflowTools() {
  graphEvents?.abort();
  graphEvents = new AbortController();
  const w = project.workflow;
  const names = pathNames(), active = names.length > 0;
  $('main').querySelector('.bar').insertAdjacentHTML('afterend',`<div id="flowTools">
    <button id="importMethod">Import method</button><button id="addInput">+ Input</button>
    <button id="addNode">+ Module</button><button id="insertGroup">+ Composite</button>
    <button id="selectMany" aria-pressed="${picking}">${picking?'Done selecting':'Select stages'}</button>
    <button id="comparePaths" ${active && !w.comparison?'':'disabled'}>Compare paths</button>
    <button id="undo" ${past.length?'':'disabled'}>Undo</button><button id="redo" ${future.length?'':'disabled'}>Redo</button></div>`);
  document.querySelector('.stage-actions').innerHTML = `<div class="actions">
    <button id="properties" ${selected && !picking?'':'hidden'}>${w.nodes[selected]?'Advanced edit':'Edit input'}</button>
    <button id="duplicate" ${active?'':'hidden'}>Duplicate</button>
    <button id="replacePath" ${active?'':'hidden'}>Replace</button>
    <button id="saveGroup" ${active?'':'hidden'}>Save composite</button>
    <button id="removeStages" ${active?'':'hidden'}>Remove</button></div>`;
  bind('importMethod',importMethod);
  bind('selectMany',selectStages);
  bind('insertGroup',insertComposite);
  bind('saveGroup',()=>captureComposite(names));
  bind('duplicate',duplicateStages);
  bind('comparePaths',()=>pathDialog(false));
  bind('replacePath',()=>pathDialog(true));
  bind('removeStages',()=>{
    const next = copy();
    for (const name of names) {
      delete next.nodes[name];
      for (const group of ['artifacts','metrics']) {
        for (const [alias,ref] of entries(next[group])) if (ref.startsWith(name+'.')) delete next[group][alias];
      }
    }
    if (w.comparison?.paths.some(p=>names.includes(p.check) || p.stages.some(n=>names.includes(n)))) {
      throw Error('Remove the comparison rule before removing its stages.');
    }
    if (!confirm('Remove '+names.join(', ')+' and their reported results from the draft? Module files stay in the project.')) return;
    return stage(next);
  });
  // Keep pending inspector edits visible until explicitly applied or discarded.
  $('main').addEventListener('click', e=>{
    if (fieldChanged && e.target.closest('#flowTools button, .stage-actions button, #outputs, #editRule, .setting-row button')) {
      e.stopPropagation();
      status('Apply your settings before changing the graph.',true);
    }
  },{capture:true,signal:graphEvents.signal});
  const copy = () => structuredClone(w);
  bind('undo', () => stage(past.at(-1),selected,past,future));
  bind('redo', () => stage(future.at(-1),selected,future,past));
  bind('publish', () => $('save') && fieldChanged ? $('save').click() : save(w));
  bind('addInput', () => inputForm());
  function inputForm(key) {
    const input = w.inputs?.[key];
    formDialog(key ? 'Edit input' : 'Add input',[
      ...(!key ? [['name','Name']] : []),['path','File relative to the project',input?.path],
      ['type','Declared type',input?.type || 'file'],['contract','Scientific contract (JSON or null)',input?.contract || null,'json']
    ],'Apply',data=>{
      const next = copy(), name = key || data.name;
      next.inputs ??= {};
      if (!key && name in next.inputs) throw Error('Name already in use');
      next.inputs[name] = {path:data.path,type:data.type};
      const contract = JSON.parse(data.contract);
      if (contract) next.inputs[name].contract = contract;
      return stage(next,'inputs.'+name);
    });
  }
  bind('addNode',addMethod);
  bind('properties', () => {
    if (!selected) throw Error('Select an input or a module.');
    if (selected.startsWith('inputs.')) return inputForm(selected.slice(7));
    const node = w.nodes[selected], info = project.modules[selected];
    const ports = entries(info.ports);
    const fields = ports.map(([key,p],i) => p.multiple ?
      ['port'+i,key+' · ordered inputs (JSON)',node.inputs?.[key] || [],'json'] :
      ['port'+i,key+' · '+p.type,[...new Set([node.inputs?.[key] || '', '', ...info.sources[key]])],'select']);
    const defaults = Object.fromEntries(entries(info.settings).map(([k,s])=>[k,s.default]));
    formDialog('Edit '+selected,[...fields,
      ['settings','Settings · use {"sweep":"axis"} to bind a sweep',{...defaults,...node.settings},'json'],
      ['sweeps','Workflow sweeps',w.sweeps || {},'json']
    ],'Apply',data=>{
      const next = copy(), n = next.nodes[selected];
      n.inputs = {};
      ports.forEach(([key,p],i)=>{
        const value = p.multiple ? JSON.parse(data['port'+i]) : data['port'+i];
        if (value.length) n.inputs[key] = value;
      });
      n.settings = JSON.parse(data.settings);
      next.sweeps = JSON.parse(data.sweeps);
      return stage(next,selected);
    }, info.description);
  });
  bind('outputs', () => formDialog('Select results', ['metrics','artifacts','labels'].map(k=>
    [k,k+' (JSON)',w[k] || {},'json']),'Apply',data=>{
    const next = copy();
    for (const [k,v] of entries(data)) next[k] = JSON.parse(v);
    return stage(next,selected);
  },entries(project.modules).map(([n,m])=>n+' · metrics: '+m.metrics.join(', ')+' · artifacts: '+m.outputs.join(', ')).join('\n')));
  bind('approval', async () => {
    if (dirty) throw Error('Save the graph first.');
    const preview = await api('flow-preview');
    formDialog('Prepare a private agent job',[
      ['name','Job identifier','trial'],['out','New directory','approved-trial'],
      ['inputs','Include declared raw inputs','','checkbox'],['cores','Cores',1,'number'],
      ['timeout','Seconds per run',60,'number'],['plans','Maximum plans',1,'number'],
      ['runs','Maximum runs',0,'number'],['budget','New requests per run',0,'number']
    ],'Prepare',async data => inspect('Prepared job',await api('flow-prepare',
      {...data,inputs:Object.hasOwn(data,'inputs'),inventory:preview.inventory_sha256})),json(preview));
  });
  const canvas = $('graph').parentElement;
  let zoom = 1;
  canvas.onwheel = e => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    zoom = Math.min(2,Math.max(.35,zoom*Math.exp(-e.deltaY*.002)));
    $('graph').style.zoom = zoom;
  };
  canvas.onpointerdown = e => {
    if (e.target.closest('button')) return;
    canvas.setPointerCapture(e.pointerId);
    canvas.onpointermove = move => {canvas.scrollLeft -= move.movementX; canvas.scrollTop -= move.movementY;};
  };
  canvas.onlostpointercapture = () => canvas.onpointermove = null;
}
document.addEventListener('keydown', e => {
  if (tab !== 'experiment' || document.querySelector('dialog[open]')) return;
  if (e.key==='0' && !$('editor') && !e.target.matches('input,textarea') && $('graph')) $('graph').style.zoom=1;
  if (!e.ctrlKey && !e.metaKey) return;
  if (e.key.toLowerCase()==='s') {
    e.preventDefault();
    ($('publish') || $('save'))?.click();
  }
  if (e.key.toLowerCase()==='z' && !e.target.matches('input,textarea')) {
    e.preventDefault(); $(e.shiftKey?'redo':'undo')?.click();
  }
});
function reviewTools(row) {
  if (!evidence.sha256) return;
  const body = {name:report,branch:row.branch,sha256:evidence.sha256,output:metric?.replace(/^res\./,'')};
  $('inspector').insertAdjacentHTML('afterbegin',`<div class="actions"><button id="cite">Cite result</button>
    <button id="note">Add note</button><button id="compare">Check changes</button>
    <button id="point">Rerun point</button><button id="plotResult">Export plot</button><button id="html">Create HTML</button></div>`);
  bind('cite',async()=>inspect('Result citation',await api('flow-cite',body)));
  bind('note',async()=>{
    await openTab('study');
    await studyObservation({path:report+'/report.json',sha256:evidence.sha256,
      text:'Branch '+row.branch+' · '+metric+' = '+row[metric]});
  });
  bind('compare',()=>formDialog('Check changes',[['snapshot','Snapshot file',report+'/workflow-snapshot.json']],
    'Compare',async data=>inspect('Workflow impact',await api('flow-compare',data))));
  bind('point',async()=>execute('run',await api('flow-point',body)));
  bind('plotResult',()=>formDialog('Export verified table and figure',[
    ['x','X output'],['y','Y output',body.output],['series','Group by output (optional)'],
    ['style','Style',['scatter','line'],'select'],['x_scale','X scale',['linear','log'],'select'],
    ['y_scale','Y scale',['linear','log'],'select'],['out','New directory','plot']
  ],'Export',async data=>inspect('Plot export',await api('flow-plot',{...body,...data}))));
  bind('html',()=>formDialog('Create offline review',[
    ['protocol','Protocol file','workflow-review.json'],['out','New HTML file',report+'/review.html']
  ],'Create',async data=>inspect('Review created',await api('flow-html',{...body,...data}))));
}

function starterLibrary() {
  formDialog('Starter library',[
    ['library','Library directory','starters'],['operation','Action',['List','Inspect','Add archive','Create project'],'select'],
    ['starter','Starter ID@version'],['pin','Expected SHA-256 from the publisher'],
    ['archive','Archive to add'],['out','New project directory']
  ],'Continue',async data=>{
    const action = {'List':'list','Inspect':'show','Add archive':'add','Create project':'create'}[data.operation];
    inspect('Starter library',await api('flow-library-'+action,data));
  });
}
