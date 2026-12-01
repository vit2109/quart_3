import { $, api, escapeHtml, state, toast } from "./quart-core.js";

const METHODS = new Set([
  "explore", "statistics", "correlations", "anomalies", "forecast",
  "kpis", "compare", "timeseries", "pareto",
]);

const schema = (columns) => Object.fromEntries(columns.map(({ name, dtype }) => [name, dtype]));

export function savedAnalysisRequest({ method, path, options }, datasetId) {
  if (!METHODS.has(method)) return null;
  const query = path.split("?")[1];
  const dataset = state.datasetsCache.find((item) => item.id === datasetId);
  return {
    method,
    query: Object.fromEntries(new URLSearchParams(query)),
    body: options.json ?? null,
    columns: schema(state.columns),
    content_hash: dataset?.content_hash ?? null,
    sheet: dataset?.selected_sheet ?? null,
  };
}

export function prepareSavedAnalysis(analysis, datasetId, columns, signal) {
  if (!METHODS.has(analysis.method)) throw new Error("Этот способ анализа не поддерживает повторный запуск");
  const current = schema(columns);
  const previous = analysis.columns || {};
  const changes = [...new Set([...Object.keys(previous), ...Object.keys(current)])]
    .filter((name) => !Object.hasOwn(previous, name) || !Object.hasOwn(current, name) || previous[name] !== current[name]);
  if (changes.length) throw new Error(`Схема набора изменилась. Проверьте колонки: ${changes.join(", ")}`);
  const query = new URLSearchParams(analysis.query);
  return {
    method: analysis.method,
    path: `/analysis/${analysis.method}/${datasetId}${query.size ? "?" + query : ""}`,
    options: { method: "POST", json: analysis.body ?? undefined, signal },
  };
}

export function setupSavedAnalysis(execute, showSnapshot) {
  const panel = $("#savedAnalysisPanel");
  const source = $("#savedAnalysisSource");
  const choice = $("#savedAnalysisSelect");
  const info = $("#savedAnalysisInfo");
  const replay = $("#replaySavedAnalysis");
  const open = $("#openSavedAnalysis");
  const saveForm = $("#saveAnalysisForm");
  if (!panel || !source || !choice || !info || !replay || !open || !saveForm) return () => {};
  let selected = null;
  let completed = null;
  let requestNumber = 0;

  function clearSelection(message = "") {
    selected = null;
    replay.disabled = true;
    open.disabled = true;
    info.textContent = message;
  }

  async function loadView() {
    const request = ++requestNumber;
    clearSelection();
    if (!choice.value) return;
    try {
      const { data } = await api(`/datasets/${Number(source.value)}/views/${Number(choice.value)}`);
      if (request !== requestNumber) return;
      selected = data;
      const origin = data.source || {};
      info.textContent = [origin.filename, origin.sheet && `лист «${origin.sheet}»`,
        origin.content_hash && `версия ${origin.content_hash.slice(0, 12)}`].filter(Boolean).join(" · ");
      replay.disabled = !selected?.analysis;
      open.disabled = !selected?.snapshot;
    } catch (error) {
      if (request === requestNumber) clearSelection(error.message);
    }
  }

  async function loadViews() {
    const request = ++requestNumber;
    clearSelection();
    choice.disabled = true;
    choice.innerHTML = "";
    if (!source.value) return;
    try {
      const { data } = await api(`/datasets/${Number(source.value)}/views`);
      if (request !== requestNumber) return;
      const items = data.filter((item) => item.has_analysis);
      choice.innerHTML = items.map((item) =>
        `<option value="${Number(item.id)}">${escapeHtml(item.name)}</option>`).join("");
      choice.disabled = !items.length;
      if (items.length) await loadView();
      else clearSelection("Для этого набора пока нет сохранённых анализов.");
    } catch (error) {
      if (request === requestNumber) clearSelection(error.message);
    }
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) return;
    const preferred = Number(source.value) || state.selectedDatasetId;
    source.innerHTML = state.datasetsCache.map((item) =>
      `<option value="${Number(item.id)}">${escapeHtml(item.name || item.filename)}</option>`).join("");
    if (state.datasetsCache.some((item) => item.id === preferred)) source.value = String(preferred);
    void loadViews();
  });
  source.addEventListener("change", loadViews);
  choice.addEventListener("change", loadView);
  replay.addEventListener("click", () => {
    if (!selected?.analysis) return;
    const saved = selected;
    void execute(null, saved.analysis, saved.name);
  });
  open.addEventListener("click", () => {
    if (selected?.snapshot) showSnapshot(selected);
  });
  saveForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = $("#saveAnalysisName").value.trim();
    if (!completed || !name) return;
    const { datasetId, analysis, snapshot } = completed;
    const button = saveForm.querySelector("button");
    button.disabled = true;
    try {
      await api(`/datasets/${datasetId}/views`, {
        method: "POST", json: { name, mode: "analysis", analysis, snapshot },
      });
      if (completed?.analysis === analysis) saveForm.reset();
      if (panel.open && Number(source.value) === datasetId) await loadViews();
      toast(snapshot ? "Настройки анализа и результат сохранены" : "Настройки сохранены. Результат превышает лимит снимка.");
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  return (datasetId, analysis, result) => {
    const encodedSize = result && new TextEncoder().encode(JSON.stringify(result)).length;
    const snapshot = encodedSize && encodedSize <= 1_000_000 ? result : null;
    completed = analysis ? { datasetId, analysis, snapshot } : null;
    saveForm.hidden = !completed;
  };
}
