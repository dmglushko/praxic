'use strict';

// Source and mapping are editable. Only the exact draft reviewed on the server
// can be submitted with its preview token.
function importMethod() {
  const dialog = document.createElement('dialog');
  dialog.id = 'methodImport';
  dialog.setAttribute('aria-labelledby', 'miTitle');
  dialog.innerHTML = `<form autocomplete="off" spellcheck="false">
    <div class="mi-head"><h2 id="miTitle" tabindex="-1">Import method</h2><ol aria-live="polite"></ol></div>
    <div class="mi-body"></div>
    <div role="alert" tabindex="-1"></div>
    <div class="mi-foot"></div></form>`;
  document.body.append(dialog);
  const find = selector => dialog.querySelector(selector);
  const form = find('form'), body = find('.mi-body'), error = find('[role=alert]');
  const source = {kind:'cli', command:'', source:'', function:'', example:'', config:'', env:'', code:''};
  let step = 0, suggestion, previousRequest, draft, reviewed, preview, created, busy = false;
  const python = () => source.kind === 'python';
  const lines = text => text.split('\n').map(s => s.trim()).filter(Boolean);
  const action = (id, label) => `<button type="button" data-action="${id}">${label}</button>`;
  const field = (key, label, value, hint = '', required = false) => `<label>${label}
    <input name="${key}" value="${esc(value)}" placeholder="${esc(hint)}" ${required ? 'required' : ''}></label>`;
  const area = (key, label, hint) => `<label>${label}
    <textarea name="${key}" placeholder="${esc(hint)}" ${key === 'command' ? 'required' : ''}>${esc(source[key])}</textarea></label>`;
  const select = (key, label, active, values) => `<label>${label}<select name="${key}">${entries(values)
    .map(([k,v]) => `<option value="${esc(k)}" ${k===active ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select></label>`;
  const warnings = items => (items || []).map(s => `<p class="mi-warning">${esc(s)}</p>`).join('');

  function sourceView() {
    return `<div class="mi-kinds" role="group" aria-label="Source type">
      <button type="button" data-action="cli" aria-pressed="${!python()}">Command line</button>
      <button type="button" data-action="python" aria-pressed="${python()}">Python function</button>
      ${action('library','C++ library')}</div>
      ${python() ? `<div class="mi-fields">
        ${field('source','Python file',source.source,'methods.py',true)}
        <label>Function name<input name="function" list="miFunctions" value="${esc(source.function)}" placeholder="Detect from call or source"></label>
        <datalist id="miFunctions">${draft?.source === source.source.trim() ? options(suggestion.functions) : ''}</datalist></div>
        ${field('example','Example call (optional)',source.example,'transform(data, scale=2)')}
        <p>Use names for input files and literals for values, or leave the call blank to read the function signature.</p>` :
        `${area('command','Example command','./program --input data.json --output result.json --scale 2')}
        <p>Enter one command per line in execution order. Quote paths with spaces. Shell operators are unsupported.</p>`}
      <details ${source.config || source.code || source.env ? 'open' : ''}>
        <summary>Configuration, environment and helper files</summary>
        ${field('config','Configuration template (JSON, YAML, TOML or INI)',source.config,'config.json')}
        <p>Map nested fields individually in the next step.</p>
        <div class="mi-fields">${area('env','Environment variables (one NAME=value per line)','THREADS=4')}
          ${area('code','Extra code files (one path per line)','helpers.py')}</div>
        <p>Fixed values are saved in the module. Leave out passwords and tokens.</p>
      </details>
      <p class="mi-note">Use project-relative paths. Studio inspects your example without running it.
        ${draft ? 'Changing the source or its options replaces your mapping.' : ''}</p>`;
  }

  function request() {
    const env = Object.create(null);
    for (const line of source.env.split('\n').filter(s => s.trim())) {
      const split = line.indexOf('='), key = line.slice(0,split).trim();
      if (split < 1 || !key || Object.hasOwn(env,key)) throw Error('Use a unique NAME=value for each environment variable.');
      env[key] = line.slice(split+1);
    }
    const example = source.example.trim();
    const callable = source.function.trim() || example.match(/^([a-zA-Z_]\w*)\s*\(/)?.[1] || '';
    return {kind:source.kind, config:source.config.trim(), code:lines(source.code), env,
      ...(python() ? {source:source.source.trim(), function:callable, example}
        : {command:source.command.trim()})};
  }

  function target(row) {
    if (row.target === 'arg') {
      const seq = draft.commands.length > 1 ? `Command ${row.command+1} · ` : '';
      return `${seq}Arg ${row.index} · ${row.key}`;
    }
    return ({env:'Env · ',config:'Config · ',python:''})[row.target] + row.key;
  }

  const roles = {input:'Input file',output:'Output file',setting:'Setting',fixed:'Fixed value',
    config:'Config file',default:'Use default'};
  const typed = row => ['python','config'].includes(row.target);
  function mappingRow(row,i) {
    const key = 'rows.'+i+'.', title = target(row);
    const allowed = {...roles};
    if (!draft.config || row.target === 'config') delete allowed.config;
    if (row.target !== 'python') delete allowed.default;
    const input = row.role === 'input', setting = row.role === 'setting';
    let controls;
    if (row.role === 'fixed') {
      controls = field(key+'value',typed(row) ? 'Fixed value (JSON)' : 'Literal value',row.value);
    } else if (row.role === 'default' || row.role === 'config') {
      controls = `<span>${row.role === 'default' ? 'Omit this argument' : 'Use rendered '+esc(draft.config)}</span>`;
    } else {
      controls = field(key+'name',setting ? 'Setting name' : 'Port name',row.name,'',true) +
        field(key+'value',setting ? 'Default' : input ? 'Example path' : 'Output path',row.value,
          input ? 'Connect later' : '', !input && !(setting && row.type === 'str'));
      if (setting) {
        controls += select(key+'type','Type',row.type,{str:'String',int:'Integer',float:'Float',bool:'Boolean'});
      } else {
        controls += field(key+'format','File type',row.format,'file',true);
        if (input && row.target === 'python') controls += select(key+'decode','Pass as',row.decode,{path:'File path',json:'Decoded JSON'});
        if (!input || row.decode === 'path') controls += field(key+'ext','Extension',row.ext,'.json',true);
      }
    }
    return `<div class="mi-row" role="group" aria-label="${esc(title)}">
      <code>${esc(title)}</code>${select(key+'role','Role',row.role,allowed)}
      <div class="mi-fields">${controls}</div></div>`;
  }

  function results() {
    const r = draft.result;
    const modes = python() ? {return:'JSON file'} : {stdout:'File (raw bytes)'};
    const mode = select('result.mode',python() ? 'Return value' : 'Final stdout',r.mode,
      {...modes,metric:'Scalar metric',none:'Ignore'});
    const output = r.mode === 'none' ? '' : field('result.name',r.mode === 'metric' ? 'Metric and port name' : 'Port name',r.name,'',true)
      + (r.mode === 'stdout' ? field('result.type','File type',r.type,'file',true) + field('result.ext','Extension',r.ext) : '');
    const metrics = draft.metrics.map((m,i) => {
      const key = 'metrics.'+i+'.';
      const sources = python() ? {return:'Return value'} : {stdout:'Final stdout'};
      for (const row of draft.rows) if (row.role === 'output' && row.name) sources[row.name] = row.name;
      if (!Object.hasOwn(sources,m.source)) sources[m.source] = m.source+' (missing)';
      return `<div class="mi-fields">${field(key+'name','Metric name',m.name,'',true)}
        ${select(key+'source','Read JSON from',m.source,sources)}
        ${field(key+'key','JSON pointer',m.key,'/error or blank for scalar')}
        ${action('remove-'+i,'Remove metric')}</div>`;
    }).join('');
    return `<div class="mi-fields">${mode}${output}</div>${metrics}`;
  }

  function mappingView() {
    const flags = [], rows = [];
    draft.rows.forEach((row,i) => {
      const flag = row.target === 'arg' && row.role === 'fixed' && row.value === row.key && row.key.startsWith('-');
      (flag ? flags : rows).push(mappingRow(row,i));
    });
    return `<div class="mi-fields">
        ${field('operation','Operation',draft.operation,'Shared task',true)}
        ${field('name','Implementation name',draft.name,'',true)}
        ${field('path','New module folder',draft.path,'',true)}</div>
      <p>Use the same operation for interchangeable methods. Give each implementation its own name and folder.</p>
      <h3>Suggested mapping</h3>
      <pre class="mi-call">${esc(python() ? suggestion.signature : source.command.trim())}</pre>
      ${python() && !source.function && !source.example && suggestion.functions.length > 1 ?
        '<p>Studio selected the first available function. Go back to choose another function from this file.</p>' : ''}
      ${warnings(suggestion.warnings.slice(0,1))}
      <div class="mi-rows">${rows.join('')}</div>
      ${flags.length ? `<details><summary>Fixed flags (${flags.length})</summary>${flags.join('')}</details>` : ''}
      <div class="mi-split"><h3>Results</h3>${action('metric','+ Add metric')}</div>
      <div class="mi-results">${results()}</div>
      ${suggestion.warnings.length > 1 ? `<details><summary>Files and trust</summary>${warnings(suggestion.warnings.slice(1))}</details>` : ''}`;
  }

  // Keep the text being edited separate from the typed request. A partial
  // number or JSON literal must survive switching roles or returning to edit.
  function editable(data) {
    const copy = structuredClone(data);
    for (const row of copy.rows) {
      if (row.role === 'fixed' && typed(row)) row.value = JSON.stringify(row.value);
      else row.value = String(row.value ?? '');
    }
    return copy;
  }
  function snapshot() {
    const copy = structuredClone(draft);
    for (const row of copy.rows) {
      const fixed = row.role === 'fixed' && typed(row);
      if (!fixed && !(row.role === 'setting' && row.type !== 'str')) continue;
      const expected = fixed ? 'JSON scalar' : row.type;
      let value;
      try { value = JSON.parse(row.value); } catch { /* Report the argument below. */ }
      if (value === undefined || (value !== null && typeof value === 'object')
          || (typeof value === 'number' && !Number.isFinite(value))
          || (!fixed && (row.type === 'bool' ? typeof value !== 'boolean'
            : row.type === 'int' ? !Number.isSafeInteger(value) : typeof value !== 'number'))) {
        throw Error(`${target(row)} needs a valid ${expected} value.`);
      }
      row.value = value;
    }
    return copy;
  }

  function reviewView() {
    const m = preview.manifest;
    const details = (title, text) => `<details><summary>${title}</summary><pre>${esc(text)}</pre></details>`;
    return `<h2>${esc(preview.name)} <span>· Operation ${esc(reviewed.operation)}</span></h2>
      <p>Studio will create <code>${esc(preview.path)}</code> and leave existing files untouched. No code will run.</p>
      <h3>Invocation</h3><pre class="mi-call">${esc(preview.invocation.join('\n'))}</pre>
      <dl>${['inputs','outputs','settings','metrics'].map(group => {
        const fields = entries(m[group]).map(([name,spec]) => {
          const note = group === 'inputs' ? preview.inputs[name] || 'Connect later' :
            group === 'settings' ? JSON.stringify(spec.default) : spec.ext;
          return `<div><code>${esc(name)}</code> ${esc(spec.type)} ${note ? '<span> · '+esc(note)+'</span>' : ''}</div>`;
        });
        return fields.length ? `<dt>${group}</dt><dd>${fields.join('')}</dd>` : '';
      }).join('')}</dl>
      ${warnings(preview.warnings)}
      ${details('Files ('+preview.files.length+') · size and SHA-256',preview.files.map(f =>
        `${f.path} · ${f.size} bytes\n${f.sha256}`).join('\n'))}
      ${details('Reviewed mapping',json(reviewed))}
      ${details('Module manifest',json(m))}
      ${details('Generated Python adapter',preview.entry)}`;
  }

  function savedView() {
    return `<h2>${esc(created.name)} is ready</h2>
      <p>Saved in <code>${esc(created.path)}</code>. Nothing has run.</p>
      <p>${tab === 'experiment' ? 'Add this method to the current graph or finish to keep it for later.' :
        'You can open this folder in Modules or add it to an experiment later.'}</p>`;
  }

  function show(next) {
    step = next;
    error.textContent = '';
    find('ol').innerHTML = ['Source','Mapping','Review','Saved'].map((text,i) =>
      `<li ${step === i ? 'aria-current="step"' : ''}>${text}</li>`).join('');
    body.innerHTML = [sourceView,mappingView,reviewView,savedView][step]();
    body.scrollTop = 0;
    const graph = tab === 'experiment';
    const submit = ['Suggest mapping','Review module','Create module',graph ? 'Add to graph' : 'Finish'][step];
    find('.mi-foot').innerHTML = `${step < 3 ? action('cancel','Cancel') : ''}
      ${step > 0 && step < 3 ? action('back',step === 2 ? 'Edit mapping' : 'Back') : ''}
      ${step === 3 && graph ? action('finish','Finish') : ''}
      <button class="primary" type="submit">${submit}</button>`;
    if (dialog.open) (step ? find('#miTitle') : find('[name=source], [name=command]')).focus();
  }

  function setRole(row,role) {
    if (typed(row)) {
      if (role === 'fixed' && (row.role !== 'setting' || row.type === 'str')) row.value = JSON.stringify(row.value);
      if (row.role === 'fixed') {
        try {
          const value = JSON.parse(row.value);
          if (typeof value === 'string') row.value = value;
        } catch { /* Keep unfinished text editable. */ }
      }
    }
    row.role = role;
  }

  form.oninput = ({target:control}) => {
    const {name,value} = control;
    error.textContent = '';
    if (step === 0) {
      source[name] = value;
      if (name === 'source') find('#miFunctions').innerHTML = draft?.source === value.trim() ? options(suggestion.functions) : '';
      return;
    }
    if (step !== 1) return;
    if (name === 'name' && draft.path === 'modules/'+draft.name) {
      form.elements.namedItem('path').value = draft.path = 'modules/'+value;
    }
    const parts = name.split('.'), field = parts.pop();
    const item = parts.reduce((obj,key) => obj[key],draft);
    if (field === 'role') setRole(item,value);
    else item[field] = value;
    if (field === 'role' || field === 'decode' || (field === 'type' && item.role === 'setting')) {
      control.closest('.mi-row').outerHTML = mappingRow(item,Number(parts[1]));
      form.elements.namedItem(name).focus({preventScroll:true});
    }
    if (field === 'mode' || field === 'role' || (item.role === 'output' && field === 'name')) {
      find('.mi-results').innerHTML = results();
      if (field === 'mode') form.elements.namedItem(name).focus({preventScroll:true});
    }
  };

  form.onclick = event => {
    const id = event.target.dataset.action;
    if (!id || busy) return;
    if (id === 'library') {
      dialog.close();
      importLibrary();
    } else if (id === 'cli' || id === 'python') {
      source.kind = id;
      show(0);
    } else if (id === 'back') show(step-1);
    else if (id === 'metric' || id.startsWith('remove-')) {
      if (id === 'metric') {
        const output = draft.rows.find(r => r.role === 'output');
        draft.metrics.push({name:'',source:python() ? 'return' : output?.name || 'stdout',key:''});
      } else draft.metrics.splice(Number(id.slice(7)),1);
      find('.mi-results').innerHTML = results();
      (id === 'metric' ? form.elements.namedItem('metrics.'+(draft.metrics.length-1)+'.name') :
        find('[data-action=metric]')).focus();
    } else dialog.close();
  };

  async function advance() {
    if (step === 0) {
      const data = request(), key = JSON.stringify(data);
      if (key !== previousRequest) {
        suggestion = await api('imports-suggest',data);
        draft = editable(suggestion.draft);
        previousRequest = key;
      }
      show(1);
    } else if (step === 1) {
      reviewed = snapshot();
      preview = await api('imports-preview',{draft:reviewed});
      show(2);
    } else if (step === 2) {
      created = await api('imports-create',{draft:reviewed,token:preview.token});
      status(`Created ${created.path}. Nothing has run.`);
      show(3);
    } else {
      if (tab === 'experiment') await useImported(created);
      dialog.close();
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    busy = true;
    const button = find('.primary'), label = button.textContent;
    button.textContent = ['Inspecting…','Validating…','Creating…','Adding…'][step];
    body.inert = true;
    find('.mi-foot').inert = true;
    error.textContent = '';
    try { await advance(); }
    catch (e) {
      error.textContent = e.message;
      error.focus();
    } finally {
      busy = false;
      button.textContent = label;
      body.inert = false;
      find('.mi-foot').inert = false;
    }
  };
  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  dialog.onclose = () => dialog.remove();
  show(0);
  find('[name=command]').autofocus = true;
  dialog.showModal();
}
