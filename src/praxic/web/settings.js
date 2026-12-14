'use strict';
// Project and machine settings. Loaded after app.js; uses its api, $, esc, status, bind and dirty.
const settingsUi = {state: null, scope: null, page: 'setup', values: {}, view: null, imported: null,
  hardware: null, probing: false, filter: '', review: {}, lastReview: null, created: null, seq: 0, timer: 0};

const settingsSaved = () => settingsUi.state.values[settingsUi.scope];
function settingsClean(values) {
  return Object.fromEntries(Object.entries(values).filter(([, v]) => v != null && String(v).trim() !== '')
    .map(([k, v]) => [k, String(v).trim()]));
}
function settingsIsDirty() {
  const a = settingsClean(settingsUi.values), b = settingsSaved();
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  return Boolean(settingsUi.imported) || [...keys].some(k => a[k] !== b[k]) ||
    Object.keys(settingsUi.view?.errors || {}).length > 0;
}
function settingsMark() {
  dirty = settingsIsDirty();
  const s = settingsUi, exists = s.state.exists[s.scope];
  const label = $('sxState');
  if (label) label.textContent = (s.state.relative[s.scope] || s.state.paths[s.scope]) + ' · ' +
    (s.imported ? 'imported draft, not saved' : dirty ? 'unsaved changes' : exists ? 'saved' : 'no file yet, using defaults');
  if ($('sxSave')) $('sxSave').disabled = !dirty && exists;
  if ($('sxRevert')) $('sxRevert').disabled = !dirty;
  if ($('sxImport')) $('sxImport').disabled = s.scope !== 'project';
}

async function settingsLoad() {
  const s = settingsUi;
  s.state = await api('settings-state');
  s.scope ??= project?.scope === 'machine' ? 'machine' : 'project';
  s.values = {...s.state.values[s.scope]};
  s.imported = null;
}
async function settingsView() {
  try {
    if (!settingsUi.state || !dirty) await settingsLoad();
    await settingsResolve();
    settingsRender();
    const notes = settingsUi.state.notes;
    if (notes.length) status(notes.join('\n'));
    if (!settingsUi.hardware && !settingsUi.probing) settingsProbe();
  } catch (e) {
    $('main').innerHTML = '<h1>Settings</h1><section><p class="sx-err"></p></section>';
    $('main').querySelector('p').textContent = e.message;
    status(e.message, true);
  }
}
async function settingsResolve() {
  const s = settingsUi, n = ++s.seq;
  const view = await api('settings-view', {scope: s.scope, values: settingsClean(s.values)});
  if (n === s.seq) s.view = view;
  return n === s.seq;
}
function settingsQueue() {
  clearTimeout(settingsUi.timer);
  settingsUi.timer = setTimeout(() => settingsResolve().then(fresh => fresh && settingsPaint())
    .catch(e => status(e.message, true)), 200);
}
function settingsActive() { return Boolean($('sxSave')); }

function settingsRender() {
  const s = settingsUi, st = s.state, machine = s.scope === 'machine';
  const page = st.pages.find(p => p.id === s.page) || st.pages[0];
  const title = page.id === 'setup' ? (machine ? 'Machine defaults' : 'Project setup') : page.title;
  const subtitle = page.id === 'setup' && machine ? 'Use these settings for new projects on this computer.' : page.subtitle;
  $('main').innerHTML = `<div class="bar"><div><h1>Settings</h1><span id="sxState"></span></div>
    <div class="actions"><div class="sx-seg" role="group" aria-label="Settings scope">
      <button id="sxProject" aria-pressed="${!machine}" title="Shared with this project">Project</button>
      <button id="sxMachine" aria-pressed="${machine}" title="This computer only">Machine</button></div>
    <button id="sxImport" title="Preview a portable project file before using it">Import…</button>
    <button id="sxExport" title="Write portable choices without machine details">Export…</button>
    <button id="sxReload" title="Read both files again">Reload</button>
    <button id="sxRevert">Revert</button>
    <button class="primary" id="sxSave" title="Ctrl+S">Save changes</button></div></div>
    <div class="sx-layout"><div class="sx-pages" role="navigation" aria-label="Settings pages">
    ${st.pages.map(p => `<button data-page="${esc(p.id)}" ${p.id === page.id ? 'aria-current="page"' : ''}>${esc(p.title)}</button>`).join('')}
    </div><div class="sx-body"><h2>${esc(title)}</h2><p>${esc(subtitle)}</p><div id="sxPage"></div></div></div>`;
  const body = $('sxPage');
  const groups = page.groups.filter(g => machine || !g.machine);
  body.innerHTML = groups.map(g => `<section>${g.title ? '<h3>'+esc(g.title)+'</h3>' : ''}
    ${g.fields.map(settingsRow).join('')}</section>`).join('');
  if (page.id === 'setup') body.insertAdjacentHTML('beforeend', settingsSetup());
  if (page.id === 'memory') body.insertAdjacentHTML('afterbegin', settingsResources());
  if (page.id === 'effective') body.innerHTML = settingsEffective();
  if (page.id === 'diagnostics') body.innerHTML = settingsDiagnostics();
  if (page.id === 'review') body.innerHTML = settingsReviewPage();
  if (page.note) body.insertAdjacentHTML('beforeend', `<p class="sx-meta sx-note">${esc(page.note)}</p>`);
  settingsWire(page.id);
  settingsPaint();
}
function settingsRow(key) {
  const f = settingsUi.state.fields[key], value = settingsUi.values[key] ?? '';
  const control = f.choices.length
    ? `<select id="sx-${esc(key)}" data-key="${esc(key)}"><option value=""></option>${f.choices.map(([v, label]) =>
        `<option value="${esc(v)}" ${v === value ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select>`
    : `<input id="sx-${esc(key)}" data-key="${esc(key)}" value="${esc(value)}" autocomplete="off" spellcheck="false">`;
  return `<div class="sx-row"><div><label for="sx-${esc(key)}">${esc(f.title)}</label>
    <small id="sxh-${esc(key)}">${esc(f.help)}</small></div>
    <div class="sx-ctl">${control}${f.unit ? '<span>'+esc(f.unit)+'</span>' : ''}
    <button class="sx-reset" data-reset="${esc(key)}" aria-label="Reset ${esc(f.title)}" title="Remove this override">↺</button></div></div>`;
}
function settingsSetup() {
  const s = settingsUi;
  return `<section><h3>Preset measurements</h3><div id="sxMetrics"></div></section>
    <section><h3>Start from this preset</h3>
    <p>Create a folder inside this project. A starter project runs with the selected preset and profile.
    A sample holds synthetic observations and a review protocol. Neither changes thresholds for existing results.</p>
    <div class="sx-form"><label>New folder<input id="sxFolder" placeholder="Folder name" value="${esc(s.created?.next || '')}"></label>
    <button id="sxSample">Sample CSV</button><button id="sxStarter" class="primary">New project</button></div>
    <p class="sx-meta" id="sxCreated"></p></section>${settingsResources()}`;
}
function settingsResources() {
  const h = settingsUi.hardware?.report;
  const size = n => n == null ? 'Unknown' : n >= 2**30 ? (n/2**30).toFixed(1)+' GiB' : (n/2**20).toFixed(0)+' MiB';
  const cards = h ? [['Available CPUs', h.cpu.count ?? 'Unknown'], ['Usable RAM', size(h.memory.effective_bytes)],
    ['Visible GPUs', h.gpus.count ?? 'Unknown'], ['Free storage', size(h.cache.free_bytes)]] :
    [['This machine', settingsUi.probing ? 'Checking…' : 'Not checked']];
  return `<section id="sxResources"><div class="bar"><h3 class="sx-h">This machine</h3>
    ${settingsUi.page !== 'diagnostics' ? '<button data-page="diagnostics">Diagnostics</button>' : ''}</div>
    <div class="sx-cards">${cards.map(([k, v]) => `<div><small>${esc(k)}</small><b>${esc(v)}</b></div>`).join('')}</div></section>`;
}
function settingsEffective() {
  return `<section><label>Filter<input type="search" id="sxFilter" placeholder="Filter by setting, value or source" value="${esc(settingsUi.filter)}" aria-label="Filter effective settings"></label>
    <div class="scroll sx-tall"><table aria-label="Resolved settings"><thead><tr><th>Setting</th><th>Effective value</th><th>Source</th><th></th></tr></thead>
    <tbody id="sxEffective"></tbody></table></div>
    <p class="sx-meta">Values include this machine's limits and environment variables. Reset clears an override in the ${esc(settingsUi.scope)} draft.</p></section>`;
}
function settingsDiagnostics() {
  const d = settingsUi.hardware, h = d?.report;
  if (!h) return settingsResources() + `<section><button id="sxProbe" ${settingsUi.probing ? 'disabled' : ''}>${settingsUi.probing ? 'Checking…' : 'Check now'}</button></section>`;
  const size = n => n == null ? 'Unknown' : (n/2**30).toFixed(1) + ' GiB';
  const rows = [['Runtime', d.runtime], ['Python', h.python],
    ...h.gpus.devices.map((g, i) => [`GPU ${i+1}`, (g.model || 'Unknown model') + ' · ' + size(g.memory_bytes)]),
    ['Physical memory', size(h.memory.physical_bytes)], ['Cache directory', h.cache.status],
    ['Bubblewrap', h.tools.bwrap ? 'Available' : 'Missing'],
    ['Slurm commands', Object.entries(h.tools).filter(([k, v]) => v && k !== 'bwrap').map(([k]) => k).join(', ') || 'None']];
  const table = list => '<table><tbody>' + list.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('') + '</tbody></table>';
  return settingsResources() + `<section><div class="bar"><h3 class="sx-h">Hardware and tools</h3>
    <button id="sxProbe" ${settingsUi.probing ? 'disabled' : ''}>${settingsUi.probing ? 'Checking…' : 'Check again'}</button></div>
    ${d.note ? '<p class="sx-err">'+esc(d.note)+'</p>' : ''}${table(rows)}</section>
    <section><h3>Python packages</h3>${table(Object.entries(h.packages).map(([k, v]) =>
      [k, v.launchable ? (v.version || 'Found') : 'Not installed']))}</section>`;
}
function settingsReviewPage() {
  const r = settingsUi.review, last = settingsUi.lastReview;
  const field = (key, name, hint) => `<label>${esc(name)}<input id="sxr-${key}" value="${esc(r[key] || '')}" placeholder="${esc(hint)}"></label>`;
  return `<section><h3>Files inside this project</h3>
    ${field('source', 'Observations', 'A saved run, report.json or a CSV file')}
    ${field('protocol', 'Review protocol', 'A versioned review.json file')}
    ${field('out', 'HTML report', 'A new file, such as review.html')}
    <button class="primary" id="sxReview">Create report</button></section>
    ${last ? `<section><h3>Last review</h3><table><tbody>
      <tr><td>Status</td><td>${esc(last.status)}</td></tr><tr><td>Methods</td><td>${esc(last.baseline)} and ${esc(last.candidate)}</td></tr>
      <tr><td>Cases compared</td><td>${esc(last.cases)}</td></tr><tr><td>Report</td><td>${esc(last.path)}</td></tr></tbody></table>
      ${last.issues.length ? '<p class="sx-err">'+esc(last.issues.join('  '))+'</p>' : ''}</section>` : ''}`;
}

function settingsPaint() {
  const s = settingsUi, v = s.view;
  if (!v || !settingsActive()) return;
  for (const [key, info] of Object.entries(v.fields)) {
    const control = $('sx-' + key);
    if (!control) continue;
    const local = s.values[key] != null && String(s.values[key]).trim() !== '';
    if (control.tagName === 'SELECT') control.options[0].textContent = (local ? 'Inherit · ' : '') + info.inherited;
    else control.placeholder = info.inherited;
    control.classList.toggle('sx-bad', Boolean(info.error));
    control.setAttribute('aria-invalid', Boolean(info.error));
    control.title = `${key}\nEffective value: ${info.effective}\nSource: ${info.source}`;
    const hint = $('sxh-' + key);
    hint.textContent = info.error || info.hint;
    hint.className = info.error ? 'sx-warn' : '';
    control.parentElement.querySelector('[data-reset]').disabled = !local && !info.error;
  }
  if ($('sxMetrics')) {
    const preset = s.state.presets[v.preset];
    const dir = {higher: 'Higher is better', lower: 'Lower is better', increasing: 'Increasing'};
    $('sxMetrics').innerHTML = `<p>${esc(preset.title)} · ${esc(s.state.profiles[v.profile].title)} profile</p>
      <table><thead><tr><th>Role</th><th>Column</th><th>Unit</th><th>Direction</th></tr></thead><tbody>
      ${Object.entries(preset.metrics).map(([role, m]) => `<tr title="${esc(m.description)}"><td>${esc(role)}</td>
        <td>${esc(m.column)}</td><td>${esc(m.unit)}</td><td>${esc(dir[m.direction] || m.direction)}</td></tr>`).join('')}
      </tbody></table><p class="sx-meta">Match by ${esc(preset.match.join(' · '))}</p>`;
    if (!$('sxFolder').value) $('sxFolder').placeholder = v.preset + '-study';
  }
  if ($('sxEffective')) settingsEffectiveRows();
  settingsMark();
}
function settingsEffectiveRows() {
  const q = settingsUi.filter.toLowerCase();
  $('sxEffective').innerHTML = settingsUi.view.effective.filter(r =>
    !q || [r.key, r.title, r.value, r.source].join(' ').toLowerCase().includes(q)).map(r =>
    `<tr title="${esc(r.title + (r.requested ? '\nRequested: ' + r.requested : ''))}"><td>${esc(r.key)}</td>
     <td>${esc(r.value)}${r.requested ? ' <em>· requested '+esc(r.requested)+'</em>' : ''}</td>
     <td class="${r.local ? 'sx-local' : ''}">${esc(r.source)}</td>
     <td>${r.local ? `<button class="sx-reset" data-reset="${esc(r.key)}" aria-label="Reset ${esc(r.title)}" title="Remove this override">↺</button>` : ''}</td></tr>`).join('');
  $('sxEffective').querySelectorAll('[data-reset]').forEach(b => b.onclick = () => settingsReset(b.dataset.reset));
}

function settingsSet(key, value, now = false) {
  if (value == null || value === '') delete settingsUi.values[key]; else settingsUi.values[key] = value;
  settingsMark();
  if (!now) return settingsQueue();
  clearTimeout(settingsUi.timer);
  settingsResolve().then(fresh => fresh && settingsPaint()).catch(e => status(e.message, true));
}
function settingsReset(key) {
  const control = $('sx-' + key);
  if (control) control.value = '';
  settingsSet(key, null, true);
}
function settingsWire(page) {
  const s = settingsUi;
  document.querySelectorAll('#main [data-page]').forEach(b => b.onclick = () => {
    if (Object.keys(s.view?.errors || {}).length) {
      $('sx-' + Object.keys(s.view.errors)[0])?.focus();
      return status('Fix the highlighted setting first.', true);
    }
    s.page = b.dataset.page; status(); settingsRender();
  });
  document.querySelectorAll('#sxPage [data-key]').forEach(control => {
    control.oninput = () => settingsSet(control.dataset.key, control.value, control.tagName === 'SELECT');
  });
  document.querySelectorAll('#sxPage .sx-row [data-reset]').forEach(b => b.onclick = () => settingsReset(b.dataset.reset));
  const scope = async next => {
    if (next === s.scope) return;
    if (dirty && !confirm('Discard unsaved settings changes?')) return;
    s.scope = next;
    if (project) project.scope = next;
    s.values = {...s.state.values[next]};
    s.imported = null;
    await settingsResolve();
    settingsRender();
  };
  bind('sxProject', () => scope('project'));
  bind('sxMachine', () => scope('machine'));
  bind('sxSave', settingsSave);
  bind('sxRevert', async () => {
    s.values = {...settingsSaved()}; s.imported = null;
    await settingsResolve(); settingsRender(); status('Reverted to the saved file.');
  });
  bind('sxReload', async () => {
    if (dirty && !confirm('Discard unsaved settings changes and read both files again?')) return;
    dirty = false; await settingsLoad(); await settingsResolve(); settingsRender(); status('Reloaded both settings files.');
  });
  bind('sxImport', settingsImport);
  bind('sxExport', settingsExport);
  if (page === 'setup') {
    const create = kind => async () => {
      const preset = s.view.preset, profile = s.view.profile;
      const name = $('sxFolder').value.trim() || preset + (kind === 'sample' ? '-example' : '-study');
      const r = await api('settings-create', {kind, name, preset, profile});
      s.created = r;
      if (kind === 'sample') {
        s.review = r.review; s.lastReview = null; s.page = 'review'; settingsRender();
        status(`Created a synthetic example in ${r.path}. Ready for review.`);
      } else {
        $('sxCreated').textContent = `Created ${r.path} with ${r.files.length} files. Open it with praxic studio ${r.path}, then run: ${r.run}`;
        $('sxCreated').insertAdjacentHTML('beforeend',' <button id="sxOpenProject">Open workflow</button>');
        bind('sxOpenProject', () => openDocument('experiment',[directory,r.path,'workflow.json'].filter(Boolean).join('/')));
        status(`Created ${r.path} with the selected preset and profile.`);
      }
    };
    bind('sxSample', create('sample'));
    bind('sxStarter', create('project'));
  }
  if ($('sxFilter')) $('sxFilter').oninput = e => { s.filter = e.target.value; settingsEffectiveRows(); };
  if ($('sxProbe')) bind('sxProbe', settingsProbe);
  if (page === 'review') {
    for (const key of ['source', 'protocol', 'out']) $('sxr-' + key).oninput = e => { s.review[key] = e.target.value.trim(); };
    bind('sxReview', async () => {
      s.lastReview = await api('settings-review', s.review);
      settingsRender();
      status(`Offline report created at ${s.lastReview.path}. Open the HTML file in your browser.`);
    });
  }
}

async function settingsSave() {
  const s = settingsUi;
  if (Object.keys(s.view?.errors || {}).length) throw Error('Fix the highlighted settings before saving.');
  const r = await api('settings-save', {scope: s.scope, values: settingsClean(s.values),
    expected: s.state.revisions[s.scope], imported: s.imported?.revisions ?? null});
  s.state = r.state; s.values = {...s.state.values[s.scope]}; s.imported = null; dirty = false;
  await settingsResolve(); settingsRender();
  status(`Saved ${r.saved} settings.`);
}
function settingsDialog(title, html) {
  $('title').textContent = title;
  $('details').innerHTML = `<div class="sx-dialog">${html}</div>`;
  if (!$('modal').open) $('modal').showModal();
}
function settingsExport() {
  settingsDialog('Export portable settings', `<p>Writes profile, preset and run choices from the current draft to a
    new file inside this project. Machine limits, paths, accounts and environment variables are left out.</p>
    <div class="sx-form"><label>New file<input id="sxExportPath" value="project-settings.json"></label>
    <button class="primary" id="sxExportGo">Export</button></div>`);
  bind('sxExportGo', async () => {
    const r = await api('settings-export', {scope: settingsUi.scope, values: settingsClean(settingsUi.values),
      path: $('sxExportPath').value});
    $('modal').close();
    status(`Exported portable settings to ${r.path}.`);
  });
}
function settingsImport() {
  const s = settingsUi;
  if (s.scope !== 'project') throw Error('Import applies to project settings. Switch to Project first.');
  if (dirty && !confirm('Discard unsaved settings changes before comparing?')) return;
  settingsDialog('Compare project settings', `<p>Choose a portable settings file inside this project. Both columns
    include this machine's limits and environment settings.</p>
    <div class="sx-form"><label>Settings file<input id="sxImportPath" placeholder="shared.json"></label>
    <button id="sxCompare">Compare</button></div><div id="sxDiff"></div>`);
  bind('sxCompare', async () => {
    if (dirty) { s.values = {...settingsSaved()}; s.imported = null; dirty = false; }
    const d = await api('settings-import', {path: $('sxImportPath').value, revisions: s.state.revisions});
    const pick = Math.max(0, d.rows.findIndex(r => r.limited));
    $('sxDiff').innerHTML = `<h3>${esc(d.path)} · ${d.declared} explicit · ${d.changed} effective changes</h3>
      ${d.rows.length ? `<div class="scroll"><table aria-label="Changes after local limits"><thead><tr><th>Setting</th>
      <th>Current</th><th>After import</th><th>Source after import</th></tr></thead><tbody>
      ${d.rows.map((r, i) => `<tr tabindex="0" data-diff="${i}"><td>${esc(r.title)}</td><td>${esc(r.before)}</td>
        <td>${esc(r.after)}</td><td>${esc(r.source)}</td></tr>`).join('')}</tbody></table></div>
      <p id="sxDiffNote"></p>` : '<p>These project settings already match.</p>'}
      <p class="sx-meta">The project file changes only when you save the draft.</p>
      <button class="primary" id="sxUse" ${d.rows.length ? '' : 'disabled'}>Use as draft</button>`;
    const select = i => {
      const r = d.rows[i];
      $('sxDiff').querySelectorAll('[data-diff]').forEach(tr => tr.classList.toggle('selected', +tr.dataset.diff === i));
      $('sxDiffNote').innerHTML = `<span class="sx-meta">${esc(r.key)} · ${r.declared ?
        'In project files ' + esc(r.declared[0]) + ' → ' + esc(r.declared[1]) : 'The declaration stays the same.'}</span><br>
        <span class="${r.limited ? 'sx-err' : ''}">${esc(r.note)}</span>`;
    };
    $('sxDiff').querySelectorAll('[data-diff]').forEach(tr => {
      tr.onclick = () => select(+tr.dataset.diff);
      tr.onkeydown = e => { if (e.key === 'Enter') select(+tr.dataset.diff); };
    });
    if (d.rows.length) select(pick);
    bind('sxUse', async () => {
      s.values = {...d.values}; s.imported = {path: d.path, sha256: d.sha256, revisions: d.revisions};
      s.page = 'setup'; $('modal').close();
      await settingsResolve(); settingsRender();
      status('Imported for review. Save changes to apply.');
    });
  });
}
// Redraw hardware cards only, so a finished probe does not disturb fields being edited.
function settingsMachine() {
  if (!settingsActive()) return;
  if (settingsUi.page === 'diagnostics') return settingsRender();
  const card = $('sxResources');
  if (!card) return;
  card.outerHTML = settingsResources();
  $('sxResources').querySelectorAll('[data-page]').forEach(b => b.onclick = () => {
    settingsUi.page = b.dataset.page; status(); settingsRender();
  });
}
async function settingsProbe() {
  const s = settingsUi;
  s.probing = true;
  settingsMachine();
  try { s.hardware = await api('settings-diagnostics'); }
  catch (e) { status('Diagnostics unavailable. ' + e.message, true); }
  finally {
    s.probing = false;
    settingsMachine();
  }
}
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && settingsActive()) {
    e.preventDefault();
    settingsSave().catch(err => status(err.message, true));
  }
});
