'use strict';
// Graph selections are view state. The saved file always contains the individual stages.
let pathSelection = new Set(), picking = false;
function clearSelection() { pathSelection.clear(); picking = false; }
function pathNames() {
  return picking ? [...pathSelection] : project.workflow.nodes[selected] ? [selected] : [];
}
function availableName(label, taken) {
  const clean = label.toLowerCase().replace(/[^a-z0-9_]/g,'_');
  const base = (/^[a-z]/.test(clean) ? clean : 'stage_'+clean).slice(0,59);
  let name = base, i = 2;
  while (name in taken || name === 'inputs') name = base + '_' + i++;
  return name;
}
function resultName(w, name) {
  return availableName(name, {...w.sweeps,...w.labels,...w.metrics,...w.artifacts});
}
function suggestResults(w, name, method) {
  const first = !entries(w.metrics).length && !entries(w.artifacts).length;
  if (!first) return;
  for (const [section,fields] of [['metrics',method.metrics],['artifacts',method.outputs]]) {
    for (const [key] of entries(fields)) {
      const label = section==='artifacts' && Object.hasOwn(method.metrics,key) ? key+'_file' : key;
      (w[section] ??= {})[resultName(w,label)] = name+'.'+key;
    }
  }
}
async function useImported(created) {
  const method = await api('methods-describe', {path:created.path});
  const w = structuredClone(project.workflow || {praxic_workflow:1,nodes:{}});
  const name = availableName(method.name,w.nodes);
  const node = w.nodes[name] = {module:method.path,inputs:{}};
  for (const [key,path] of entries(created.inputs)) {
    const port = method.inputs[key];
    const existing = entries(w.inputs).find(([,v])=>v.path === path && v.type === port.type);
    const input = existing?.[0] || availableName(key,w.inputs || {});
    if (!existing) (w.inputs ??= {})[input] = {path,type:port.type};
    node.inputs[key] = 'inputs.'+input;
  }
  suggestResults(w,name,method);
  await stage(w,name);
  status('Added '+name+'. Review connections and reported outputs, then save the graph.');
}
function methodDialog(title, body, submit, callback) {
  const d = document.createElement('dialog');
  d.className = 'method-panel';
  d.setAttribute('aria-labelledby','methodTitle');
  d.innerHTML = `<form><h2 id="methodTitle">${esc(title)}</h2><div class="method-body">${body}</div>
    <p role="alert" tabindex="-1"></p><footer class="actions"><button type="button" data-close>Cancel</button>
    <button class="primary">${esc(submit)}</button></footer></form>`;
  document.body.append(d);
  d.onclose = () => d.remove();
  d.querySelector('[data-close]').onclick = () => d.close();
  d.querySelector('form').onsubmit = async e => {
    e.preventDefault();
    const button = d.querySelector('.primary'), error = d.querySelector('[role=alert]');
    button.disabled = true;
    try {
      await callback(new FormData(e.target),d);
      d.close();
    } catch (e) {
      error.textContent = e.message;
      error.focus();
    } finally { button.disabled = false; }
  };
  d.showModal();
  return d;
}
function methodOptions(methods) {
  return methods.map(m=>`<option value="${esc(m.path)}">${esc((m.operation && m.operation!==m.name ? m.operation+' · ' : '') + m.label+'  /  '+m.path)}</option>`).join('');
}
async function addMethod() {
  const {methods,truncated,errors} = await api('methods-catalog');
  const graph = project.workflow;
  const d = methodDialog('Add a stage',`
    <label>Implementation<select id="chooseMethod">${methodOptions(methods)}<option value="">Enter a folder…</option></select></label>
    <p id="methodDescription"></p>
    <label id="methodPath">Module folder or manifest<input name="path" placeholder="modules/solver"></label>
    <label>Stage name<input name="name" required pattern="[a-z][a-z0-9_]{0,63}"></label>
    <p>Configure this use in the inspector. Other stages keep their settings.</p>
    ${truncated || errors.length ? '<p>Some modules could not be listed. Enter their folder to check them.</p>' : ''}
    <div class="actions"><button type="button" id="fromImport">Import method</button>
    <button type="button" id="fromComposite">Use composite</button></div>`, 'Add stage',async data=>{
    const method = await api('methods-describe',{path:$('chooseMethod').value || data.get('path').trim()});
    const w = structuredClone(graph);
    const name = data.get('name');
    if (name in w.nodes) throw Error('Stage name already in use');
    w.nodes[name] = {module:method.path};
    suggestResults(w,name,method);
    await stage(w,name);
  });
  const choose = $('chooseMethod');
  choose.onchange = () => {
    const m = methods[choose.selectedIndex];
    $('methodPath').hidden = !!m;
    $('methodDescription').textContent = m ? m.description || Object.keys(m.inputs).join(', ')+' → '+Object.keys(m.outputs).join(', ') : '';
    d.querySelector('[name=name]').value = m ? availableName(m.name,graph.nodes) : '';
  };
  choose.onchange();
  bind('fromImport',()=>{d.close(); importMethod();});
  bind('fromComposite',()=>{d.close(); return insertComposite();});
}
function selectStages() {
  const w = project.workflow;
  if (!entries(w.nodes).length) throw Error('Add a stage first.');
  if (picking) clearSelection();
  else {
    if (w.nodes[selected]) pathSelection.add(selected);
    picking = true;
  }
  experiment();
}
function chooseStage(key, multi) {
  if (fieldChanged && !confirm('Discard unapplied settings?')) return;
  if (multi && !picking && project.workflow.nodes[selected]) {
    pathSelection.add(selected);
    picking = true;
  }
  if (picking && project.workflow.nodes[key]) {
    if (pathSelection.has(key)) pathSelection.delete(key);
    else pathSelection.add(key);
  } else clearSelection();
  dirty = draftChanged;
  selected = key;
  experiment();
  [...document.querySelectorAll('#graph .node')].find(el=>el.dataset.key===key)?.focus({preventScroll:true});
}
function duplicateStages() {
  const w = structuredClone(project.workflow), names = pathNames(), map = {};
  for (const name of names) {
    const next = availableName(name,w.nodes);
    map[name] = next;
    w.nodes[next] = structuredClone(w.nodes[name]);
  }
  const redirect = ref => {
    const [stage,key] = ref.split('.');
    return Object.hasOwn(map,stage) ? map[stage]+'.'+key : ref;
  };
  for (const name of Object.values(map)) {
    const bindings = w.nodes[name].inputs;
    for (const [port,ref] of entries(bindings)) bindings[port] = Array.isArray(ref) ? ref.map(redirect) : redirect(ref);
  }
  return stage(w,Object.values(map).at(-1));
}
function settingControl(id,s,value) {
  const choices = s.type==='bool' ? [true,false] : s.choices;
  if (choices) return `<select id="${id}">${value==null?'<option value="">Choose a value</option>':''}${options(choices,value)}</select>`;
  const attrs = s.type==='str' ? '' : ' type="number" step="'+(s.type==='int'?'1':'any')+'"';
  return `<input id="${id}"${attrs} value="${esc(value)}" placeholder="${s.required?'Required':s.type}">`;
}
function settingValue(id,s) {
  const v = $(id).value;
  if (v==='' && s.required && (s.choices || s.type==='bool')) throw Error('Choose a value for '+s.name+'.');
  if (s.type==='bool') return v==='true';
  if (s.type==='str') return v;
  if (!v || !Number.isFinite(+v)) throw Error('Enter a number for '+s.name+'.');
  if (s.type==='int' && !Number.isSafeInteger(+v)) throw Error('Enter a whole number for '+s.name+'.');
  return +v;
}
function stageInspector(w, info) {
  const node = w.nodes[selected], panel = $('nodeSettings');
  const ports = entries(info.ports), settings = entries(info.settings);
  const sources = ports.map(([key,p],i) => {
    const ref = node.inputs?.[key], id = 'port'+i;
    if (p.multiple) return `<label>${esc(key)} · ordered sources<input id="${id}" value="${esc([ref || []].flat().join(', '))}" placeholder="Separate with commas"></label>
      <small>${esc(info.sources[key].join(', '))}</small>`;
    return `<label>${esc(key)} · ${esc(p.type)}<select id="${id}">
      <option value="">${p.optional?'Optional':'Choose a source'}</option>${options(info.sources[key],ref)}</select></label>`;
  });
  const resultRows = [['artifacts',info.outputs],['metrics',info.metrics]].flatMap(([section,keys])=>keys.map(key=>{
    const ref=selected+'.'+key, aliases=entries(w[section]).filter(([,v])=>v===ref).map(([k])=>k);
    return {key,ref,section,aliases};
  }));
  panel.innerHTML = (ports.length?'<h3>Input connections</h3>'+sources.join(''):'') +
    (settings.length?'<h3>Stage settings</h3>':'')+settings.map(([key,s],i)=>{
      const v=node.settings?.[key] ?? s.default, id='field'+i;
      return `<div class="setting-row"><button id="vary${i}" aria-label="Vary ${esc(key)}">Vary</button>
        <label>${esc(key)}${v?.sweep?' · sweep '+esc(v.sweep):''}${v?.sweep ?
        '<input id="'+id+'" value="'+esc(JSON.stringify(w.sweeps[v.sweep]))+'">' :
        settingControl(id,s,v)}</label></div>`;
    }).join('')+'<h3>Report results</h3>'+resultRows.map(({key,section,aliases},i)=>
      `<label class="report-choice"><input type="checkbox" id="record${i}" ${aliases.length?'checked':''}>${esc(key)} <small>· ${section==='metrics'?'metric':'file'}${aliases.length && aliases.join(', ')!==key?' as '+esc(aliases.join(', ')):''}</small></label>`).join('')+
    '<div class="actions"><button id="applyStage">Apply</button><button id="save">Save settings</button></div>';
  panel.oninput = () => fieldChanged = dirty = true;
  const update = () => {
    const next = structuredClone(w), n = next.nodes[selected];
    ports.forEach(([key,p],i)=>{
      const value = $('port'+i).value;
      if (!value) { if (n.inputs) delete n.inputs[key]; }
      else (n.inputs ??= {})[key] = p.multiple ? value.split(',').map(r=>r.trim()) : value;
    });
    settings.forEach(([key,s],i)=>{
      const axis=node.settings?.[key]?.sweep;
      if (axis) next.sweeps[axis] = JSON.parse($('field'+i).value);
      else {
        const id='field'+i;
        if ($(id).value==='' && s.default==null && !s.required && !node.settings?.[key]) return;
        const value = settingValue(id,s);
        if (value !== s.default || Object.hasOwn(node.settings || {},key)) (n.settings ??= {})[key]=value;
      }
    });
    resultRows.forEach(({section,key,ref,aliases},i)=>{
      if (!$('record'+i).checked) for (const alias of aliases) delete next[section][alias];
      else if (!aliases.length) (next[section] ??= {})[resultName(next,key)]=ref;
    });
    return next;
  };
  settings.forEach(([key,s],i)=>bind('vary'+i,()=>varySetting(key,s)));
  bind('applyStage',()=>stage(update(),selected));
  bind('save',()=>save(update()));
}

function varySetting(key,s) {
  const w = project.workflow, node = w.nodes[selected];
  if (w.comparison?.paths.some(path=>path.check===selected)) throw Error('Checker settings must stay fixed.');
  const current = node.settings?.[key] ?? s.default;
  const axis = current?.sweep;
  const samples = axis ? w.sweeps[axis] : [current];
  const d = methodDialog('Vary '+selected+'.'+key,`
    <label>How to vary<select id="varyMode" name="mode">
      <option value=":new">New sweep for this stage</option>
      <option value=":fixed">One fixed value</option>
      ${entries(w.sweeps).map(([k])=>`<option value="${esc(k)}">Share sweep · ${esc(k)}</option>`).join('')}
    </select></label>
    <div id="newSweep"><label>Sweep name<input name="axis" value="${esc(resultName(w,selected+'_'+key))}"></label>
    <label>Values · one ${esc(s.type)} per line<textarea name="values">${esc(samples.join('\n'))}</textarea></label>
    <p>Every value adds a branch for each combination of other sweeps. Other stages keep their own settings.</p></div>
    <label id="fixedValue" hidden>Value${settingControl('singleValue',s,samples[0])}</label>
    <p id="axisPreview"></p>`,'Apply variation',async data=>{
    const mode=data.get('mode'), next=structuredClone(w);
    const settings = next.nodes[selected].settings ??= {};
    if (mode===':fixed') settings[key]=settingValue('singleValue',s);
    else if (mode===':new') {
      const name=data.get('axis').trim();
      if (!/^[a-z][a-z0-9_]{0,63}$/.test(name) || name in (w.sweeps || {})) throw Error('Choose a new sweep name using lowercase letters, digits and underscores.');
      const values=data.get('values').split('\n').filter(v=>v.trim()).map(v=>{
        if (s.type==='str') return v;
        if (s.type==='bool' && ['true','false'].includes(v.trim())) return v.trim()==='true';
        if (s.type==='int' && Number.isSafeInteger(+v) || s.type==='float' && Number.isFinite(+v)) return +v;
        throw Error('Invalid '+s.type+' value: '+v);
      });
      if (values.length<2) throw Error('Provide at least two values for a sweep.');
      (next.sweeps ??= {})[name]=values;
      settings[key]={sweep:name};
    } else settings[key]={sweep:mode};
    await stage(next,selected);
  });
  const mode=d.querySelector('#varyMode');
  mode.onchange=()=>{
    $('newSweep').hidden=mode.value!==':new';
    $('fixedValue').hidden=mode.value!==':fixed';
    $('axisPreview').textContent=mode.value.startsWith(':')?'':'Varies together with '+mode.value+' · '+w.sweeps[mode.value].join(', ');
  };
}
