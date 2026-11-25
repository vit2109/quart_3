const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const vm = require('node:vm');

async function environment(api) {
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
  const context = vm.createContext({
    window: { __quart: { api, toast() {} } },
    document: { querySelector: s => elements[s] || null, querySelectorAll: () => [], addEventListener() {} },
    FormData: class { get(key) { return { query: 'оплата', mode: 'hybrid', top_k: '6' }[key]; } },
    setTimeout: resolve => resolve(), console,
  });
  await vm.runInContext(await fs.readFile('static/js/knowledge.js', 'utf8'), context);
  return { out, button, form, context, submit: () => submit({ preventDefault() {}, target: form }) };
}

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
