'use strict';

const notebook = (() => {
  let state, current, pending, lastDirectory, history = [];
  const relations = ['supports', 'contradicts', 'depends_on'];
  const heading = {supports:'Supports', contradicts:'Contradicts', depends_on:'Depends on'};
  const reverse = {supports:'Supported by', contradicts:'Contradicted by', depends_on:'Required by'};
  const call = (action, data = {}) => api('study-' + action, {path:state?.path, digest:state?.digest, ...data});
  const field = (id, label, value = '') =>
    `<label>${label}<input type="text" id="${id}" value="${esc(value)}"></label>`;
  const excerpt = '<p>Study excerpt. Incoming notes, including contradictory observations, may be missing.</p>';
  const discard = () => !dirty || confirm('Discard this note draft?');

  async function load(data, key) {
    if (tab !== 'study') return;
    state = data;
    status();
    project.target = state.path;
    current = key || state.book?.entries[0]?.id;
    history = [];
    dirty = false;
    render();
    if (pending && state.book) await observation(pending);
  }

  async function open(path) {
    const data = await call('open', {path});
    await load(data);
  }

  function render() {
    const book = state.book;
    const main = $('main');
    main.innerHTML = `<div class="bar"><div><h1>${esc(book?.title || 'Research notebook')}</h1>
      <span>${esc(state.path)}${book ? ' · '+book.entries.length+' notes' : ''}</span></div>
      <div class="actions">
      ${book ? '<button id="checkStudy">Check evidence</button><button id="packStudy">Pack study</button><button id="mergeStudy">Merge</button><button id="addNote" class="primary">Add note</button>' : ''}
      </div></div>
      <div class="grid" id="studyPanel"><div>${book?.scope === 'excerpt' ? excerpt : ''}
      <section id="studyContent"></section><section id="studyTools" hidden></section></div>
      <aside><h2>Notebook files</h2>${field('studyPath','Project path',state.path)}
        <div class="actions"><button id="openBook">Open</button><button id="newBook">New study</button></div>
        <h3>Evidence and sharing</h3><div class="actions"><button id="restoreStudy">Restore archive</button>
        <button id="citationCheck">Check citation</button></div>
        <h3>About evidence</h3><p>Checks compare local file contents. A match does not establish that a conclusion is correct.</p>
      </aside></div>`;
    bind('openBook', async () => { if (discard()) await open($('studyPath').value.trim()); });
    bind('newBook', () => { if (discard()) create(); });
    bind('restoreStudy', () => { if (discard()) share('restore'); });
    bind('citationCheck', citation);
    if (!book) return create();
    bind('addNote', () => { if (discard()) edit(); });
    bind('packStudy', () => { if (discard()) share('pack'); });
    bind('mergeStudy', () => { if (discard()) share('merge'); });
    bind('checkStudy', check);
    browse();
  }

  function create() {
    dirty = false;
    $('studyContent').oninput = null;
    $('studyContent').innerHTML = `<h2>Create a study</h2>
      <p>${pending ? 'Create or open a notebook to add the selected observation.' : 'Choose a new file within the project. Existing notebooks are never overwritten.'}</p>
      <div class="fields">${field('newStudyPath','New notebook',state.book ? 'new-study.json' : state.path)}
      ${field('newStudyTitle','Study title')}</div><div class="actions"><button id="createStudy" class="primary">Create study</button>
      ${state.book ? '<button id="cancelCreate">Cancel</button>' : ''}</div>`;
    bind('createStudy', async () => {
      await load(await call('create', {path:$('newStudyPath').value.trim(),title:$('newStudyTitle').value.trim()}));
    });
    if (state.book) bind('cancelCreate', browse);
  }

  async function check() {
    if (!discard()) return;
    const active = state;
    try {
      const record = await call('check');
      if (tab !== 'study' || state !== active) return;
      state.book = record;
      browse();
      status(record.changes.length ? record.changes.length + ' changed or missing evidence references.' : 'Evidence is current.');
    } catch (error) {
      // A stale check must not leave the previous green result on the screen.
      if (tab === 'study' && state === active) {
        delete state.book.status;
        for (const note of state.book.entries) delete note.status;
        browse();
      }
      throw error;
    }
  }

  function browse() {
    dirty = false;
    $('studyContent').oninput = null;
    const book = state.book;
    $('studyContent').innerHTML = `<div class="bar"><h2>Notes</h2><div class="fields">
      <input id="findNote" aria-label="Search notes" type="search" placeholder="Search notes or paths">
      <select aria-label="Note kind" id="studyKind">${options(['All kinds',...state.kinds],'All kinds')}</select>
      <select aria-label="Evidence filter" id="studyFilter"><option>All notes</option>
      ${book.status ? '<option>Stale notes</option>' : ''}</select></div></div>
      <div id="noteList" class="scroll"></div><div id="noteDetail"></div>`;
    const list = () => {
      const term = $('findNote').value.toLowerCase();
      const shown = book.entries.filter(e =>
        (!$('studyKind').selectedIndex || e.kind === $('studyKind').value) &&
        (!$('studyFilter').selectedIndex || e.status === 'stale') &&
        [e.id,e.kind,e.text,...e.files.map(f=>f.path)].join(' ').toLowerCase().includes(term));
      if (!shown.some(e=>e.id===current)) current = shown[0]?.id;
      $('noteList').innerHTML = shown.length ? `<table><thead><tr><th>Note</th><th>Kind</th><th>Statement</th><th>Evidence</th></tr></thead>
        <tbody>${shown.map(e=>`<tr class="${current===e.id?'selected':''}"><td><button data-note="${esc(e.id)}">${esc(e.id)}</button></td>
        <td>${esc(e.kind)}</td><td>${esc(e.text.slice(0,78))}</td><td>${esc(e.status || 'Unchecked')}</td></tr>`).join('')}</tbody></table>`
        : '<p>'+(book.entries.length ? 'No matching notes.' : 'Use Add note to record the first question or observation.')+'</p>';
      const note = shown.find(e=>e.id===current);
      const links = (obj,labels) => relations.filter(k=>obj[k].length).map(k=>
        `<h3>${labels[k]}</h3><div class="actions">${obj[k].map(id=>`<button data-note="${esc(id)}">${esc(id)}</button>`).join('')}</div>`).join('');
      $('noteDetail').innerHTML = note ? `<h3>${esc(note.kind)} · ${esc(note.id)}</h3><pre>${esc(note.text)}</pre>
        ${history.length ? '<button id="previousNote">Back to previous note</button>' : ''}
        ${links(note,heading)}${links(note.incoming,reverse)}
        ${note.files.length ? '<h3>Evidence snapshots</h3>'+note.files.map(f=>`<p>${esc(f.kind)} · ${esc(f.path)}</p><code>${esc(f.sha256)}</code>`).join('') : ''}
        ${note.status === 'stale' ? '<h3>Stale evidence</h3>'+note.changes.map(i=>{
          const c = book.changes[i]; return `<p>${esc(c.entry_id)} · ${esc(c.path)} · ${esc(c.reason)}</p>`;
        }).join('') : ''}` : '';
      const select = id => {
        current = id;
        $('findNote').value = '';
        $('studyFilter').selectedIndex = $('studyKind').selectedIndex = 0;
        list();
      };
      if ($('previousNote')) bind('previousNote', () => select(history.pop()));
      $('studyContent').querySelectorAll('[data-note]').forEach(button => {
        button.onclick = () => { if (current !== button.dataset.note) history.push(current); select(button.dataset.note); };
      });
    };
    $('findNote').oninput = list;
    $('studyKind').onchange = $('studyFilter').onchange = list;
    list();
  }

  function edit(initial = {}) {
    const files = [];
    const panel = $('studyContent');
    panel.innerHTML = `<div class="bar"><h2>New note</h2><button id="refreshDraft">Reload and keep draft</button></div>
      <div class="fields">${field('noteId','Note ID')}<label>Kind<select id="noteKind">${options(state.kinds,initial.text?'observation':'question')}</select></label></div>
      <label>Statement<textarea id="studyText">${esc(initial.text)}</textarea></label>
      <div class="fields">${relations.map(k=>`<label>${heading[k]}<select id="note-${k}" multiple size="3"></select></label>`).join('')}</div>
      <h3>Attach evidence</h3><p>Paths are relative to the notebook folder. Reports can include private machine details.</p>
      <div class="fields"><label>Type<select id="attachmentKind">${options(state.fileKinds,'run')}</select></label>
      ${field('attachmentPath','File path')}<button id="attachFile">Attach</button></div><div id="noteFiles"></div>
      <div class="actions"><button class="primary" id="publishNote">Append note</button><button id="cancelNote">Cancel</button></div>`;
    const chosen = key => [...$('note-'+key).selectedOptions].map(o=>o.value);
    const targets = (keep = {}) => relations.forEach(k => {
      $('note-'+k).innerHTML = state.book.entries.map(e=>
        `<option ${keep[k]?.includes(e.id)?'selected':''}>${esc(e.id)}</option>`).join('');
    });
    targets();
    dirty = Boolean(initial.text);
    panel.oninput = () => { if ($('studyText')) dirty = true; };
    bind('refreshDraft', async () => {
      const updated = await call('open');
      if (!updated.book) throw Error('Notebook missing. Restore it before appending.');
      const unchanged = id => {
        const original = state.book.entries.find(e=>e.id===id);
        const fresh = updated.book.entries.find(e=>e.id===id);
        return fresh && json({...original,incoming:null})===json({...fresh,incoming:null});
      };
      const keep = Object.fromEntries(relations.map(k=>[k,chosen(k).filter(unchanged)]));
      state = updated;
      targets(keep);
      status('Reloaded. Links to changed or missing notes were cleared. Review the draft before appending.');
    });
    const display = () => {
      $('noteFiles').innerHTML = files.map((f,i)=>`<article>${esc(f.kind)} · ${esc(f.path)}
        <button data-remove="${i}">Remove</button><br><code>${esc(f.sha256)}</code></article>`).join('');
      $('noteFiles').querySelectorAll('button').forEach(b=>b.onclick = () => { files.splice(+b.dataset.remove,1); dirty = true; display(); });
    };
    const attach = async (file, kind, expected) => {
      if (files.some(f=>f.path===file)) throw Error('Remove the existing attachment before replacing it.');
      const f = await call('attach', {file,kind});
      if (expected && expected !== f.sha256) throw Error('Report changed. Review it again before attaching.');
      files.push(f); dirty = true; display();
    };
    bind('attachFile', () => attach($('attachmentPath').value.trim(),$('attachmentKind').value));
    bind('cancelNote', () => { if (discard()) {pending = null; render();} });
    bind('publishNote', async () => {
      const id = $('noteId').value.trim();
      const data = await call('append', {id,kind:$('noteKind').value,text:$('studyText').value.trim(),files,
        ...Object.fromEntries(relations.map(k=>[k,chosen(k)]))});
      pending = null;
      await load(data,id);
      status('Note appended.');
    });
    return attach;
  }

  async function observation(data) {
    pending = data;
    if (!state?.book) return create();
    const attach = edit(data);
    const folder = state.path.slice(0,state.path.lastIndexOf('/')+1);
    if (!data.path.startsWith(folder)) throw Error('The saved run must be below the notebook folder.');
    await attach(data.path.slice(folder.length),'run',data.sha256);
    pending = null;
  }

  function citation() {
    const tools = $('studyTools');
    tools.hidden = false;
    tools.innerHTML = `<h2>Check citation</h2><div class="fields">${field('citePath','Citation JSON')}
      ${field('reportPath','Run report JSON')}<button id="verifyCitation">Verify</button></div><p>Use paths relative to the project.</p>`;
    bind('verifyCitation', async () => inspect('Citation check',await call('citation',
      {citation:$('citePath').value.trim(), report:$('reportPath').value.trim()})));
    $('citePath').focus();
  }

  function share(mode) {
    const pack = mode === 'pack', merge = mode === 'merge';
    const panel = $('studyContent');
    const chosen = state.book?.entries.find(e=>e.id===current);
    const modes = ['All notes'];
    if (chosen) modes.push(current+' and references',current+' with incoming notes and references');
    dirty = false;
    panel.innerHTML = `<h2>${pack?'Pack study':merge?'Merge notebooks':'Restore archive'}</h2>
      <p>Use paths relative to this project. Choose a new destination.</p>
      ${pack ? '<p>Notes, links, paths, hashes and source status are always shared. Review private details before sharing.</p>' :
        merge ? '<p>Evidence stays in place. Check local files after merging.</p>' :
        '<p>Confirm the sender separately. Restore outside application and Python search paths.</p>'}
      <div class="fields">
      ${pack ? '<label>Selection<select id="packScope">'+options(modes,modes[0])+'</select></label>' :
        field('studySource',merge?'Other notebook':'Archive',merge?'':'notes.pack')}
      ${field('shareDest',merge?'New notebook':pack?'New archive':'New folder',merge?'merged.json':pack?'notes.pack':'restored')}
      </div><div id="packFiles"></div>
      <div class="actions"><button id="previewShare">Preview</button><button class="primary" id="commitShare" disabled>
      ${merge?'Save merged study':pack?'Save archive':'Restore'}</button><button id="cancelShare">Cancel</button></div>
      <div id="shareSummary"></div>`;
    let token;
    const invalidate = () => {
      token = null;
      $('commitShare').disabled = true;
      $('shareSummary').textContent = 'Preview this selection before saving.';
    };
    panel.oninput = invalidate;
    if (pack) $('packScope').onchange = () => { $('packFiles').replaceChildren(); invalidate(); };
    function params() {
      if (!pack) return {source:$('studySource').value.trim()};
      const selection = $('packScope').selectedIndex;
      return {ids:selection===0 ? null : selection===1 ? [current] :
        [...new Set([current,...Object.values(chosen.incoming).flat()])],
        include:[...$('packFiles').querySelectorAll('input:checked')].map(e=>e.value)};
    }
    const preview = async () => {
      invalidate();
      const request = params();
      const data = await call(mode,request);
      if (!$('commitShare') || json(params()) !== json(request)) return;
      const s = data.summary;
      token = data.preview;
      if (pack) $('packFiles').innerHTML = '<h3>Include evidence bytes</h3>'+s.files.map(f=>
        `<label><input type="checkbox" value="${esc(f.path)}" ${f.included?'checked':''} ${f.size===null?'disabled':''}>
          ${esc(f.path)} · ${f.size===null?'Missing':f.size+' bytes'}</label>`).join('');
      const summary = merge ? s.entry_count+' distinct IDs · '+s.conflicts.length+' conflicts' :
        s.notebook.entries.length+' notes · '+s.files.filter(f=>f.included).reduce((sum,f)=>sum+f.size,0)+' evidence bytes included';
      $('shareSummary').innerHTML = `<h3>${esc(summary)}</h3>
        ${(s.notebook || s).scope==='excerpt'?excerpt:''}
        ${merge?s.conflicts.map(c=>'<p>'+esc(c)+'</p>').join(''):s.files.map(f=>
          '<p>'+esc(f.path)+(f.included?' · Included':' · Omitted')+'</p>').join('')}
        <details><summary>Full preview</summary><pre>${esc(json(s))}</pre></details>`;
      $('commitShare').disabled = Boolean(s.conflicts?.length);
    };
    bind('previewShare',preview);
    bind('cancelShare',render);
    bind('commitShare', async () => {
      if (!token) throw Error('Preview first.');
      const saved = await call(mode,{...params(),preview:token,destination:$('shareDest').value.trim()});
      if (pack) { render(); status('Archive saved to '+saved.archive); }
      else { await load(saved); await check(); }
    });
    if (pack) return preview();
  }

  return {observation, start:async () => {
    pending = null;
    const path = project.target || (directory === lastDirectory && state?.path) || 'study.json';
    lastDirectory = directory;
    try { await open(path); }
    catch (error) {
      state = {path, book:null};
      render();
      status(error.message,true);
    }
  }};
})();
async function studyView() { await notebook.start(); }
async function studyObservation(data) { await notebook.observation(data); }
