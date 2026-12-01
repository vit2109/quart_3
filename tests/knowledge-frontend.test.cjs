const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const vm = require('node:vm');

async function environment(api, uploadRole) {
  const out = { innerHTML: '' };
  const button = { disabled: false };
  let submit;
  const form = {
    dataset: {}, querySelector: () => button,
    addEventListener: (event, handler) => { if (event === 'submit') submit = handler; },
  };
  const elements = {
    '#panel-knowledge': {}, '#knowledgeSearchForm': form,
    '#knowledgeSearchOutput': out, '#knowledgeSearchWithLlm': { checked: true },
  };
  let submitUpload;
  const uploadButton = { disabled: false };
  const uploadStatus = { hidden: true };
  if (uploadRole) {
    elements["#knowledgeUploadStatus"] = uploadStatus;
    elements["#knowledgeFileInput"] = { files: [{ name: "test.txt" }] };
    elements["#knowledgeUploadForm"] = {
      title: { value: "" }, description: { value: "" }, elements: { document_date: { value: "" } },
      dataset: {}, querySelector: () => uploadButton,
      addEventListener: (event, handler) => { if (event === "submit") submitUpload = handler; },
    };
  }
  const context = vm.createContext({
    window: { __quart: { api, toast() {}, state: uploadRole ? { user: { role: uploadRole } } : {} } },
    document: { querySelector: s => elements[s] || null, querySelectorAll: () => [], addEventListener() {} },
    FormData: class { append() {} get(key) { return { query: 'оплата', mode: 'hybrid', top_k: '6' }[key]; } },
    setTimeout: resolve => resolve(), console,
  });
  await vm.runInContext(await fs.readFile('static/js/knowledge.js', 'utf8'), context);
  return { out, button, form, context, submit: () => submit({ preventDefault() {}, target: form }),
    uploadButton, uploadStatus,
    submitUpload: () => submitUpload({ preventDefault() {}, target: elements["#knowledgeUploadForm"] }) };
}

test('upload explains required roles to readers and on a server 403', async () => {
  let requests = 0;
  const api = async () => { requests++; throw Object.assign(new Error("Forbidden"), { status: 403 }); };
  const viewer = await environment(api, "viewer");
  assert.equal(viewer.uploadButton.disabled, true);
  assert.match(viewer.uploadStatus.textContent, /аналитика или администратора/);
  await viewer.submitUpload();
  assert.equal(requests, 0);

  const analyst = await environment(api, "analyst");
  await analyst.submitUpload();
  assert.equal(requests, 1);
  assert.equal(analyst.uploadStatus.hidden, false);
  assert.match(analyst.uploadStatus.textContent, /аналитика или администратора/);
});

test('background search polls progress and renders preserved hits after model timeout', async () => {
  const calls = [];
  let polls = 0;
  const env = await environment(async (url, options) => {
    calls.push({ url, options });
    if (url === '/knowledge/search') return { data: { job_id: 'job-1', llm_timeout: 1 } };
    if (++polls === 1) return { data: { status: 'running', progress: { message: 'Загрузка модели' } } };
    return { data: { status: 'completed', result: {
      llm_status: 'timeout', result_warning: 'Модель превысила лимит <test>', answer: '',
      search: { results: [{ id: 'c1', text: 'Найденный <фрагмент>' }] },
    } } };
  });
  await env.submit();
  assert.equal(calls[0].options.json.background, true);
  assert.equal(calls[0].options.json.with_llm, true);
  assert.equal(calls[1].url, '/knowledge/search-jobs/job-1');
  assert.match(env.out.innerHTML, /Найденный &lt;фрагмент&gt;/);
  assert.match(env.out.innerHTML, /Модель превысила лимит &lt;test&gt;/);
  assert.match(env.out.innerHTML, /details class="search-raw-details" open/);
  assert.equal(env.button.disabled, false);
  assert.equal(env.form.dataset.searchBusy, undefined);
});

test('duplicate submission is blocked while a model job is running', async () => {
  let release;
  let requests = 0;
  const env = await environment(async () => {
    requests++;
    return await new Promise(resolve => { release = resolve; });
  });
  const first = env.submit();
  await env.submit();
  assert.equal(requests, 1);
  assert.equal(env.button.disabled, true);
  release({ data: { answer: 'Ответ', sources: [] } });
  await first;
  assert.equal(env.button.disabled, false);
});

test('knowledge answer shows calculated rows and section evidence separately', async () => {
  const env = await environment(async () => ({ data: {
    answer: 'Звонки: 12 [T1]. Срок указан в регламенте [K1].', llm_status: 'completed',
    table_result: { source_id: 'T1', title: 'Журнал <звонков>', columns: ['Звонки'], rows: [{ Звонки: 12 }],
      source_rows: 90, filtered_rows: 12, total_rows: 1,
      plan: { period: { column: 'Дата', start: '2026-10-01', end: '2026-10-31' } } },
    sources: [{ source_id: 'K1', document_title: 'Регламент', section_context: { after: 'До <24 часов>' } }],
  } }));
  await env.submit();
  assert.match(env.out.innerHTML, /Журнал &lt;звонков&gt;/);
  assert.match(env.out.innerHTML, /2026-10-01 — 2026-10-31 включительно/);
  assert.match(env.out.innerHTML, /<td>12<\/td>/);
  assert.match(env.out.innerHTML, /Контекст раздела или страницы/);
  assert.match(env.out.innerHTML, /До &lt;24 часов&gt;/);
});
