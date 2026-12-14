'use strict';

function importLibrary() {
  const dialog = document.createElement('dialog');
  dialog.className = 'library-import';
  dialog.setAttribute('aria-labelledby', 'library-title');
  document.body.append(dialog);
  dialog.onclose = () => dialog.remove();
  const find = selector => dialog.querySelector(selector);
  let fields = {header:'', function:'solve', name:'eigen-solve'};

  function screen(title, content, buttons, submit) {
    dialog.innerHTML = `<form>
      <h2 id="library-title" tabindex="-1">${title}</h2>
      ${content}
      <pre role="alert"></pre>
      <div class="actions">${buttons}</div>
    </form>`;
    const form = find('form');
    const cancel = find('[data-close]');
    if (cancel) cancel.onclick = () => dialog.close();
    form.onsubmit = async event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(form));
      const button = find('[type=submit]');
      const label = button.textContent;
      find('[role=alert]').textContent = '';
      dialog.oncancel = e => e.preventDefault();
      for (const control of form.elements) control.disabled = true;
      button.textContent = button.dataset.busy;
      try {
        await submit(values);
      } catch (error) {
        find('[role=alert]').textContent = error.message;
      } finally {
        dialog.oncancel = null;
        for (const control of form.elements) control.disabled = false;
        button.textContent = label;
      }
    };
    dialog.scrollTop = 0;
    find('input, #library-title').focus();
  }

  function edit() {
    screen('Import a C++ library', `
      <p>Use one self-contained header with an Eigen solver. No main function, overloads, local includes or separate link step.</p>
      <code>Eigen::VectorXd solve(const Eigen::MatrixXd&amp;, const Eigen::VectorXd&amp;)</code>
      <label>Header path in this project
        <input required name="header" value="${esc(fields.header)}" placeholder="examples/imports/eigen_solve.hpp" autofocus>
      </label>
      <div class="fields">
        <label>Function name<input required name="function" value="${esc(fields.function)}"></label>
        <label>New module name<input required name="name" value="${esc(fields.name)}"></label>
      </div>
      <p>Requires g++ with C++17, Eigen 3 and nlohmann/json. Review reads the header without compiling it.</p>`,
      `<button type="button" data-close>Cancel</button>
       <button class="primary" type="submit" data-busy="Reading…">Review adapter</button>`,
      async values => {
        fields = values;
        review(await api('library-review', fields));
      });
  }

  function review(data) {
    screen('Review Eigen adapter', `
      <p>Copy <code>${esc(data.header)}</code> unchanged into <code>${esc(data.path)}</code> and build a new executable for <code>${esc(fields.function)}</code>.</p>
      <dl>
        <dt>system · input file</dt><dd><code>{"A":[[2,0],[0,3]],"b":[4,9]}</code></dd>
        <dt>solution · output file</dt><dd><code>[2,3]</code></dd>
      </dl>
      <details open><summary>Header · library.hpp</summary><pre>${esc(data.source)}</pre></details>
      <details><summary>Generated adapter.cpp</summary><pre>${esc(data.adapter)}</pre></details>
      <details><summary>Module manifest</summary><pre>${esc(json(data.manifest))}</pre></details>
      <pre>${esc(data.command)}</pre>
      <p>Compilation checks the signature and stops after ${data.timeout} seconds. The solver runs only when you run the module.</p>
      <label class="library-trust"><input required type="checkbox" name="trust">I trust this source and the local toolchain. Compilation is unsandboxed.</label>`,
      `<button type="button" data-back>Back</button>
       <button class="primary" type="submit" data-busy="Compiling…">Compile and create module</button>`,
      async () => finish(await api('library-compile', {...fields, trusted:true, sha:data.sha})));
    find('[data-back]').onclick = edit;
  }

  function finish(data) {
    const graph = tab === 'experiment';
    screen('Module created', `
      <p><code>${esc(data.path)}</code> contains the copied header, generated adapter, manifest and executable. The solver has not run.</p>
      ${graph ? '<label>System JSON path for the graph<input required name="system" value="system.json"></label>' : ''}`,
      `<button type="button" data-close>Finish</button>
       ${graph ? '<button class="primary" type="submit" data-busy="Adding…">Add to graph</button>' : ''}`,
      async values => {
        await useImported({...data, inputs:{system:values.system}});
        dialog.close();
      });
  }

  edit();
  dialog.showModal();
  return dialog;
}
