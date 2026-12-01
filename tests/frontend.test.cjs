/* Run: node --experimental-vm-modules --test tests/frontend.test.cjs */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const vm = require('node:vm');

class Element extends EventTarget {
  constructor(dataset = {}) {
    super(); this.dataset = dataset; this.attributes = new Map();
    this.innerHTML = ''; this.textContent = ''; this.value = ''; this.hidden = false;
  }
  querySelectorAll() { return []; }
  contains() { return false; }
  setAttribute(key, value) { this.attributes.set(key, value); }
  removeAttribute(key) { this.attributes.delete(key); }
  click() { this.dispatchEvent(new Event('click')); }
}

async function environment(file, { elements = {}, fetch = async () => new Response('{}') } = {}) {
  const storage = new Map();
  const document = new EventTarget();
  document.querySelector = selector => elements[selector] || null;
  document.querySelectorAll = () => [];
  const window = { __quartCharts: [] };
  const context = vm.createContext({
    console, document, window, fetch, setTimeout, clearTimeout,
    AbortController, AbortSignal, DOMException, CustomEvent, Intl, URLSearchParams,
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key),
    },
  });
  const cache = new Map();
  const loading = new Map();
  async function load(filename) {
    filename = path.resolve(filename);
    if (cache.has(filename)) return cache.get(filename);
    if (!loading.has(filename)) loading.set(filename, (async () => {
      const module = new vm.SourceTextModule(await fs.readFile(filename, 'utf8'), { context, identifier: filename });
      cache.set(filename, module);
      return module;
    })());
    return loading.get(filename);
  }
  const module = await load(`static/js/${file}`);
  // Let the VM link the entire graph once. Linking dependencies independently
  // races when sibling imports share a module or contain cycles.
  await module.link((specifier, parent) => load(path.resolve(path.dirname(parent.identifier), specifier)));
  await module.evaluate();
  const core = cache.get(path.resolve('static/js/quart-core.js')).namespace;
  return { exports: module.namespace, core, document, window, storage };
}

test('model preparation refreshes the catalogue for local mode without a login', async () => {
  const requests = [];
  const env = await environment('model-setup.js', {
    fetch: async url => {
      requests.push(url);
      return new Response(JSON.stringify({data: {status: 'ready'}}));
    },
  });
  env.exports.setupModelStatus();
  const ready = new Promise(resolve => env.document.addEventListener('quart:models-ready', resolve, {once: true}));
  env.document.dispatchEvent(new CustomEvent('quart:auth-changed'));
  await ready;
  assert.deepEqual(requests, ['/api/v1/knowledge/model-setup']);
});

test('saved analysis uses the active dataset without losing filters and rejects changed types', async () => {
  const env = await environment('saved-analysis.js');
  const body = { filters: [{ column: 'region', op: 'eq', value: 'A' }] };
  const saved = { method: 'compare', query: {}, body, columns: { region: 'String', sales: 'Int64' } };
  const schema = [{ name: 'region', dtype: 'String' }, { name: 'sales', dtype: 'Int64' }];
  const replay = env.exports.prepareSavedAnalysis(saved, 12, schema);
  assert.equal(replay.path, '/analysis/compare/12');
  assert.deepEqual(replay.options.json, body);
  assert.throws(() => env.exports.prepareSavedAnalysis(saved, 12, [
    schema[0], { name: 'sales', dtype: 'String' },
  ]), /схема набора изменилась.*sales/i);
});

function deferredFetch() {
  const pending = new Map();
  return {
    pending,
    fetch: url => new Promise(resolve => pending.set(url, data => resolve(new Response(JSON.stringify({ data }))))),
  };
}

test('late dataset columns cannot overwrite the active dataset', async () => {
  const requests = deferredFetch();
  const picker = new Element();
  const env = await environment('datasets-ui.js', { ...requests, elements: { '#columnPicker': picker } });
  env.core.state.selectedDatasetId = 1;
  const old = env.exports.loadDatasetColumns(1);
  env.core.state.selectedDatasetId = 2;
  const current = env.exports.loadDatasetColumns(2);
  requests.pending.get('/api/v1/datasets/2/columns')({ columns: [{ name: 'new', kind: 'number' }] });
  await current;
  requests.pending.get('/api/v1/datasets/1/columns')({ columns: [{ name: 'old', kind: 'string' }] });
  await old;
  assert.equal(env.core.state.columnsDatasetId, 2, picker.innerHTML);
  assert.equal(env.core.state.columns[0].name, 'new');
  assert.equal(env.core.state.columnsLoading, false);
});

test('late passport cannot replace the selected dataset passport', async () => {
  const requests = deferredFetch();
  const body = new Element();
  const env = await environment('datasets-ui.js', {
    fetch: requests.fetch,
    elements: { '#datasetPassport': new Element(), '#datasetPassportBody': body, '#passportMeta': new Element() },
  });
  env.core.state.selectedDatasetId = 1;
  const old = env.exports.loadDatasetPassport(1);
  env.core.state.selectedDatasetId = 2;
  const current = env.exports.loadDatasetPassport(2);
  const profile = { rows: 1, columns_count: 1, completeness: 1, duplicate_rows: 0 };
  requests.pending.get('/api/v1/datasets/2/profile?sample=50')({ ...profile, dataset_id: 2 });
  await current;
  const html = body.innerHTML;
  requests.pending.get('/api/v1/datasets/1/profile?sample=50')({ ...profile, dataset_id: 1 });
  await old;
  assert.equal(body.innerHTML, html);
  assert.match(body.innerHTML, /data-index-to-knowledge="2"/);
});

test('dataset with no saved filters starts with an empty filter list', async () => {
  const list = new Element();
  list.innerHTML = 'old filters';
  const env = await environment('filters.js', { elements: { '#analysisFilterList': list } });
  env.core.state.selectedDatasetId = 2;
  env.exports.restoreFilters('analysis', 'Нет фильтров', () => false);
  assert(!list.innerHTML.includes('old filters'));
  assert.match(list.innerHTML, /Нет фильтров/);
  list.innerHTML = 'old filters';
  env.storage.set('quart_filters_2_analysis', JSON.stringify({ rows: [] }));
  env.exports.restoreFilters('analysis', 'Нет фильтров', () => false);
  assert(!list.innerHTML.includes('old filters'));
});

test('quality view uses the actual backend metrics, including zero', async () => {
  const env = await environment('render-utils.js');
  const output = new Element();
  env.exports.renderQualityResult(output, { data: {
    rows: 10, columns: 2, completeness: 0, uniqueness: 0.8, duplicate_rows: 2,
    issues: [{ message: '<missing>' }],
  } });
  assert.match(output.innerHTML, />0%</);
  assert.match(output.innerHTML, />80%</);
  assert.match(output.innerHTML, /&lt;missing&gt;/);
  assert(!output.innerHTML.includes('Validity'));
});

test('zero completeness remains zero in the dataset passport', async () => {
  const env = await environment('datasets-ui.js');
  const output = new Element();
  env.exports.renderDatasetPassport(output, null, { completeness: 0, dataset_id: 1 });
  assert.match(output.innerHTML, /Заполненность<\/span><strong>0%/);
});

test('clearing one result preserves charts on other screens', async () => {
  const env = await environment('render-utils.js');
  const a = {}, b = {};
  const first = { canvas: a, destroy() { this.canvas = null; } };
  const second = { canvas: b, destroy() { this.canvas = null; } };
  env.window.__quartCharts = [first, second];
  const root = new Element(); root.contains = canvas => canvas === a;
  env.exports.releaseResultResources(root);
  assert.equal(first.canvas, null);
  assert.equal(second.canvas, b);
  assert.equal(env.window.__quartCharts.length, 1);
});

test('wizard returns to task selection and disables old result after dataset change', async () => {
  const stages = [1, 2, 3].map(value => new Element({ analysisStage: String(value) }));
  const buttons = [1, 2, 3].map(value => new Element({ analysisGo: String(value) }));
  const method = new Element(); method.value = 'statistics';
  const selected = new Element({ method: 'statistics' }); selected.textContent = 'Статистика';
  const panel = new Element();
  panel.querySelectorAll = selector => ({
    '[data-analysis-stage]': stages,
    '[data-analysis-go]': buttons,
    '.analysis-steps [data-analysis-go]': buttons,
    '[data-method]': [selected],
  }[selector] || []);
  const env = await environment('analysis-workflow.js', { elements: {
    '#panel-analysis': panel, '#analysisMethod': method, '#analysisTaskLabel': new Element(),
  } });
  env.core.state.selectedDatasetId = env.core.state.columnsDatasetId = 1;
  env.exports.setupAnalysisWorkflow();
  assert.equal(stages[0].hidden, false);
  buttons[1].click();
  assert.equal(stages[1].hidden, false);
  env.document.dispatchEvent(new CustomEvent('quart:analysis-result'));
  assert.equal(stages[2].hidden, false);
  assert.equal(buttons[2].disabled, false);
  env.document.dispatchEvent(new CustomEvent('quart:dataset-changed'));
  assert.equal(stages[0].hidden, false);
  assert.equal(stages[2].hidden, true);
  assert.equal(buttons[2].disabled, true);
});

test('caller cancellation is preserved by the API client', async () => {
  const env = await environment('quart-core.js', { fetch: (_, options) => new Promise((_, reject) => {
    options.signal.addEventListener('abort', () => reject(new DOMException('Cancelled', 'AbortError')), { once: true });
  }) });
  const controller = new AbortController();
  const request = env.exports.api('/datasets/', { signal: controller.signal });
  controller.abort();
  await assert.rejects(request, error => error.name === 'AbortError');
});

test('unified selection keeps filters, model and chosen documents', async () => {
  const env = await environment('analysis.js');
  const filters = [{ column: 'region', op: 'eq', value: 'A' }];
  const selection = env.exports.buildUnifiedSelection({
    get: key => key === 'ai_model_path' ? ' chosen.gguf ' : null,
    getAll: key => key === 'knowledge_document_ids' ? ['doc-1', 'doc-2'] : [],
  }, filters);
  assert.equal(selection.filters, filters);
  assert.equal(selection.model_path, 'chosen.gguf');
  assert.deepEqual(Array.from(selection.document_ids), ['doc-1', 'doc-2']);
});

test('failed unified calculation is visibly marked in the result', async () => {
  const env = await environment('analysis.js');
  const output = new Element();
  env.exports.renderAnalysisResult(output, { calculation_status: 'failed', calculation_error: '<bad plan>',
    answer: 'Не выполнено', dataset_id: 1, knowledge_sources: [], table_query: null });
  assert.match(output.innerHTML, /role="alert"/);
  assert.match(output.innerHTML, /&lt;bad plan&gt;/);
  assert(!output.innerHTML.includes('<bad plan>'));
});

test('saved failed report keeps its status visible when reopened', async () => {
  const env = await environment('reports.js');
  const output = new Element();
  env.exports.renderReportTables(output, { id: 1, name: 'Report', analysis_text: 'Calculation failed',
    calculation_status: 'failed', calculation_error: '<bad plan>', tables: [], knowledge_sources: [] });
  assert.match(output.innerHTML, /role="alert"/);
  assert.match(output.innerHTML, /&lt;bad plan&gt;/);
});

test('LLM diagnostics show adaptation, search fallback and a truncated answer', async () => {
  const env = await environment('quart-core.js');
  const html = env.exports.renderLlmProcess({
    inference: { adapted: true, output_truncated: true, input_tokens: 1200, output_tokens: 700, context_size: 2048, safety_tokens: 32 },
    retrieval: { mode: 'keyword', warnings: ['<vector unavailable>'], candidate_count: 20, documents: 3, returned_chunks: 5 },
  });
  assert.match(html, /1200/);
  assert.match(html, /2048/);
  assert.match(html, /автоматически адаптирован/);
  assert.match(html, /может быть неполным/);
  assert.match(html, /&lt;vector unavailable&gt;/);
  assert(!html.includes('<vector unavailable>'));
});
