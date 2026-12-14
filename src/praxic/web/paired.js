'use strict';

function ruleText(pair) {
  return pair.metric+' '+(pair.relation==='<='?'≤':'≥')+' '+pair.threshold;
}
function ruleSummary(pair) {
  return `<section class="pair-rule"><div><h2>${esc(pair.operation)} · ${esc(ruleText(pair))}</h2>
    <span>${esc(pair.inputs.join(', '))} → ${esc(pair.paths.map(p=>p.result).join(' / '))}</span></div>
    <button id="editRule">Acceptance rule</button></section>`;
}
function thresholdFields(pair={}) {
  return `<label>Accept when<select name="relation"><option value="<=">At most (≤)</option>
    <option value=">=" ${pair.relation==='>='?'selected':''}>At least (≥)</option></select></label>
    <label>Threshold<input required type="number" step="any" name="threshold" value="${esc(pair.threshold)}" placeholder="Enter a limit"></label>`;
}
function editRule() {
  const w = structuredClone(project.workflow), pair = w.comparison;
  const dialog = methodDialog('Acceptance rule',`
    <p>Both paths report ${esc(pair.metric)} from ${esc(w.nodes[pair.paths[0].check].module)}. The rule is independent of stage settings. Previous reports keep their thresholds.</p>
    <div class="pair-cols">${thresholdFields(pair)}</div>
    <button type="button" id="removePair">Remove comparison rule</button>
    <p>Removing the rule keeps both paths, checker stages and reported metrics.</p>`,'Apply rule', async data=>{
    pair.threshold = Number(data.get('threshold'));
    pair.relation = data.get('relation');
    await stage(w,selected);
  });
  bind('removePair',async()=>{
    delete w.comparison;
    await stage(w,selected);
    dialog.close();
  });
}

function pathSources(w,names) {
  const refs = names.flatMap(name=>Object.values(w.nodes[name].inputs || {}).flat());
  return [...new Set(refs.filter(ref=>!names.includes(ref.split('.')[0])))];
}
function pathOutputs(names) {
  return names.flatMap(name=>project.modules[name].outputs.map(key=>name+'.'+key));
}
function pathFields(w,names,id,title,replacing) {
  const bindings = names.flatMap(name=>entries(w.nodes[name].inputs).flatMap(([key,value])=>
    [value].flat().filter(ref=>!names.includes(ref.split('.')[0])).map(ref=>ref+' → '+name+'.'+key)));
  const outputs = pathOutputs(names);
  const consumed = names.flatMap(name=>Object.values(w.nodes[name].inputs || {}).flat());
  const end = outputs.find(ref=>!consumed.includes(ref));
  const choices = outputs.map(ref=>{
    const [stage,key] = ref.split('.');
    const port = project.modules[stage].output_ports[key];
    return `<option value="${esc(ref)}" ${ref===end?'selected':''}>${esc(ref+' · '+port.type)}</option>`;
  });
  const privateValues = names.flatMap(name=>entries(project.modules[name].settings).map(([key,s])=>{
    const v=w.nodes[name].settings?.[key] ?? s.default;
    return name+'.'+key+' = '+(v?.sweep?'sweep '+v.sweep:String(v ?? 'unset'));
  }));
  return `<h3>${esc(title)}</h3><div class="path-list">${esc(names.join(' + '))}</div>
    <small>${bindings.map(esc).join('<br>') || 'No connected inputs'}</small>
    <label>${replacing?(id==='A'?'Current result':'New result'):'Result '+id}<select required name="result${id}">${choices.join('')}</select></label>
    <div class="private-settings">${privateValues.map(v=>'<code>'+esc(v)+'</code>').join('')}</div>`;
}
async function pathDialog(replacing) {
  const w=project.workflow, a=pathNames();
  const candidates = Object.keys(w.nodes).filter(n=>!a.includes(n) &&
    !w.comparison?.paths.some(p=>p.check===n || p.stages.includes(n)));
  const {methods} = await api('methods-catalog');
  if (project.workflow !== w || tab!=='experiment') return;
  const checkers=methods.filter(m=>entries(m.metrics).length && entries(m.inputs).length);
  if (!candidates.length || !replacing && !checkers.length) {
    const needMethod = !candidates.length;
    const d = methodDialog(needMethod?'Add another path':'Add an independent check',
      needMethod ? '<p>Add an implementation or composite to the graph and connect the same inputs. You can also duplicate the selection to vary a setting.</p><button id="duplicateFirst" type="button">Duplicate selection</button>' :
      '<p>Import a checker with a result input and a numerical metric. Choose Finish after saving it, then return to Compare paths.</p>',
      needMethod?'Add stage':'Import checker',()=>needMethod?addMethod():importMethod());
    if (needMethod) bind('duplicateFirst', async()=>{await duplicateStages(); d.close();});
    return;
  }
  const sources = pathSources(w,a);
  const usable = candidates.find(n=>{
    const refs = pathSources(w,[n]);
    return refs.length===sources.length && sources.every(r=>refs.includes(r));
  }) || candidates[0];
  const suggested = a.length===1 ? project.modules[a[0]].operation : '';
  const dialog = methodDialog(replacing?'Replace selected path':'Compare paths',`
    <p>Use the same input sources and output contract. Include conversion stages in each path’s cost.</p>
    <div class="path-pick"><span>${replacing?'Replacement':'Path B'}</span>${candidates.map(n=>`<label><input type="checkbox" name="other" value="${esc(n)}" ${usable===n?'checked':''}>${esc(n)}</label>`).join('')}</div>
    <div class="pair-cols"><div>${pathFields(w,a,'A',replacing?'Current path':'Path A',replacing)}</div>
    <div id="otherPath"></div></div>
    ${replacing?'<p>Redirect all consumers and reported files to the replacement. It keeps its own settings. The original module files stay on disk.</p>':`
    <h3>Independent acceptance check</h3>
    <div class="pair-cols"><label>Logical operation<input name="operation" required value="${esc(suggested)}" placeholder="e.g. solve"></label>
    <label>Checker<select id="checker" name="checker">${methodOptions(checkers)}</select></label></div>
    <div id="checkerMap"></div>
    <div class="pair-cols">${thresholdFields()}</div>
    <label><input type="checkbox" name="retain" checked>Include both result files in the saved run</label>
    <p>Verify the mappings and units. Both results use the same checker. Stage settings stay separate.</p>`}`,
    replacing?'Replace path':'Add comparison',async data=>{
      const paths=[{stages:a,result:data.get('resultA')},{stages:data.getAll('other'),result:data.get('resultB')}];
      if (!paths[1].stages.length) throw Error('Choose at least one stage for B.');
      let result;
      if (replacing) result=await api('methods-replace',{workflow:w,old:paths[0],new:paths[1]});
      else {
        const method = checkers[$('checker').selectedIndex], references={}, settings={};
        for (const [k] of entries(method.inputs)) if (data.get('ref-'+k)) references[k]=data.get('ref-'+k);
        entries(method.settings).forEach(([k,s],i)=>{
          if (s.default!=null || s.required || $('checkerSetting'+i).value) settings[k]=settingValue('checkerSetting'+i,s);
        });
        result=await api('methods-compare',{workflow:w,paths,checker:method.path,settings,references,
          operation:data.get('operation').trim(),port:data.get('port'),metric:data.get('metric'),
          threshold:Number(data.get('threshold')),relation:data.get('relation'),retain:data.has('retain')});
      }
      await stage(result.workflow,paths[1].result.split('.')[0]);
    });
  const selectedB=()=>new FormData(dialog.querySelector('form')).getAll('other');
  const updateB=()=>{
    const names=selectedB();
    $('otherPath').innerHTML=names.length ? pathFields(w,names,'B',replacing?'Replacement':'Path B',replacing) : '<p>Select stages for B.</p>';
  };
  dialog.querySelectorAll('[name=other]').forEach(box=>box.onchange=updateB);
  updateB();
  if (replacing) return;
  $('checker').onchange=()=>{
    const method=checkers[$('checker').selectedIndex];
    const ports=Object.keys(method.inputs);
    const matching=ports.find(key=>!sources.some(ref=>ref.split('.')[1]===key));
    $('checkerMap').innerHTML=`<div class="pair-cols">
      <label>Result goes to<select name="port" id="resultPort">${options(ports,matching)}</select></label>
      <label>Metric<select name="metric">${entries(method.metrics).map(([k,m])=>`<option value="${esc(k)}">${esc(k+(m.unit?' · '+m.unit:''))}</option>`).join('')}</select></label>
      <div id="checkerRefs"></div>
      ${entries(method.settings).map(([k,s],i)=>`<label>Checker · ${esc(k)}${settingControl('checkerSetting'+i,s,s.default)}</label>`).join('')}</div>`;
    $('resultPort').onchange=()=>{
      const refs=[...new Set([...sources,...entries(w.inputs).map(([k])=>'inputs.'+k),...pathOutputs(candidates)])];
      $('checkerRefs').innerHTML=ports.filter(k=>k!==$('resultPort').value).map(k=>{
        const match=refs.find(r=>r.split('.')[1]===k);
        return `<label>Reference · ${esc(k)}<select name="ref-${esc(k)}" ${method.inputs[k].optional?'':'required'}>
          <option value="">Choose a source</option>${options(refs,match)}</select></label>`;
      }).join('');
    };
    $('resultPort').onchange();
  };
  $('checker').onchange();
}

function scoreRows(data) {
  const {scores,stages,pair} = data;
  const format = value=>Number(value.toPrecision(6)).toString();
  const time = name=>stages[name].status==='MISS' ? format(1000*stages[name].wall_time_s)+' ms' : 'Reused';
  const paths = scores.flatMap(s=>s.stages);
  const other = Object.keys(stages).filter(n=>!paths.includes(n) && !scores.some(s=>s.check===n));
  const stageLine = name=>{
    const s=stages[name];
    const parameters = entries(s.settings).map(([k,v])=>k+' = '+String(v)).join(' · ');
    return `<tr><td>${esc(name)}</td><td>${esc(parameters || 'None')}</td>
      <td>${esc(s.status)}</td><td>${esc(time(name))}</td>
      <td title="${esc(s.request_key)}">${esc(s.request_key?.slice(0,12))}</td></tr>`;
  };
  return `<section class="paired"><div class="bar"><h2>${esc(pair.operation)} · branch comparison</h2>
    <span>Accept if <em>${esc(ruleText(pair))}</em></span></div>
    <p>${esc(pair.inputs.join(', '))} · same checker for both paths${data.partial?' · partial run':''}</p>
    <div class="scroll"><table><thead><tr><th>Path and result</th><th>${esc(pair.metric)}</th><th>Decision</th><th>Stages</th><th>Checker</th></tr></thead>
    <tbody>${scores.map((s,i)=>`<tr><td>${i?'B':'A'} · ${esc(s.result)}</td>
      <td title="${esc(s.value)}">${esc(Number(format(s.value))===pair.threshold && s.value!==pair.threshold?s.value:format(s.value))}</td>
      <td class="${s.passed?'accepted':'outside'}">${s.passed?'Pass':'Fail'}</td>
      <td>${s.stages.map(n=>esc(n)+' · '+time(n)).join('<br>')}</td><td>${esc(s.check)} · ${time(s.check)}</td></tr>`).join('')}</tbody></table></div>
    <details><summary>Settings, stage costs and cache use</summary>
      <p>Wall time is per executed stage. Reuse supplies no fresh timing. Shared work and other stages are listed separately.</p>
      <div class="scroll"><table><thead><tr><th>Stage</th><th>Settings</th><th>Cache</th><th>Wall</th><th>Request</th></tr></thead>
      <tbody>${scores.map(s=>[...s.stages,s.check].map(stageLine).join('')).join('')}
      ${other.length?'<tr><th colspan="5">Shared and other work</th></tr>'+other.map(stageLine).join(''):''}</tbody></table></div>
      <small>Snapshot · ${esc(data.snapshot)}</small>
    </details></section>`;
}
let cardRequest=0;
async function displayScores(row) {
  const card=$('scorecard'), current=++cardRequest;
  card.hidden=true;
  if (!row || !evidence.comparison || cycles) return;
  try {
    const data=await api('methods-scorecard',{name:report,sha256:evidence.sha256,branch:Number(row.branch)});
    if (cardRequest!==current || !data.pair) return;
    for (const [i,path] of data.pair.paths.entries()) {
      const observed=row['res.'+path.score];
      if (!observed?.trim() || Number(observed)!==data.scores[i].value) throw Error('The saved table and checker disagree. Reopen Review.');
    }
    card.innerHTML=scoreRows(data);
  } catch (e) {
    if (cardRequest!==current) return;
    card.textContent='Cannot verify comparison. '+e.message;
  }
  card.hidden=false;
}
