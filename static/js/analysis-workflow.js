/** Пошаговый анализ: задача → параметры → результат. */

import { $, $$, ensureActiveDataset, state, toast } from "./quart-core.js";

export function setupAnalysisWorkflow() {
  const panel = $("#panel-analysis");
  if (!panel) return;
  let step = 1;
  let hasResult = false;
  const render = () => {
    $$("[data-analysis-stage]", panel).forEach((stage) => {
      stage.hidden = Number(stage.dataset.analysisStage) !== step;
    });
    $$(".analysis-steps [data-analysis-go]", panel).forEach((button) => {
      const target = Number(button.dataset.analysisGo);
      button.disabled = target === 3 && !hasResult;
      if (target === step) button.setAttribute("aria-current", "step");
      else button.removeAttribute("aria-current");
    });
    const label = $("#analysisTaskLabel");
    const method = $("#analysisMethod")?.value;
    const selected = $$("[data-method]", panel).find((button) => button.dataset.method === method);
    if (label) label.textContent = selected?.textContent || "Параметры анализа";
  };
  $$("[data-analysis-go]", panel).forEach((button) => {
    button.addEventListener("click", () => {
      const target = Number(button.dataset.analysisGo);
      if (target === 3 && !hasResult) return;
      if (target === 2) {
        try {
          ensureActiveDataset();
          if (state.columnsLoading || state.columnsDatasetId !== state.selectedDatasetId) {
            throw new Error("Дождитесь загрузки колонок набора. При ошибке обновите список данных.");
          }
        } catch (error) {
          toast(error.message, true);
          return;
        }
      }
      step = target;
      render();
    });
  });
  $("#analysisMethod")?.addEventListener("change", render);
  document.addEventListener("quart:analysis-result", () => {
    hasResult = true;
    step = 3;
    render();
  });
  document.addEventListener("quart:dataset-changed", () => {
    hasResult = false;
    step = 1;
    render();
  });
  render();
}
