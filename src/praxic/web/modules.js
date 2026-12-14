'use strict';
// Module authoring view for web Studio. Loaded after app.js and uses its helpers.
// Editing and validation never run module code. Only "Run checks" executes a reviewed suite.
let mod = null, moduleLast = '';
const MODULE_SECTIONS = {inputs:'Input', outputs:'Output', settings:'Parameter', metrics:'Metric'};
const MODULE_TEMPLATES = {
  inputs: {type:'table/csv', description:''},
  outputs: {type:'table/csv', ext:'.csv', description:''},
  settings: {type:'float', default:1.0, description:''},
  metrics: {label:'New metric', unit:'', description:''},
};
const moduleJson = value => JSON.stringify(value, null, 2);
const sameJson = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function moduleDirty() {
  return !!mod && (!sameJson(mod.draft, mod.manifest) || !!mod.source?.changed);
}
function syncDirty() { dirty = moduleDirty(); }

async function modulesView() {
  if (!mod) {
    if (project.target && project.create) {
      // --new-module creates the starter once, then this session reopens it.
      try {
        moduleLoaded(await api('modules-create', {path:project.target}));
        project.create = false;
        return status(`Created a starter module in ${mod.path}. Nothing has run.`);
      } catch (e) {
        // A reloaded page keeps --new-module. Reopen what this session created.
        try { await moduleOpen(project.target); project.create = false; return; }
        catch { status(e.message, true); }
      }
    } else if (project.target) {
      try { return await moduleOpen(project.target); }
      catch (e) { status(e.message, true); }
    }
    return moduleChooser();
  }
  moduleRender();
}

function moduleChooser() {
  const create = !!project.create;
  $('main').innerHTML = `<h1>Module</h1><section><h2>${create ? 'Create a module' : 'Open a module'}</h2>
    <p>${create ? 'Praxic writes a small runnable example into a new or empty folder.' :
      'Enter a module folder or its module.json, relative to the project.'} Nothing runs.</p>
    <label>Module folder<input id="mPath" value="${esc(project.target || moduleLast)}" placeholder="modules/my-filter"></label>
    <div class="actions">${create ? '<button class="primary" id="mCreate">Create module</button><button id="mOpen">Open existing</button>' :
      '<button class="primary" id="mOpen">Open module</button><button id="mCreate">Create new</button>'}<button id="mImport">Import method</button></div></section>`;
  bind('mImport', importMethod);
  bind('mOpen', () => moduleOpen($('mPath').value.trim() || '.'));
  bind('mCreate', async () => {
    const path = $('mPath').value.trim();
    if (!path) throw Error('Enter a new folder name for the module.');
    moduleLoaded(await api('modules-create', {path}));
    status(`Created a starter module in ${mod.path}.`);
  });
}

async function moduleOpen(path) {
  moduleLoaded(await api('modules-open', {path}));
  status();
}

function moduleLoaded(data, keepHistory = false) {
  mod = {view:'interface', selected:null, past:[], future:[], ...(keepHistory ? mod : {}),
    path:data.path, manifest:data.manifest, draft:structuredClone(data.manifest),
    sha:data.sha, module:data.module, saved:data.module, source:null, checks:null, pack:null};
  moduleLast = data.path;
  syncDirty();
  moduleRender();
}

async function moduleApply(manifest, selected) {
  if (sameJson(manifest, mod.draft)) return;
  const result = await api('modules-validate', {path:mod.path, manifest});
  mod.past.push([mod.draft, mod.selected]);
  mod.past.splice(0, mod.past.length - 100);
  mod.future = [];
  mod.draft = manifest;
  mod.module = result.module;
  if (selected !== undefined) mod.selected = selected;
  syncDirty();
  moduleRender();
  status(dirty ? 'Draft is valid. Save to write module.json.' : 'Draft matches the saved manifest.');
}

async function moduleStep(from, to) {
  if (!from.length) return;
  const [manifest, selected] = from[from.length - 1];
  const result = await api('modules-validate', {path:mod.path, manifest});
  from.pop();
  to.push([mod.draft, mod.selected]);
  mod.draft = manifest;
  mod.module = result.module;
  mod.selected = selected;
  syncDirty();
  moduleRender();
}

async function moduleSave() {
  if (sameJson(mod.draft, mod.manifest)) return status('No manifest changes to save.');
  const data = await api('modules-save', {path:mod.path, manifest:mod.draft, sha:mod.sha});
  moduleLoaded(data, true);
  status('Saved module.json. Reload open workflows that use this module.');
}

async function moduleReload() {
  if (moduleDirty() && !confirm('Discard unsaved module changes and reload from disk?')) return;
  const view = mod.view;
  moduleLoaded(await api('modules-open', {path:mod.path}));
  mod.view = view;
  moduleRender();
  status('Reloaded from disk.');
}

function moduleGuard(view) {
  if (view === mod.view) return;
  if (mod.source?.changed && !confirm('Discard unsaved source edits?')) return;
  if (view !== 'interface' && !sameJson(mod.draft, mod.manifest))
    return status('Save the manifest before opening source files, checks or packing.', true);
  mod.source = null;
  mod.view = view;
  syncDirty();
  status();
  moduleRender();
}

function moduleRender() {
  const m = mod.module, changed = !sameJson(mod.draft, mod.manifest);
  const tabs = {interface:'Interface', source:'Source', checks:'Test suite', pack:'Pack'};
  $('main').innerHTML = `<div id="mRoot"><div class="bar"><div><h1>${esc(m.label)}${changed ? ' *' : ''}</h1>
    <span>${esc(m.category || 'Module')} · v${esc(m.version)} · ${esc(mod.path)}</span></div>
    <div class="actions"><button id="mUndo" ${mod.past.length ? '' : 'disabled'} title="Undo (Ctrl+Z)">Undo</button>
    <button id="mRedo" ${mod.future.length ? '' : 'disabled'} title="Redo (Ctrl+Shift+Z)">Redo</button>
    <button id="mReload" title="Reload from disk">Reload</button><button id="mValidate">Validate</button>
    <button class="primary" id="mSave" ${changed ? '' : 'disabled'} title="Save (Ctrl+S)">Save</button></div></div>
    <nav aria-label="Module tools">${Object.entries(tabs).map(([k,v]) =>
      `<button data-view="${k}" class="${mod.view === k ? 'active' : ''}" ${k !== 'interface' && changed ? 'disabled title="Save the manifest first"' : ''}>${v}</button>`).join('')}</nav>
    <div id="mBody"></div></div>`;
  document.querySelectorAll('#mRoot nav button').forEach(b => b.onclick = () => moduleGuard(b.dataset.view));
  bind('mUndo', () => moduleStep(mod.past, mod.future));
  bind('mRedo', () => moduleStep(mod.future, mod.past));
  bind('mReload', moduleReload);
  bind('mSave', moduleSave);
  bind('mValidate', async () => {
    const result = await api('modules-validate', {path:mod.path, manifest:mod.draft});
    status(result.dirty ? 'Draft is valid. Save to apply.' :
      'Manifest and declared files are valid. No code ran during validation.');
  });
  $('mRoot').onkeydown = event => {
    const key = event.key.toLowerCase(), mod1 = event.ctrlKey || event.metaKey;
    if (!mod1) return;
    const run = fn => { event.preventDefault(); Promise.resolve(fn()).catch(e => status(e.message, true)); };
    if (key === 's') run(mod.view === 'source' ? moduleSourceSave : moduleSave);
    else if (key === 'z' && mod.view === 'interface' && event.target.tagName !== 'TEXTAREA' && event.target.tagName !== 'INPUT')
      run(() => event.shiftKey ? moduleStep(mod.future, mod.past) : moduleStep(mod.past, mod.future));
  };
  ({interface:moduleInterface, source:moduleSourceView, checks:moduleChecksView, pack:modulePackView})[mod.view]();
}

// ---------------------------------------------------------------- interface

function moduleInterface() {
  const m = mod.module, entries = m.entries;
  if (!entries.some(e => e.section + '.' + e.name === mod.selected))
    mod.selected = entries[0] ? entries[0].section + '.' + entries[0].name : null;
  const current = entries.find(e => e.section + '.' + e.name === mod.selected);
  const resources = Object.entries(m.resources).map(([k,v]) => `${k} ${v}`).join(' · ');
  $('mBody').innerHTML = `<div class="grid"><div><section>
    <p>${esc(m.description || 'Edit details to describe what this module does.')}</p>
    <div class="bar"><code>${esc(m.runtime)} · ${esc(m.entry)} · ${m.files.length} files</code>
    <div class="actions"><button id="mDetails">Edit details</button><button id="mJson">Manifest JSON</button></div></div>
    <div class="bar"><h2>Interface <span>· ${entries.length} fields</span></h2><div class="fields">
    <select id="mSection" aria-label="Field role">${Object.entries(MODULE_SECTIONS).map(([k,v]) => `<option value="${k}">${v}</option>`).join('')}</select>
    <button id="mAdd">Add field</button></div></div>
    <div class="scroll"><table aria-label="Module declarations"><thead><tr><th>Role</th><th>Name</th><th>Type or unit</th><th>Rule</th></tr></thead><tbody>
    ${entries.map(e => `<tr tabindex="0" data-entry="${esc(e.section+'.'+e.name)}" class="${e.section+'.'+e.name === mod.selected ? 'selected' : ''}">
      <td>${esc(e.role)}</td><td>${esc(e.name)}</td><td>${esc(e.kind)}</td><td>${esc(e.rule)}</td></tr>`).join('')}
    </tbody></table></div><p>${esc(resources || 'Uses the execution environment’s default resources.')}</p></section></div>
    <aside id="mSide"></aside></div>`;
  document.querySelectorAll('[data-entry]').forEach(row => {
    row.onclick = () => { mod.selected = row.dataset.entry; moduleInterface(); };
    row.onkeydown = e => {
      if (e.key !== 'Enter') return;
      const entry = entries.find(x => x.section + '.' + x.name === row.dataset.entry);
      mod.selected = row.dataset.entry;
      moduleEntryForm(entry.section, entry.name);
    };
  });
  bind('mAdd', () => moduleEntryForm($('mSection').value));
  bind('mDetails', moduleDetailsForm);
  bind('mJson', moduleJsonForm);
  moduleInspector(current);
}

function moduleInspector(entry) {
  if (!entry) { $('mSide').innerHTML = '<h3>Field details</h3><p>No fields declared. Add one.</p>'; return; }
  const shown = Object.fromEntries(Object.entries(entry.details).filter(([,v]) => v !== null && v !== '' && v !== undefined));
  $('mSide').innerHTML = `<h3>${esc(entry.role)}</h3><h2>${esc(entry.name)}</h2>${pairs(shown)}
    <h3>Program interface</h3><pre>${esc(entry.flag)}</pre>
    <p>${entry.section === 'metrics' ? 'The program must write this metric to its JSON report.' :
      'Update the program to accept this flag when you change the name.'}</p>
    <div class="actions"><button id="mEdit">Edit</button><button id="mRemove">Remove field</button></div>`;
  bind('mEdit', () => moduleEntryForm(entry.section, entry.name));
  bind('mRemove', () => {
    const copy = structuredClone(mod.draft);
    delete copy[entry.section][entry.name];
    return moduleApply(copy);
  });
}

function moduleEntryForm(section, name) {
  if (!section) return;
  const spec = name ? mod.draft[section][name] : MODULE_TEMPLATES[section];
  const role = MODULE_SECTIONS[section];
  $('mSide').innerHTML = `<h3>${name ? 'Edit' : 'Add'} ${esc(role.toLowerCase())}</h3>
    <label>Name<input id="mName" value="${esc(name || '')}" spellcheck="false"></label>
    <label>Declaration JSON<textarea id="mSpec" spellcheck="false" aria-label="Declaration JSON"></textarea></label>
    <p>Names become program flags. Applying validates the whole manifest.</p>
    <div class="actions"><button id="mCancel">Cancel</button><button class="primary" id="mApply">${name ? 'Apply' : 'Add'}</button></div>`;
  $('mSpec').value = moduleJson(spec);
  $('mName').focus();
  bind('mCancel', moduleInterface);
  bind('mApply', async () => {
    const key = $('mName').value.trim();
    if (!key) throw Error('Enter a field name.');
    const value = JSON.parse($('mSpec').value);
    const copy = structuredClone(mod.draft);
    const old = copy[section] || {};
    if (key !== name && Object.hasOwn(old, key)) throw Error(`${role} ${key} already exists.`);
    // Keep declaration order when renaming.
    const next = {};
    for (const [k, v] of Object.entries(old)) next[k === name ? key : k] = k === name ? value : v;
    if (!name) next[key] = value;
    copy[section] = next;
    await moduleApply(copy, section + '.' + key);
  });
}

function moduleDetailsForm() {
  const d = mod.draft;
  const field = (id, label, value) => `<label>${label}<input id="${id}" value="${esc(value ?? '')}" spellcheck="false"></label>`;
  $('mSide').innerHTML = `<h3>Module details</h3>
    ${field('mDName','Name',d.name)}${field('mDVersion','Version',d.version)}${field('mDCategory','Category',d.category)}
    ${field('mDDescription','Description',d.description)}${field('mDRuntime','Runtime',d.runtime)}${field('mDEntry','Entry point',d.entry)}
    ${field('mDCode','Helper files, comma separated',(d.code || []).join(', '))}
    ${field('mDResources','Resources JSON',JSON.stringify(d.resources || {}))}
    <p>Use Manifest JSON for dependencies, Python pins and custom x- fields.</p>
    <div class="actions"><button id="mCancel">Cancel</button><button class="primary" id="mApply">Apply</button></div>`;
  bind('mCancel', moduleInterface);
  bind('mApply', () => {
    const copy = structuredClone(d);
    const set = (key, value) => { if (value === '' || (Array.isArray(value) && !value.length)) delete copy[key]; else copy[key] = value; };
    copy.name = $('mDName').value.trim();
    copy.version = $('mDVersion').value.trim();
    copy.runtime = $('mDRuntime').value.trim();
    copy.entry = $('mDEntry').value.trim();
    set('category', $('mDCategory').value.trim());
    set('description', $('mDDescription').value.trim());
    set('code', $('mDCode').value.split(',').map(s => s.trim()).filter(Boolean));
    const resources = JSON.parse($('mDResources').value || '{}');
    set('resources', Object.keys(resources).length ? resources : '');
    return moduleApply(copy);
  });
}

function moduleJsonForm() {
  $('mBody').innerHTML = `<section><div class="bar"><h2>module.json</h2><div class="actions">
    <button id="mCancel">Cancel</button><button class="primary" id="mApply">Apply to draft</button></div></div>
    <p>Apply validates all declarations. Save writes the file. Changes to names and flags need matching code changes.</p>
    <textarea id="mRaw" aria-label="Module manifest JSON" spellcheck="false"></textarea></section>`;
  $('mRaw').value = moduleJson(mod.draft);
  bind('mCancel', moduleInterface);
  bind('mApply', () => moduleApply(JSON.parse($('mRaw').value)));
}

// ---------------------------------------------------------------- source

function moduleSourceView() {
  const files = [mod.saved.entry, ...mod.saved.code];
  const s = mod.source;
  $('mBody').innerHTML = `<section><div class="bar"><div class="fields">
    <label>File<select id="mFile">${options(files, s?.name)}</select></label>
    <span id="mPos"></span></div><div class="actions">
    <button id="mCheck" ${s?.python ? '' : 'disabled'}>Check syntax</button>
    <button class="primary" id="mSrcSave" disabled>Save file</button></div></div>
    <textarea id="mCode" aria-label="Source code" spellcheck="false" wrap="off"></textarea>
    <div class="fields"><input id="mFind" type="search" placeholder="Find in file" aria-label="Find in source">
    <button id="mNext">Find next</button><span id="mState">Code runs only when you start a test or a job.</span></div></section>`;
  const code = $('mCode');
  const load = async name => {
    const data = await api('modules-source', {path:mod.path, name});
    mod.source = {...data, baseline:data.text, changed:false};
    syncDirty();
    moduleSourceView();
  };
  $('mFile').onchange = e => {
    if (mod.source?.changed && !confirm('Discard unsaved source edits?')) { e.target.value = mod.source.name; return; }
    load(e.target.value).catch(err => status(err.message, true));
  };
  if (!s) { load(files[0]).catch(err => status(err.message, true)); return; }
  code.value = s.text;
  $('mSrcSave').disabled = !s.changed;
  const position = () => {
    const before = code.value.slice(0, code.selectionStart).split('\n');
    $('mPos').textContent = `Line ${before.length} · Col ${before[before.length-1].length + 1}`;
  };
  code.oninput = () => {
    s.text = code.value;
    s.changed = s.text !== s.baseline;
    $('mSrcSave').disabled = !s.changed;
    $('mState').textContent = s.changed ? 'Unsaved edits' : 'Matches the saved file';
    syncDirty();
    position();
  };
  code.onkeyup = code.onclick = position;
  code.onkeydown = e => {
    if (e.key !== 'Tab' || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    code.setRangeText('    ', code.selectionStart, code.selectionEnd, 'end');
    code.oninput();
  };
  position();
  bind('mCheck', moduleSourceCheck);
  bind('mSrcSave', moduleSourceSave);
  const find = () => {
    const query = $('mFind').value;
    if (!query) return $('mFind').focus();
    let at = code.value.indexOf(query, code.selectionEnd);
    if (at < 0) at = code.value.indexOf(query);
    if (at < 0) { $('mState').textContent = 'No matches.'; return; }
    code.focus();
    code.setSelectionRange(at, at + query.length);
    position();
    $('mState').textContent = 'Match at ' + $('mPos').textContent.toLowerCase();
  };
  bind('mNext', find);
  $('mFind').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); find(); } };
}

function moduleGoToLine(line) {
  const code = $('mCode');
  if (!code || !line) return;
  const lines = code.value.split('\n');
  const start = lines.slice(0, line - 1).reduce((n, l) => n + l.length + 1, 0);
  code.focus();
  code.setSelectionRange(start, start + (lines[line - 1] || '').length);
}

async function moduleSourceCheck() {
  const s = mod.source;
  const result = await api('modules-source-check', {name:s.name, text:s.text});
  if (result.ok) { status(); $('mState').textContent = 'Python syntax checked. No code ran.'; return true; }
  moduleGoToLine(result.line);
  $('mState').textContent = 'Syntax check failed.';
  status(result.error, true);
  return false;
}

async function moduleSourceSave() {
  const s = mod.source;
  if (!s?.changed) return;
  if (s.python && !await moduleSourceCheck()) return;
  const data = await api('modules-source-save', {path:mod.path, name:s.name, text:s.text, sha:s.sha});
  mod.source = {...data, baseline:data.text, changed:false};
  syncDirty();
  moduleSourceView();
  status(`Saved ${data.name}. Run reference checks again to test the new code.`);
}

// ---------------------------------------------------------------- checks

function moduleChecksView() {
  const c = mod.checks ||= {suite:'', timeout:120, preview:null, result:null, selected:0, raw:false};
  const shown = c.result || c.preview;
  $('mBody').innerHTML = `<section><h2>Reference checks</h2>
    <p>Choose a test suite JSON file inside the project. Reviewing it reads fixtures and expectations but runs no code.</p>
    <div class="fields"><label>Test suite<input id="mSuite" value="${esc(c.suite)}" placeholder="checks/suite.json" spellcheck="false"></label>
    <button id="mReview">Review suite</button></div>
    ${shown ? moduleCasesHtml(c, shown) : ''}</section>`;
  $('mSuite').oninput = e => { c.suite = e.target.value; };
  bind('mReview', async () => {
    c.suite = $('mSuite').value.trim();
    const data = await api('modules-suite', {path:mod.path, suite:c.suite, manifest_sha256:mod.saved.manifest_sha256});
    Object.assign(c, {suite:data.suite, preview:data.preview, command:data.command, result:null, selected:0, raw:false, out:''});
    moduleChecksView();
    status(`Validated ${data.preview.cases.length} cases · No code has run`);
  });
  if (!shown) return;
  document.querySelectorAll('[data-case]').forEach(row => {
    row.onclick = () => { c.selected = +row.dataset.case; moduleChecksView(); };
    row.onkeydown = e => { if (e.key === 'Enter') row.click(); };
  });
  if ($('mRaw')) bind('mRaw', () => { c.raw = !c.raw; moduleChecksView(); });
  if ($('mRun')) bind('mRun', async () => {
    const timeout = Number($('mTimeout').value);
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 86400) throw Error('Choose a whole-number time limit from 1 to 86,400 seconds.');
    c.timeout = timeout;
    if (!confirm('Run trusted module code with your account permissions? Each case uses a fresh temporary cache.')) return;
    status('Running reference checks…');
    $('mRun').disabled = true;
    try {
      c.result = await api('modules-run-checks', {path:mod.path, suite:c.suite, validation:c.preview.validation_sha256,
        timeout, manifest_sha256:mod.saved.manifest_sha256});
    } finally { if ($('mRun')) $('mRun').disabled = false; }
    const first = c.result.cases.findIndex(k => k.status === 'failed' || k.status === 'error');
    c.selected = Math.max(0, first);
    c.out = c.suite.replace(/[^/]*$/, '') + 'checks-' + new Date().toISOString().slice(0,19).replace(/[-:]/g,'').replace('T','-') + '.json';
    moduleChecksView();
    status(`Reference checks ${c.result.status}${c.result.error ? ': ' + c.result.error : ''}`, c.result.status !== 'passed');
  });
  if ($('mReport')) bind('mReport', async () => {
    c.out = $('mOut').value.trim();
    const data = await api('modules-save-report', {report:c.result, out:c.out});
    c.saved = data.out;
    moduleChecksView();
    status(`Saved report ${data.out}`);
  });
}

function moduleCasesHtml(c, shown) {
  const cases = shown.cases || [];
  const keys = obj => Object.keys(obj || {}).join(', ') || 'None';
  const current = cases[c.selected] || cases[0];
  const expected = current?.expected || {}, measured = current?.measured || {};
  const rows = [
    ...Object.entries(expected.metrics || {}).map(([k, spec]) => {
      const value = measured.metrics?.[k];
      const bounds = ['atol','rtol'].filter(b => spec[b]).map(b => `${b} ${spec[b]}`).join(', ');
      return [k, spec.value, value ?? (Object.keys(measured).length ? 'Missing' : 'No result'), bounds || 'Exact'];
    }),
    ...Object.entries(expected.outputs || {}).map(([k, digest]) => {
      const actual = measured.outputs?.[k];
      return [k, digest.slice(0,14) + '…', actual ? actual.slice(0,14) + '…' : 'No result', 'Exact BLAKE3'];
    }),
  ];
  const raw = c.raw || (current && 'error' in current);
  return `<h3>${esc(mod.saved.label)} · ${esc(c.suite)} · ${cases.length} cases · ${esc(shown.status)}</h3>
    <div class="scroll"><table aria-label="Reference checks"><thead><tr><th>Case</th><th>Status</th><th>File checks</th><th>Metric checks</th></tr></thead><tbody>
    ${cases.map((k, i) => `<tr tabindex="0" data-case="${i}" class="${i === c.selected ? 'selected' : ''}"><td>${esc(k.name)}</td>
      <td>${esc(k.status)}</td><td>${esc(keys(k.expected?.outputs))}</td><td>${esc(keys(k.expected?.metrics))}</td></tr>`).join('')}
    </tbody></table></div>
    ${current ? `<div class="bar"><h2>${esc(current.name)}</h2><button id="mRaw">${raw ? 'Show values' : 'Case JSON'}</button></div>
    ${raw ? `<pre>${esc(moduleJson(current))}</pre>` : `<div class="scroll"><table aria-label="Case measurements"><thead><tr>
      <th>Check</th><th>Expected</th><th>Measured</th><th>Tolerance</th></tr></thead><tbody>
      ${rows.map(r => '<tr>' + r.map(v => `<td>${esc(v)}</td>`).join('') + '</tr>').join('')}</tbody></table></div>`}` : ''}
    <h3>Run</h3><p>Run only trusted code. The time limit includes process startup.</p>
    <div class="fields"><label>Time limit in seconds<input id="mTimeout" value="${esc(c.timeout)}" inputmode="numeric"></label>
    <button class="primary" id="mRun">${c.result ? 'Run again' : 'Run checks'}</button></div>
    <label>Terminal command without Studio’s time limit<pre>${esc(c.command)}</pre></label>
    ${c.result ? `<div class="fields"><label>New report file<input id="mOut" value="${esc(c.out || '')}" spellcheck="false"></label>
      <button id="mReport" ${c.saved && c.saved === c.out ? 'disabled' : ''}>Save report</button></div>` : ''}`;
}

// ---------------------------------------------------------------- pack

function modulePackView() {
  const p = mod.pack;
  if (!p) {
    $('mBody').innerHTML = '<section><p>Checking declared files…</p></section>';
    api('modules-pack-preview', {path:mod.path, manifest_sha256:mod.saved.manifest_sha256}).then(data => {
      mod.pack = data;
      if (mod.view === 'pack') modulePackView();
    }).catch(e => status(e.message, true));
    return;
  }
  const size = n => n < 1024 ? n + ' B' : n < 1048576 ? (n/1024).toFixed(1) + ' KiB' : (n/1048576).toFixed(1) + ' MiB';
  $('mBody').innerHTML = `<section><h2>Pack module</h2><p>${esc(p.label)} · ${p.files.length} files · ${size(p.size)}</p>
    <div class="scroll"><table aria-label="Files to pack"><thead><tr><th>Declared file</th><th>Size</th><th>Executable</th><th>SHA-256 prefix</th></tr></thead><tbody>
    ${p.files.map(f => `<tr><td>${esc(f.path)}</td><td>${size(f.size)}</td><td>${f.executable ? 'Yes' : 'No'}</td><td>${esc(f.sha256.slice(0,16))}</td></tr>`).join('')}
    </tbody></table></div>
    <p>Check all files for private material. The archive includes the manifest, entry point and declared code. Share fixtures and tests separately.</p>
    <div class="fields"><label>New module archive<input id="mArchive" value="${esc(p.out)}" spellcheck="false"></label>
    <button id="mRefresh">Refresh list</button><button class="primary" id="mPack" ${p.receipt ? 'disabled' : ''}>Create archive</button></div>
    ${p.receipt ? `<h3>Packed</h3>${pairs({Archive:p.receipt.archive, 'SHA-256':p.receipt.sha256})}` : ''}</section>`;
  $('mArchive').oninput = e => { p.out = e.target.value; };
  bind('mRefresh', () => { mod.pack = null; modulePackView(); });
  bind('mPack', async () => {
    p.out = $('mArchive').value.trim();
    p.receipt = await api('modules-pack', {path:mod.path, out:p.out, files:p.files, manifest_sha256:mod.saved.manifest_sha256});
    modulePackView();
    status(`Packed ${p.receipt.archive} · SHA-256 ${p.receipt.sha256}`);
  });
}
