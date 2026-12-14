'use strict';

const queueView = (() => {
  let draft, revision, path, directory, timer, activeJob, launch, owner;
  const empty = () => ({version:1, jobs:[]});
  const field = (id, label, value='', type='text') =>
    `<label>${label}<input id="q-${id}" type="${type}" value="${esc(value)}"></label>`;
  const value = id => $('q-'+id).value.trim();
  const checked = async fn => {
    try { await fn(); } catch (e) { status(e.message,true); }
  };
  function edit(index) {
    const job = draft.jobs[index] || {};
    const limits = draft.limits || {};
    const numeric = {cores:'Cores', memory_mb:'Memory (MiB)', gpus:'GPUs', priority:'Priority',
      retries:'Retries', retry_backoff_s:'Retry delay (s)', timeout_s:'Timeout (s)'};
    $('main').innerHTML = `<div class="bar"><h1>Local queue</h1><div class="actions">
      <button id="q-save">Save plan</button><button id="q-plan">Plan</button>
      <button id="q-run" class="primary">Run queue</button></div></div>
      <section><div class="fields">${field('file','Queue plan',path)}
      <button id="q-open">Open</button><button id="q-new">New</button>
      ${field('monitor','Queue output',directory)}<button id="q-watch">Monitor</button></div></section>
      <div class="grid"><div><section><div class="bar"><h2>Jobs · ${draft.jobs.length}</h2>
      <button id="q-add">Add job</button></div>
      ${draft.jobs.length ? table(draft.jobs,index) : '<p>Add a trusted workflow or a Python experiment. Job paths are relative to the plan.</p>'}
      <h3>Capacity</h3><div id="q-limits" class="fields">
      ${field('cpu','Core limit',limits.cores,'number')}${field('ram','Memory limit (MiB)',limits.memory_mb,'number')}
      ${field('devices','GPU IDs (JSON)',limits.gpu_ids ? JSON.stringify(limits.gpu_ids) : '')}</div>
      <small>Leave limits blank to inherit local settings. Use [] to hide GPUs.</small></section>
      <section><h2>Launch settings</h2><div class="fields">
      ${field('out','New output directory',launch.out)}${field('pool','Shared pool (optional)',launch.pool)}
      ${field('resume','Resume from project directory (optional)',launch.resume)}</div>
      <p>Output and pool paths are relative to the plan. Starting the queue executes trusted code.</p>
      </section></div>
      <aside><h2>${index === undefined ? 'New job' : 'Edit job'}</h2><div id="q-job">
      ${field('id','Job ID',job.id)}<label>Type<select id="q-type">${options(['Workflow','Python script'], job.script?'Python script':'Workflow')}</select></label>
      ${field('target','Target',job.workflow || job.script)}
      ${field('dependencies','After jobs (comma separated)',(job.depends_on||[]).join(', '))}
      ${field('inputs','Script inputs (JSON)',JSON.stringify(job.inputs||[]))}
      ${entries(numeric).map(([k,label])=>field(k,label,job[k],'number')).join('')}</div>
      <div class="actions"><button id="q-apply" class="primary">Apply job</button>
      ${index === undefined ? '' : '<button id="q-remove">Remove</button>'}</div></aside></div>`;
    let pending = false;
    const pendingGuard = () => { if (pending) throw Error('Apply your job edits first.'); };
    const remember = () => {
      pendingGuard();
      if (path !== value('file')) { revision = null; path = value('file'); }
      launch = {out:value('out'),pool:value('pool'),resume:value('resume')};
      const next = {};
      if (value('cpu')) next.cores = Number(value('cpu'));
      if (value('ram')) next.memory_mb = Number(value('ram'));
      if (value('devices')) next.gpu_ids = JSON.parse(value('devices'));
      if (Object.keys(next).length) draft.limits = next;
      else delete draft.limits;
    };
    const display = i => { remember(); edit(i); };
    $('q-limits').oninput = () => dirty = true;
    $('q-job').oninput = () => { dirty = pending = true; };
    $('q-type').onchange = () => $('q-inputs').disabled = value('type') === 'Workflow';
    $('q-type').onchange();
    bind('q-apply', () => {
      const id = value('id');
      if (!id || !value('target')) throw Error('Enter a job ID and target.');
      if (draft.jobs.some((j,i)=>i!==index && j.id===id)) throw Error('Choose a unique job ID.');
      const next = {id};
      if (value('type') === 'Workflow') next.workflow = value('target');
      else {
        next.script = value('target');
        const inputs = JSON.parse(value('inputs') || '[]');
        if (!Array.isArray(inputs)) throw Error('Expected a list of input files.');
        if (inputs.length) next.inputs = inputs;
      }
      if (value('dependencies')) next.depends_on = value('dependencies').split(',').map(s=>s.trim());
      for (const k of Object.keys(numeric)) if (value(k)) next[k] = Number(value(k));
      pending = false; remember();
      if (job.id && job.id !== id) for (const j of draft.jobs) {
        if (j.depends_on) j.depends_on = j.depends_on.map(n => n===job.id ? id : n);
      }
      draft.jobs[index ?? draft.jobs.length] = next;
      dirty = true; edit();
    });
    if ($('q-remove')) bind('q-remove', () => {
      if (draft.jobs.some(j => j.depends_on?.includes(job.id))) throw Error('Remove dependencies on this job first.');
      if (confirm('Remove '+job.id+'?')) {
        pending = false; remember(); draft.jobs.splice(index,1); dirty = true; edit();
      }
    });
    bind('q-add', () => display());
    document.querySelectorAll('[data-q-index]').forEach(el => el.onclick = () => checked(()=>display(+el.dataset.qIndex)));
    const mayLeave = () => !dirty || confirm('Discard unsaved queue edits?');
    bind('q-open', () => mayLeave() && load(value('file')));
    bind('q-new', () => {
      if (mayLeave()) { path = value('file'); draft = empty(); revision = null; directory = ''; dirty = false; edit(); }
    });
    bind('q-watch', () => {
      if (mayLeave()) { directory=value('monitor'); dirty=false; return monitor(); }
    });
    bind('q-save', async () => {
      remember();
      const saved = await api('queue-save',{path,queueRevision:revision,plan:draft});
      draft = saved.plan; revision = saved.revision; dirty = false;
      edit(); status('Queue plan saved.');
    });
    const preview = async run => {
      remember();
      if (dirty || !revision) throw Error('Save the plan before reviewing it.');
      const body = {path,queueRevision:revision,...launch};
      const {plan,command} = await api('queue-plan',body);
      if (!run) return inspect('Queue plan',{command,...plan});
      const targets = plan.jobs.map(j=>j.id+' · '+(j.workflow || j.script)).join('\n');
      if (!confirm(`Execute trusted jobs?\n\n${targets}\n\nCPUs ${plan.cpu_ids} · ${plan.limits.memory_mb} MiB · GPUs ${json(plan.limits.gpu_ids)}\n\n${command}`)) return;
      const started = await api('queue-run',{...body,command});
      launch.out = 'queues/run-'+Date.now();
      directory = started.directory; activeJob = null; await monitor();
    };
    bind('q-plan',()=>preview(false));
    bind('q-run',()=>preview(true));
  }
  async function load(name) {
    const data = await api('queue-open',{path:name});
    path = name; draft = data.plan; revision = data.revision;
    dirty = false; status(); edit();
  }
  function table(jobs, index) {
    return `<div class="scroll"><table><thead><tr><th>Job</th><th>Status</th><th>Target</th><th>Cores</th><th>MiB</th><th>GPUs</th></tr></thead><tbody>
      ${jobs.map((j,i)=>`<tr class="${i===index?'selected':''}"><td><button data-q-index="${i}">${esc(j.id)}</button></td>
      <td>${esc(j.state || 'Planned')}</td><td>${esc(j.workflow || j.script)}</td>
      <td>${esc(j.cores ?? 1)}</td><td>${esc(j.memory_mb ?? 0)}</td><td>${esc(j.gpus ?? 0)}</td></tr>`).join('')}</tbody></table></div>`;
  }
  async function monitor() {
    clearTimeout(timer);
    const target = directory;
    const snapshot = await api('queue-status',{directory});
    if (tab !== 'queue' || directory !== target || project !== owner) return;
    const {jobs,state,limits} = snapshot;
    const live = ['running','paused','starting','cancelling'].includes(state);
    const running = jobs.filter(j=>j.state==='running');
    const job = jobs.find(j=>j.id===activeJob) || jobs[0];
    const resources = (name,key,total) => {
      const allocated = running.reduce((n,j)=>n+j[key],0);
      return `<label>${name} · ${allocated} / ${total}<br><progress value="${allocated}" max="${total||1}"></progress></label>`;
    };
    $('main').innerHTML = `<div class="bar"><div><h1>Queue · ${esc(state)}</h1><span>${esc(directory)}</span></div>
      <div class="actions"><button id="q-back">Queue editor</button><button id="q-refresh">Refresh</button>
      ${['running','paused'].includes(state) ? '<button id="q-toggle">'+(state==='paused'?'Continue':'Pause')+'</button><button id="q-cancel">Cancel queue</button>' : ''}
      ${!live && revision ? '<button id="q-retry">Resume</button>':''}</div></div>
      <div class="grid"><section><div class="fields">${limits ? resources('Cores','cores',limits.cores)+resources('MiB','memory_mb',limits.memory_mb)+resources('GPUs','gpus',limits.gpu_ids.length):''}</div>
      ${table(jobs,jobs.indexOf(job))}<div class="actions"><button id="q-events">Events</button>
      ${snapshot.resource_pool ? '<button id="q-pool">Shared pool</button>' : ''}</div></section>
      <aside><h2>${esc(job?.id || 'Starting…')}</h2><div class="actions">
      ${['stdout','stderr','results'].map(k => job?.[k==='results'?'output':k] ? '<button id="q-'+k+'">'+k+'</button>' : '').join('')}</div>
      ${pairs(job)}</aside></div>`;
    bind('q-back',()=>{clearTimeout(timer); edit();});
    bind('q-refresh',monitor);
    if ($('q-retry')) bind('q-retry',()=>{
      launch.resume=directory; launch.out='queues/resume-'+Date.now(); edit();
    });
    const control = async control => {
      if (control === 'cancel' && !confirm('Cancel all running and pending jobs?')) return;
      await api('queue-control',{directory,control}); status('Requested '+control); await monitor();
    };
    if ($('q-toggle')) {
      bind('q-toggle',()=>control(state==='paused'?'continue':'pause'));
      bind('q-cancel',()=>control('cancel'));
    }
    bind('q-events',()=>inspect('Attempt events',snapshot.events || []));
    if ($('q-pool')) bind('q-pool',async()=>{
      if (confirm('Inspect '+snapshot.resource_pool+'?')) inspect('Shared pool',await api('queue-pool',{directory}));
    });
    for (const stream of ['stdout','stderr','results']) {
      if ($('q-'+stream)) bind('q-'+stream,async()=>{
        const result = await api('queue-attempt',{directory,job:job.id,stream});
        if (stream==='results') inspect('Saved results',result.rows);
        else { inspect(stream,{}); $('details').textContent=result.log; }
      });
    }
    document.querySelectorAll('[data-q-index]').forEach(el=>el.onclick=()=>{
      activeJob=jobs[+el.dataset.qIndex].id; checked(monitor);
    });
    if (live) timer = setTimeout(()=>{if(tab==='queue' && $('q-refresh')) checked(monitor);},1500);
  }
  return async function queueView() {
    clearTimeout(timer);
    if (!launch || owner !== project || project.target) {
      owner = project;
      const snapshot = project.target === 'status.json' || project.target?.endsWith('/status.json');
      if (snapshot && !project.create) {
        project.monitor = true;
        project.target = project.target.slice(0,-12) || '.';
      }
      path = project.monitor ? 'batch.json' : (project.target || 'batch.json');
      directory = project.monitor ? project.target : '';
      launch = {out:'queues/run-'+Date.now(),pool:'',resume:''};
      draft = empty(); revision = null;
      if (project.monitor) { edit(); return monitor(); }
      if (project.target && !project.create) { edit(); return load(path); }
    }
    if (!revision) draft=empty();
    if (directory) { edit(); return monitor(); }
    if (revision) return load(path);
    edit();
  };
})();
