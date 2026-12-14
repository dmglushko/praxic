'use strict';

function compositeDialog(title, action) {
  if (fieldChanged) throw Error('Apply your settings before working with templates.');
  const dialog = document.createElement('dialog');
  dialog.className = 'composite';
  dialog.setAttribute('aria-labelledby', 'composite-title');
  dialog.innerHTML = `<form>
    <h2 id="composite-title">${title}</h2>
    <div class="composite-body"><p role="status">Reading project…</p></div>
    <footer><p role="alert"></p><div class="actions">
      <button type="button">Cancel</button><button class="primary" disabled>${action}</button>
    </div></footer></form>`;
  document.body.append(dialog);
  const form = dialog.querySelector('form'), body = form.querySelector('.composite-body');
  const alert = form.querySelector('[role=alert]'), submit = form.querySelector('.primary');
  form.querySelector('button').onclick = () => dialog.close();
  dialog.onclose = () => dialog.remove();
  dialog.showModal();
  function ready(callback) {
    submit.disabled = false;
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      alert.textContent = '';
      dialog.oncancel = e => e.preventDefault();
      const controls = [...form.elements].filter(el => !el.disabled);
      const data = new FormData(form);
      controls.forEach(el => el.disabled = true);
      submit.textContent = 'Checking…';
      try {
        await callback(data);
        dialog.close();
      } catch (error) {
        alert.textContent = error.message;
      } finally {
        dialog.oncancel = null;
        controls.forEach(el => el.disabled = false);
        submit.textContent = action;
      }
    };
  }
  return {dialog, body, alert, submit, ready};
}

const compositeId = 'required maxlength="64" pattern="[a-z][a-z0-9_]{0,63}" title="Start with a lowercase letter. Use lowercase letters, digits and underscores."';
function compositeValue(value) {
  return value?.sweep ? 'Sweep · '+value.sweep : JSON.stringify(value);
}

async function captureComposite(names) {
  const ui = compositeDialog('Save composite', 'Save template');
  const workflow = project.workflow;
  try {
    const info = await api('composites-selection', {workflow, names});
    function fields(group, heading) {
      if (!entries(info[group]).length) return '';
      const used = new Set();
      const rows = entries(info[group]).map(([ref, spec], i) => {
        let key = spec.results?.[0] || ref.split('.')[1];
        for (let n = 2; used.has(key); n++) key = ref.split('.')[1].slice(0,58)+'_'+n;
        used.add(key);
        const hints = [spec.type || spec.unit, spec.targets && 'Feeds '+spec.targets.join(', '),
          spec.consumers?.length && 'Feeds '+spec.consumers.join(', '),
          spec.results?.length && 'Reported as '+spec.results.join(', '),
          group === 'settings' && compositeValue(spec.value)].filter(Boolean);
        const expose = group !== 'outputs' || spec.results.length || spec.consumers.length ||
          !Object.values(workflow.nodes).some(node => Object.values(node.inputs || {}).flat().includes(ref));
        return `<div class="composite-row">
          <label><input type="checkbox" ${expose?'checked':''}><code>${esc(ref)}</code>
            <small>${esc(hints.join(' · '))}</small></label>
          <input ${compositeId} name="${group}-${i}" value="${esc(key)}" ${expose?'':'disabled'}
            aria-label="Public name for ${esc(ref)}">
        </div>`;
      });
      return `<h3>${heading}</h3>`+rows.join('');
    }
    const suggested = info.nodes.length === 1 ? project.modules[info.nodes[0]].operation : '';
    ui.body.innerHTML = `<p>Save ${esc(info.nodes.join(', '))} for reuse in this project. The template links to the module files.</p>
      <div class="composite-pair">
        <label>Operation<input name="operation" maxlength="64" required placeholder="e.g. Filter signal" value="${esc(suggested)}"></label>
        <label>Implementation name<input name="name" maxlength="64" required placeholder="e.g. Two passes"></label>
      </div>
      <p>Check what to expose and edit its public name. Unchecked inputs and settings keep their current bindings and values.</p>
      ${fields('inputs','Inputs')}${fields('settings','Settings')}
      ${fields('outputs','Outputs')}${fields('metrics','Metrics')}`;
    ui.body.querySelector('input').focus();
    ui.body.onchange = event => {
      if (event.target.type === 'checkbox') {
        event.target.closest('.composite-row').querySelector('[name]').disabled = !event.target.checked;
      }
    };
    ui.ready(async data => {
      const body = {workflow, names, operation:data.get('operation'), name:data.get('name')};
      for (const group of ['inputs','outputs','settings','metrics']) {
        const fields = entries(info[group]).map(([ref], i) => [data.get(group+'-'+i),ref]).filter(([k]) => k);
        body[group] = Object.fromEntries(fields);
        if (entries(body[group]).length !== fields.length) throw Error('Choose distinct public names for '+group+'.');
      }
      const result = await api('composites-capture', body);
      status('Saved '+result.path+'. The workflow is unchanged.');
    });
  } catch (error) { ui.body.textContent = error.message; }
}

function compositeSetting(key, spec, workflow, sweeps) {
  const value = spec.value?.sweep ? sweeps[spec.value.sweep][0] : spec.value;
  const choices = spec.choices || (spec.type === 'bool' ? [true,false] : null);
  const label = 'Value for '+esc(key);
  const field = choices
    ? `<select aria-label="${label}">${options(choices, value)}</select>`
    : `<input aria-label="${label}" value="${esc(value)}" ${spec.type==='str'?'':'required type="number" step="'+(spec.type==='int'?1:'any')+'"'}>`;
  const modes = entries(workflow.sweeps).map(([axis]) => `<option value="${esc(axis)}">Sweep · ${esc(axis)}</option>`);
  return `<div class="composite-row" data-setting="${esc(key)}">
    <div><code>${esc(key)}</code><small>${esc(spec.ref+' · '+spec.type)}</small></div>
    <div class="composite-value">
      <select aria-label="Binding for ${esc(key)}">
        <option value="">Keep · ${esc(compositeValue(spec.value))}</option>
        <option value=":fixed">Fixed value</option>${modes.join('')}
      </select>
      <div hidden>${field}</div>
    </div></div>`;
}

async function insertComposite() {
  const ui = compositeDialog('Insert composite', 'Insert stages');
  const workflow = project.workflow;
  try {
    const {templates,errors} = await api('composites-list');
    const warnings = errors?.length
      ? `<details><summary>Unavailable templates (${errors.length})</summary><pre>${esc(errors.join('\n'))}</pre></details>` : '';
    if (!templates.length) {
      ui.body.innerHTML = '<p>No usable templates in this project. Select stages in the graph and save a template first.</p>'+warnings;
      return;
    }
    ui.body.innerHTML = `<div class="composite-pair">
      <label>Operation / implementation<select name="path">${templates.map(t =>
        `<option value="${esc(t.path)}">${esc(t.operation+' / '+t.name)}</option>`).join('')}</select></label>
      <label>Stage prefix<input name="prefix" ${compositeId}></label>
      </div><div class="composite-preview"></div>${warnings}`;
    const chooser = ui.body.querySelector('select'), prefix = ui.body.querySelector('input');
    const preview = ui.body.querySelector('.composite-preview');
    chooser.focus();
    chooser.onchange = async () => {
      const path = chooser.value;
      ui.submit.disabled = true;
      ui.alert.textContent = '';
      preview.textContent = 'Checking connections…';
      let info;
      try {
        info = await api('composites-detail', {workflow, path});
      } catch (error) {
        if (chooser.value === path) preview.textContent = error.message;
        return;
      }
      if (chooser.value !== path) return;
      const max = 63-Math.max(...info.nodes.map(n => n.length));
      if (max < 1) {
        preview.textContent = 'A captured stage name is too long to add a prefix. Shorten it before capture.';
        return;
      }
      const base = (info.name.toLowerCase().replace(/[^a-z0-9]+/g,'_').replace(/^[^a-z]+/,'') || 'stage').slice(0,max);
      prefix.maxLength = max;
      prefix.value = base;
      for (let i=2; info.nodes.some(n => Object.hasOwn(workflow.nodes,prefix.value+'_'+n)); i++) {
        const suffix = '_'+i;
        if (suffix.length >= max) { prefix.value = ''; break; }
        prefix.value = base.slice(0,max-suffix.length)+suffix;
      }
      const ports = entries(info.inputs).map(([key,spec]) =>
        `<label class="composite-row"><div><code>${esc(key)}</code><small>Feeds ${esc(spec.targets.join(', '))}</small></div>
          <select required name="input-${esc(key)}">
            <option value="">${spec.sources.length?'Choose a source':'No compatible source'}</option>
            ${options(spec.sources,spec.ref)}
          </select></label>`);
      const fixed = [
        ...entries(info.fixed_inputs).map(([key,s]) => key+' → '+s.targets.join(', ')),
        ...entries(info.fixed_settings).map(([key,s]) => key+' = '+compositeValue(s.value))
      ];
      const settings = entries(info.settings).map(([key,s]) => compositeSetting(key,s,workflow,info.sweeps));
      const results = ['outputs','metrics'].flatMap(group => entries(info[group]).map(([key,s]) =>
        `<label class="composite-row"><div><code>${esc(key)}</code><small>${group==='outputs'?'Artifact':'Metric'} · <span data-ref="${esc(s.ref)}"></span></small></div>
          <input name="${group}-${esc(key)}" placeholder="Skip" aria-label="Report ${esc(group+' '+key)} as" maxlength="64" pattern="[a-z][a-z0-9_]{0,63}"></label>`));
      preview.innerHTML = `<p class="composite-stages"></p>
        ${ports.length ? '<h3>Input sources</h3>'+ports.join('') : ''}
        ${settings.length ? '<h3>Settings</h3>'+settings.join('') : ''}
        <div class="composite-sweeps"></div>
        ${fixed.length ? '<details open><summary>Fixed bindings and settings</summary><pre>'+esc(fixed.join('\n'))+'</pre></details>' : ''}
        <h3>Report results</h3><p>Enter new column names or leave blank. Existing results stay in place.</p>
        ${results.join('')}
        <details><summary>Module references</summary>${pairs(info.modules)}</details>`;
      prefix.oninput = () => {
        preview.querySelector('.composite-stages').textContent = prefix.value ? 'Adds '+info.nodes.map(n => prefix.value+'_'+n).join(', ') : 'Enter a stage prefix.';
        preview.querySelectorAll('[data-ref]').forEach(el => el.textContent = prefix.value+'_'+el.dataset.ref);
      };
      prefix.oninput();
      const rows = [...preview.querySelectorAll('[data-setting]')];
      function showSweeps() {
        const kept = new Set(Object.values(info.fixed_settings).map(s => s.value?.sweep));
        const used = new Set();
        for (const row of rows) {
          const mode = row.querySelector('select').value;
          if (!mode) kept.add(info.settings[row.dataset.setting].value?.sweep);
          else if (mode !== ':fixed') used.add(mode);
        }
        const axes = {...info.sweeps,...workflow.sweeps};
        preview.querySelector('.composite-sweeps').innerHTML = entries(axes)
          .filter(([key]) => kept.has(key) || used.has(key))
          .map(([key,values]) => {
            const shared = Object.hasOwn(workflow.sweeps||{},key);
            if (kept.has(key) && JSON.stringify(info.sweeps[key]) !== JSON.stringify(values))
              return `<small>Conflicting choices for ${esc(key)}. Select a fixed value or bind the workflow sweep explicitly.</small>`;
            return `<small>${shared?'Shared':'New'} sweep · ${esc(key)} = ${esc(JSON.stringify(values))}</small>`;
          }).join('');
      }
      for (const row of rows) {
        const [mode,field] = row.querySelectorAll('select,input');
        field.disabled = true;
        mode.onchange = () => {
          field.parentElement.hidden = field.disabled = mode.value !== ':fixed';
          showSweeps();
        };
      }
      showSweeps();
      ui.ready(async data => {
        if (workflow !== project.workflow) throw Error('The active graph changed. Reopen the library.');
        const sources = Object.fromEntries(entries(info.inputs).map(([key]) => [key,data.get('input-'+key)]));
        const settings = {};
        for (const row of rows) {
          const key = row.dataset.setting, type = info.settings[key].type;
          const [mode,field] = row.querySelectorAll('select,input');
          if (!mode.value) continue;
          if (mode.value === ':fixed' && type === 'int' && !Number.isSafeInteger(Number(field.value)))
            throw Error('Enter a safe integer for '+key+'.');
          settings[key] = mode.value !== ':fixed' ? {sweep:mode.value} :
            type==='str' ? field.value : type==='bool' ? field.value==='true' : Number(field.value);
        }
        const result = await api('composites-expand', {workflow,path,prefix:prefix.value,sources,settings,sha256:info.sha256});
        const next = result.workflow;
        for (const group of ['outputs','metrics']) {
          for (const [key,ref] of entries(result[group])) {
            const alias = data.get(group+'-'+key);
            if (!alias) continue;
            if (['labels','sweeps','artifacts','metrics'].some(g => Object.hasOwn(next[g]||{},alias)))
              throw Error('Result name already in use: '+alias);
            (next[group==='outputs'?'artifacts':'metrics'] ??= {})[alias] = ref;
          }
        }
        await stage(next,Object.values(result.nodes)[0]);
      });
    };
    await chooser.onchange();
  } catch (error) { ui.body.textContent = error.message; }
}
