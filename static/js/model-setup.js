import { $, $$, api, state, toast } from "./quart-core.js";

export function setupModelStatus() {
  const boxes = $$("[data-model-setup]");
  let loading = false;
  let timer;
  let lastStatus;

  function render(data) {
    const running = data.status === "running";
    const failed = data.status === "failed";
    const idle = data.status === "idle";
    for (const box of boxes) {
      box.hidden = !running && !failed && !idle;
      const message = $("[data-model-setup-status]", box);
      message.textContent = running ? data.message || "Подготовка моделей…"
        : failed ? data.errors?.join(" · ") || "Не удалось подготовить модели."
          : idle ? "Подготовка моделей при запуске отключена." : "";
      const retry = $("[data-retry-model-setup]", box);
      retry.hidden = !(failed || idle) || Boolean(state.user && !["admin", "analyst"].includes(state.user.role));
    }
    if (data.status === "ready" && lastStatus !== "ready") {
      document.dispatchEvent(new CustomEvent("quart:models-ready"));
    }
    lastStatus = data.status;
    if (running) timer = setTimeout(refresh, 2500);
  }

  async function refresh(method = "GET") {
    clearTimeout(timer);
    if (loading) return;
    loading = true;
    try {
      const { data } = await api("/knowledge/model-setup", { method });
      render(data);
    } catch (error) {
      if (method === "POST") toast(error.message, true);
      if (error.status === 401 || error.status === 403) render({});
      else if (lastStatus === "running") timer = setTimeout(refresh, 5000);
    } finally {
      loading = false;
    }
  }

  for (const button of $$("[data-retry-model-setup]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await refresh("POST");
      } finally {
        button.disabled = false;
      }
    });
  }
  document.addEventListener("quart:panel-shown", (event) => {
    if (["analysis", "knowledge"].includes(event.detail.panel)) void refresh();
  });
  document.addEventListener("quart:auth-changed", () => void refresh());
}
