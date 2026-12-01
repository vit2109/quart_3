/** База знаний: отдельный модуль UI без изменения логики других вкладок. */

function q() {
  return window.__quart || {};
}

function $(sel, root = document) {
  return root.querySelector(sel);
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setResult(el, message, isError = false) {
  if (!el) return;
  el.innerHTML = `<p class="${isError ? "result-error" : "result-placeholder"}">${escapeHtml(message)}</p>`;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds)) return "";
  const total = Math.max(0, Math.round(seconds));
  return total < 60 ? `${total} с` : `${Math.floor(total / 60)} мин ${total % 60} с`;
}

function sourceLocation(metadata) {
  const meta = metadata || {};
  const row = meta.row_number;
  const rows = row == null ? "" : meta.row_end > row ? `строки ${row}–${meta.row_end}` : `строка ${row}`;
  const date = meta.document_date ? `дата документа ${meta.document_date}` : "";
  return [meta.section_title, meta.page_number ? `стр. ${meta.page_number}` : "", rows, date]
    .filter(Boolean).join(" · ");
}

function runStatus(run, fallback) {
  const pending = ["queued", "pending"].includes(run.status);
  const seconds = run.duration_seconds ?? (Date.now() - Date.parse(run.started_at || run.created_at)) / 1000;
  const elapsed = formatDuration(seconds);
  const { current, total } = run.progress || {};
  const counted = Number.isFinite(current) && Number.isFinite(total) && total > 0;
  const message = pending ? "В очереди" : run.progress?.message || fallback;
  const info = [message, counted ? `${current} из ${total} фрагментов` : "", elapsed].filter(Boolean).join(" · ");
  const bar = counted ? ` max="${total}" value="${current}"` : "";
  return `<p class="result-meta">${escapeHtml(info)}</p><progress aria-label="Ход выполнения"${bar}></progress>`;
}

const chunkPageSize = 30;
let chunkOffset = 0;
let chunkRequest = 0;

async function refreshStats() {
  const box = $("#knowledgeStats");
  if (!box) return;
  try {
    const statsRes = await q().api("/knowledge/stats");
    const d = statsRes?.data || {};
    const healthLabel = d.vector?.error
      ? `<span class="result-error">Векторный индекс недоступен: ${escapeHtml(d.vector.error)}</span>`
      : "";
    box.innerHTML =
      `<span>Документов: <strong>${d.documents ?? 0}</strong></span>` +
      `<span>Фрагментов: <strong>${d.chunks?.chunks_total ?? 0}</strong></span>` +
      `<span>Векторов: <strong>${d.vector?.vector_count ?? "—"}</strong></span>` +
      healthLabel;
  } catch (err) {
    box.innerHTML = `<span class="result-error">${escapeHtml(err.message)}</span>`;
  }
}

async function loadDocuments() {
  const list = $("#knowledgeDocList");
  const filter = $("#knowledgeDocFilter");
  if (!list) return;
  list.innerHTML = `<li class="empty">Загрузка…</li>`;
  try {
    const res = await q().api("/knowledge/documents");
    const items = res?.data || [];
    if (filter) {
      const prev = filter.value;
      filter.innerHTML =
        `<option value="">Все документы</option>` +
        items
          .map(
            (d) =>
              `<option value="${escapeHtml(d.id)}">${escapeHtml(d.title || d.id)} (${d.chunk_count || 0})</option>`
          )
          .join("");
      if (prev) filter.value = prev;
    }
    const searchDoc = $("#knowledgeSearchDoc");
    if (searchDoc) {
      const prev = searchDoc.value;
      searchDoc.innerHTML =
        `<option value="">Во всей базе знаний</option>` +
        items.filter((d) => d.chunk_count > 0).map((d) => `<option value="${escapeHtml(d.id)}">${escapeHtml(d.title || d.id)}</option>`).join("");
      if (prev) searchDoc.value = prev;
    }
    if (!items.length) {
      list.innerHTML = `<li class="empty">Документов пока нет</li>`;
      return;
    }
    list.innerHTML = items
      .map(
        (d) => {
          const dsId = d.extra?.dataset_id ?? d.dataset_id;
          const dsLink = dsId
            ? `<button type="button" class="btn-sm btn-ghost" data-open-dataset="${escapeHtml(String(dsId))}">Набор #${escapeHtml(String(dsId))}</button>`
            : "";
          const status = d.index_status === "running" ? "Индексация выполняется"
            : d.index_status === "failed" ? (d.chunk_count > 0 ? "Ошибка переиндексации · прежние фрагменты доступны" : "Ошибка индексации")
              : d.chunk_count > 0 ? "Готов к поиску" : "Ожидает индексации";
          const details = [status, d.chunk_count ? `${d.chunk_count} фрагм.` : "",
            formatDuration(d.index_duration_seconds), sourceLocation(d),
            d.extra?.requires_ocr ? "Часть страниц требует распознавания" : "",
            d.extra?.chunks_truncated || d.extra?.truncated || d.extra?.rows_truncated ? "Индекс создан для части документа" : "",
          ].filter(Boolean).join(" · ");
          return `
      <li>
        <div>
          <strong>${escapeHtml(d.title || d.id)}</strong>
          <div class="meta">${escapeHtml(d.filename || "")} · ${escapeHtml(details)} ${dsLink}</div>
          ${d.index_error ? `<p class="result-error">${escapeHtml(d.index_error)}</p>` : ""}
        </div>
        <div class="list-actions">
          <button type="button" class="btn-sm" data-list-doc="${escapeHtml(d.id)}"${d.chunk_count ? "" : " disabled"}>Фрагменты</button>
          <button type="button" class="btn-sm" data-reindex-doc="${escapeHtml(d.id)}"${d.index_status === "running" ? " disabled" : ""}>${d.chunk_count ? "Переиндексировать" : "Индексировать"}</button>
          <button type="button" class="btn-sm btn-danger" data-del-doc="${escapeHtml(d.id)}">Удалить</button>
        </div>
      </li>`;
        }
      )
      .join("");
  } catch (err) {
    list.innerHTML = `<li class="empty">${escapeHtml(err.message)}</li>`;
  }
}

async function loadChunks(offset = chunkOffset) {
  const list = $("#knowledgeChunkList");
  const count = $("#knowledgeChunkCount");
  const docId = $("#knowledgeDocFilter")?.value || "";
  const query = $("#knowledgeChunkQuery")?.value?.trim() || "";
  if (!list) return;
  const request = ++chunkRequest;
  const pages = $("#knowledgeChunkPages");
  if (pages) pages.hidden = true;
  list.innerHTML = `<li class="empty">Загрузка…</li>`;
  try {
    const params = new URLSearchParams({ limit: String(chunkPageSize), offset: String(offset) });
    if (docId) params.set("document_id", docId);
    if (query) params.set("q", query);
    const res = await q().api(`/knowledge/chunks?${params}`);
    if (request !== chunkRequest) return;
    const data = res?.data || {};
    const items = data.items || [];
    const total = data.total ?? items.length;
    if (!items.length && offset > 0) return loadChunks(Math.max(0, offset - chunkPageSize));
    chunkOffset = offset;
    if (count) count.textContent = items.length ? `${offset + 1}–${offset + items.length} из ${total}` : "0";
    if (pages) {
      pages.hidden = total <= chunkPageSize;
      $("#knowledgeChunkPrev").disabled = offset === 0;
      $("#knowledgeChunkNext").disabled = offset + items.length >= total;
    }
    if (!items.length) {
      list.innerHTML = `<li class="empty">Фрагменты не найдены</li>`;
      return;
    }
    list.innerHTML = items
      .map(
        (c) => `
      <li>
        <div>
          <strong>${escapeHtml(c.document_title || c.id)}</strong>
          <div class="meta">${escapeHtml([c.metadata?.filename, sourceLocation(c.metadata), `${c.char_count || 0} симв.`].filter(Boolean).join(" · "))}</div>
          <p class="chunk-preview">${escapeHtml((c.text || "").slice(0, 180))}${(c.text || "").length > 180 ? "…" : ""}</p>
        </div>
        <div class="list-actions">
          <button type="button" class="btn-sm" data-edit-chunk="${escapeHtml(c.id)}">Изменить</button>
          <button type="button" class="btn-sm btn-danger" data-del-chunk="${escapeHtml(c.id)}">Удалить</button>
        </div>
      </li>`
      )
      .join("");
  } catch (err) {
    if (request === chunkRequest) list.innerHTML = `<li class="empty">${escapeHtml(err.message)}</li>`;
  }
}

function renderSearchResults(data) {
  const out = $("#knowledgeSearchOutput");
  const results = data?.results || [];
  out.innerHTML = (q().renderLlmProcess?.(data) || "") +
    (results.length ? results.map(renderSearchHit).join("") : '<p class="result-placeholder">Ничего не найдено</p>');
}

function renderSearchHit(r) {
  const meta = r.metadata || {};
  return `
    <div class="search-hit">
      <p class="result-meta">${escapeHtml([meta.document_title || meta.filename || r.id, sourceLocation(meta)].filter(Boolean).join(" · "))}</p>
      <p>${escapeHtml(r.text || "")}</p>
    </div>`;
}

function renderTableEvidence(table) {
  if (!table) return "";
  const columns = table.columns || [];
  const rows = table.rows || [];
  const period = table.plan?.period;
  const snapshot = table.source_snapshot || {};
  const coverage = [
    snapshot.file && snapshot.file !== table.title ? snapshot.file : "",
    snapshot.sheet ? `лист «${snapshot.sheet}»` : "",
    period ? `«${period.column}»: ${period.start} — ${period.end} включительно` : "",
    `строк после отбора: ${table.filtered_rows} из ${table.source_rows}`,
  ].filter(Boolean);
  const head = columns.map(column => `<th scope="col">${escapeHtml(column)}</th>`).join("");
  const cells = rows.map(row => `<tr>${columns.map(column =>
    `<td>${escapeHtml(q().formatCell?.(row[column]) ?? (row[column] ?? "—"))}</td>`
  ).join("")}</tr>`).join("");
  return `<div class="search-hit">
    <h3>[${escapeHtml(table.source_id)}] ${escapeHtml(table.title || snapshot.file || "Расчёт по таблице")}</h3>
    <p class="result-meta">${escapeHtml(coverage.join(" · "))}</p>
    ${table.result_truncated ? `<p class="result-meta">Показано ${rows.length} из ${escapeHtml(table.total_rows)} строк результата.</p>` : ""}
    ${rows.length ? `<div class="table-scroll"><table class="data-table"><thead><tr>${head}</tr></thead><tbody>${cells}</tbody></table></div>`
      : '<p class="result-placeholder">По заданным условиям строки не найдены.</p>'}
    <details class="search-raw-details"><summary>Условия расчёта</summary><p>${escapeHtml(table.explanation || "")}</p></details>
  </div>`;
}

function renderAskResult(data) {
  const out = $("#knowledgeSearchOutput");
  const sources = (data?.sources || [])
    .map((s) => {
      const neighbors = s.section_context;
      const surrounding = neighbors ? `<details class="search-raw-details"><summary>Контекст раздела или страницы</summary>
        ${neighbors.before ? `<p><strong>До фрагмента</strong><br>${escapeHtml(neighbors.before)}</p>` : ""}
        ${neighbors.after ? `<p><strong>После фрагмента</strong><br>${escapeHtml(neighbors.after)}</p>` : ""}
      </details>` : "";
      return `<li><strong>[${escapeHtml(s.source_id || String(s.rank))}] ${escapeHtml(s.document_title || s.chunk_id)}</strong>${sourceLocation(s) ? ` · ${escapeHtml(sourceLocation(s))}` : ""} — ${escapeHtml(s.excerpt || s.preview || "")}${surrounding}</li>`;
    })
    .join("");
  const hits = data?.search?.results || [];
  const rawBlock =
    hits.length > 0
      ? `<details class="search-raw-details"${data.llm_status === "failed" || data.llm_status === "timeout" ? " open" : ""}><summary>Найденные фрагменты (${hits.length})</summary>${hits.map(renderSearchHit).join("")}</details>`
      : "";
  const caption = data.llm_status === "clarification_needed" ? "Нужно уточнение" :
    data.table_result && !sources ? "Расчёт по исходной таблице" :
    data.llm_status === "failed" || data.llm_status === "timeout" ? "Найденные источники" : "Ответ по источникам";
  out.innerHTML =
    `<p class="result-meta">${caption}</p>` +
    ([data.model, formatDuration(data.duration_seconds)].some(Boolean)
      ? `<p class="result-meta">${escapeHtml([data.model, formatDuration(data.duration_seconds)].filter(Boolean).join(" · "))}</p>`
      : "") +
    (data.result_warning ? `<p class="result-warning" role="status">${escapeHtml(data.result_warning)}</p>` : "") +
    ((data.pipeline?.warnings || []).map(warning => `<p class="result-warning" role="status">${escapeHtml(warning)}</p>`).join("")) +
    (data.pipeline?.search_query && data.pipeline.search_query !== data.query && data.search
      ? `<p class="result-meta">Поисковый запрос: ${escapeHtml(data.pipeline.search_query)}</p>` : "") +
    (q().renderLlmProcess?.(data) || "") +
    (data.answer ? `<article class="ai-narrative">${escapeHtml(data.answer)}</article>` : "") +
    renderTableEvidence(data.table_result) +
    (sources ? `<ul class="insights-list">${sources}</ul>` : "") +
    rawBlock;
}

async function pollSearchAnswer(jobId, out, timeoutSeconds) {
  const deadline = Date.now() + (timeoutSeconds + 300) * 1000;
  for (;;) {
    const response = await q().api(`/knowledge/search-jobs/${encodeURIComponent(jobId)}`, { timeoutMs: 60000 });
    const run = response?.data || {};
    if (run.status === "completed") return { ...(run.result || {}), duration_seconds: run.duration_seconds };
    if (run.status === "failed") throw new Error(run.error || "Обработка запроса завершилась с ошибкой");
    if (out) out.innerHTML = runStatus(run, "Ожидание обработки запроса");
    if (Date.now() >= deadline) throw new Error("Превышено время ожидания ответа.");
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

function setupDropzone() {
  const zone = $("#knowledgeDropzone");
  const input = $("#knowledgeFileInput");
  const nameEl = $("#knowledgeFileName");
  if (!zone || !input) return;
  zone.addEventListener("click", () => input.click());
  zone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => {
    if (input.files?.[0]) nameEl.textContent = input.files[0].name;
  });
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("is-dragover");
    const file = e.dataTransfer?.files?.[0];
    if (!file) return;
    const dt = new DataTransfer();
    dt.items.add(file);
    input.files = dt.files;
    nameEl.textContent = file.name;
  });
  ["dragenter", "dragover"].forEach((ev) =>
    zone.addEventListener(ev, (e) => {
      e.preventDefault();
      zone.classList.add("is-dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    zone.addEventListener(ev, (e) => {
      e.preventDefault();
      zone.classList.remove("is-dragover");
    })
  );
}

function loadKnowledgePanel() {
  return Promise.all([refreshStats(), loadDocuments(), loadChunks()]);
}

const indexTasks = new Map();

function renderIndexTasks() {
  const box = $("#knowledgeTasks");
  const history = $("#knowledgeHistoryItems");
  if (!box || !history) return;
  const all = [...indexTasks.values()].reverse();
  const active = all.filter(task => task.active);
  const completed = all.filter(task => !task.active).slice(0, 10);
  $("#knowledgeActivity").hidden = !active.length && !completed.length;
  box.hidden = !active.length;
  $("#knowledgeHistory").hidden = !completed.length;
  $("#knowledgeHistorySummary").textContent = `История индексации (${completed.length})`;
  box.innerHTML = active.map(renderIndexTask).join("");
  history.innerHTML = completed.map(renderIndexTask).join("");
}

function renderIndexTask({ label, run, active }) {
    const failed = run.status === "failed";
    const result = run.result || {};
    const summary = failed
      ? run.error || "Индексация не удалась"
      : `Индексация завершена · ${result.chunks_indexed ?? 0} фрагм.`;
    const final = [summary, formatDuration(run.duration_seconds)].filter(Boolean).join(" · ");
    return `<div class="knowledge-task"><strong>${escapeHtml(label)}</strong>${
      active ? runStatus(run, "Индексация") :
        `<p class="${failed ? "result-error" : "result-meta"}">${escapeHtml(final)}</p>`
    }</div>`;
}

async function pollKnowledgeJob(jobId, label, initial = { status: "pending" }) {
  if (indexTasks.has(jobId)) return;
  const task = { label, run: initial, active: true };
  indexTasks.set(jobId, task);
  renderIndexTasks();
  let errors = 0;
  while (errors < 5) {
    try {
      const { data: run } = await q().api(`/jobs/runs/${encodeURIComponent(jobId)}`);
      errors = 0;
      task.run = run;
      task.active = !["completed", "failed"].includes(run.status);
      renderIndexTasks();
      if (!task.active) {
        await loadKnowledgePanel();
        return;
      }
    } catch {
      errors++;
    }
    await new Promise((r) => setTimeout(r, 2500));
  }
  indexTasks.delete(jobId);
  renderIndexTasks();
  q().toast("Не удалось получить статус индексации. Обновите список документов.", true);
}

async function restoreIndexTasks() {
  try {
    const { data } = await q().api("/jobs/runs?limit=30");
    for (const run of [...data].reverse()) {
      if (!["knowledge_ingest", "knowledge_reindex", "knowledge_ingest_dataset"].includes(run.job_type) || indexTasks.has(run.id)) continue;
      const payload = run.payload || {};
      const label = payload.filename || (payload.dataset_id ? `Датасет #${payload.dataset_id}` : "Переиндексация документа");
      if (["completed", "failed"].includes(run.status)) {
        indexTasks.set(run.id, { label, run, active: false });
      } else {
        void pollKnowledgeJob(run.id, label, run);
      }
    }
    renderIndexTasks();
  } catch {
    // У читателя базы знаний нет доступа к очереди индексации.
  }
}

async function updateModelField() {
  const field = $("#knowledgeModelField");
  if (!field) return;
  field.hidden = !$("#knowledgeSearchWithLlm").checked;
  const select = $("#knowledgeModelSelect");
  const refresh = $("#refreshKnowledgeModels");
  refresh.hidden = field.hidden;
  if (field.hidden || select.disabled) return;
  const hint = $("#knowledgeModelHint");
  select.disabled = true;
  refresh.disabled = true;
  try {
    const { data: models } = await q().api("/knowledge/models");
    const current = select.value;
    select.options.length = 1;
    for (const model of models) {
      const label = `${model.label || model.name} · ${model.type === "gguf" ? "GGUF" : "Transformers"}`;
      select.add(new Option(label, model.path));
    }
    if (models.some(model => model.path === current)) select.value = current;
    hint.textContent = models.length ? "" : "Локальные модели для выбора не найдены.";
  } catch {
    hint.textContent = "Список моделей недоступен. Можно использовать настройки сервера.";
  } finally {
    select.disabled = false;
    refresh.disabled = false;
  }
}

async function submitDatasetIndex(datasetId) {
  const { data } = await q().api(`/knowledge/documents/ingest-dataset/${datasetId}`, {
    method: "POST", json: { background: true },
  });
  q().toast(`Датасет #${datasetId} поставлен в очередь индексации`);
  void pollKnowledgeJob(data.job_id, `Датасет #${datasetId}`);
}

function setupKnowledge() {
  if (!$("#panel-knowledge")) return;

  setupDropzone();
  $("#knowledgeSearchWithLlm")?.addEventListener?.("change", updateModelField);
  $("#refreshKnowledgeModels")?.addEventListener("click", updateModelField);
  document.addEventListener("quart:models-ready", updateModelField);

  const uploadForm = $("#knowledgeUploadForm");
  const datasetForm = $("#knowledgeDatasetForm");
  const uploadStatus = $("#knowledgeUploadStatus");
  const restricted = () => q().state?.user?.role === "viewer";
  const roleMessage = "Для добавления источников войдите под учётной записью аналитика или администратора.";
  const showUploadStatus = (message) => {
    if (!uploadStatus) return;
    uploadStatus.textContent = message;
    uploadStatus.hidden = !message;
  };
  const syncUploadAccess = () => {
    const viewer = restricted();
    const uploadButton = uploadForm?.querySelector('[type="submit"]');
    const datasetButton = datasetForm?.querySelector('[type="submit"]');
    if (uploadButton) uploadButton.disabled = viewer || uploadForm.dataset.busy === "true";
    if (datasetButton) datasetButton.disabled = viewer;
    showUploadStatus(viewer ? roleMessage : "");
  };
  document.addEventListener("quart:auth-changed", syncUploadAccess);
  syncUploadAccess();

  uploadForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    if (restricted()) {
      showUploadStatus(roleMessage);
      return;
    }
    const file = $("#knowledgeFileInput").files?.[0];
    if (!file) {
      q().toast("Выберите файл", true);
      return;
    }
    const submit = form.querySelector('[type="submit"]');
    if (submit.disabled) return;
    showUploadStatus("");
    const body = new FormData();
    body.append("file", file);
    if (form.title.value.trim()) body.append("title", form.title.value.trim());
    if (form.description.value.trim()) body.append("description", form.description.value.trim());
    if (form.elements.document_date.value) body.append("document_date", form.elements.document_date.value);
    submit.disabled = true;
    form.dataset.busy = "true";
    try {
      const { data } = await q().api("/knowledge/documents/upload?background=true", {
        method: "POST", body, timeoutMs: 600000,
      });
      void pollKnowledgeJob(data.job_id, file.name);
      form.reset();
      $("#knowledgeFileName").textContent = "Файл не выбран";
    } catch (err) {
      const message = err.status === 403 ? roleMessage :
        err.status === 401 ? "Войдите в систему, чтобы загрузить документ." : err.message;
      showUploadStatus(message);
      q().toast(message, true);
    } finally {
      delete form.dataset.busy;
      submit.disabled = restricted();
    }
  });

  datasetForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (restricted()) {
      showUploadStatus(roleMessage);
      return;
    }
    const datasetId = Number(q().state?.selectedDatasetId);
    if (!datasetId) {
      q().toast("Выберите активный набор в шапке", true);
      return;
    }
    try {
      await submitDatasetIndex(datasetId);
    } catch (err) {
      q().toast(err.message, true);
    }
  });

  $("#knowledgeSearchForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (e.target.dataset.searchBusy) return;
    const fd = new FormData(e.target);
    const query = String(fd.get("query") || "").trim();
    if (!query) {
      q().toast("Введите запрос", true);
      return;
    }
    const withLlm = Boolean($("#knowledgeSearchWithLlm")?.checked);
    e.target.dataset.searchBusy = "true";
    const submit = e.target.querySelector('[type="submit"]');
    if (submit) submit.disabled = true;
    const out = $("#knowledgeSearchOutput");
    setResult(
      out,
      withLlm
        ? "Поиск и обработка LLM… Это может занять несколько минут."
        : "Поиск…"
    );
    try {
      const res = await q().api("/knowledge/search", {
        method: "POST",
        json: {
          query,
          mode: String(fd.get("mode") || "hybrid"),
          top_k: Number(fd.get("top_k") || 6),
          document_id: $("#knowledgeSearchDoc")?.value || null,
          with_llm: withLlm,
          background: withLlm,
          model_path: withLlm ? $("#knowledgeModelSelect")?.value || null : null,
        },
        timeoutMs: 120000,
      });
      let data = res?.data || res;
      if (data.job_id) data = await pollSearchAnswer(data.job_id, out, data.llm_timeout || 900);
      if (withLlm) {
        renderAskResult(data);
      } else {
        renderSearchResults(data);
      }
    } catch (err) {
      setResult(out, err.message, true);
      if (withLlm) q().toast(err.message, true);
    } finally {
      delete e.target.dataset.searchBusy;
      if (submit) submit.disabled = false;
    }
  });

  $("#refreshKnowledge")?.addEventListener("click", async () => {
    await Promise.all([loadKnowledgePanel(), restoreIndexTasks()]);
  });

  $("#repairChroma")?.addEventListener("click", async () => {
    if (
      !confirm(
        "Пересоздать векторную БД Chroma из manifest? Это может занять несколько минут."
      )
    ) {
      return;
    }
    const btn = $("#repairChroma");
    if (btn) btn.disabled = true;
    q().toast("Восстановление Chroma… Это может занять несколько минут.", false);
    try {
      const res = await q().api("/knowledge/repair-chroma", {
        method: "POST",
        timeoutMs: 900000,
      });
      const d = res?.data || {};
      q().toast(
        `Chroma восстановлена: ${d.reindexed ?? d.vector_count ?? "—"} векторов`,
        false
      );
      await refreshStats();
      await loadDocuments();
      await loadChunks();
    } catch (err) {
      q().toast(err.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $("#knowledgeFilterBtn")?.addEventListener("click", () => loadChunks(0));
  $("#knowledgeDocFilter")?.addEventListener("change", () => loadChunks(0));
  $("#knowledgeChunkPrev")?.addEventListener("click", () => loadChunks(Math.max(0, chunkOffset - chunkPageSize)));
  $("#knowledgeChunkNext")?.addEventListener("click", () => loadChunks(chunkOffset + chunkPageSize));

  $("#knowledgeDocList")?.addEventListener("click", async (e) => {
    const fragments = e.target.closest("[data-list-doc]");
    if (fragments) {
      $("#knowledgeDocFilter").value = fragments.dataset.listDoc;
      await loadChunks(0);
      return;
    }
    const reindexBtn = e.target.closest("[data-reindex-doc]");
    if (reindexBtn) {
      const docId = reindexBtn.dataset.reindexDoc;
      try {
        reindexBtn.disabled = true;
        const { data } = await q().api(`/knowledge/documents/${encodeURIComponent(docId)}/reindex?background=true`, {
          method: "POST",
        });
        const label = reindexBtn.closest("li")?.querySelector("strong")?.textContent || "Переиндексация документа";
        await pollKnowledgeJob(data.job_id, label);
      } catch (err) {
        q().toast(err.message, true);
      } finally {
        reindexBtn.disabled = false;
      }
      return;
    }
    const dsBtn = e.target.closest("[data-open-dataset]");
    if (dsBtn) {
      const id = Number(dsBtn.dataset.openDataset);
      if (id && q().setSelectedDataset) {
        q().setSelectedDataset(id);
        q().showPanel?.("datasets");
      }
      return;
    }
    const btn = e.target.closest("[data-del-doc]");
    if (!btn) return;
    if (!confirm(`Удалить документ ${btn.dataset.delDoc} и все фрагменты?`)) return;
    try {
      await q().api(`/knowledge/documents/${btn.dataset.delDoc}`, { method: "DELETE" });
      q().toast("Документ удалён");
      await refreshStats();
      await loadDocuments();
      await loadChunks();
    } catch (err) {
      q().toast(err.message, true);
    }
  });

  $("#knowledgeChunkList")?.addEventListener("click", async (e) => {
    const editBtn = e.target.closest("[data-edit-chunk]");
    if (editBtn) {
      try {
        const id = editBtn.dataset.editChunk;
        const res = await q().api(`/knowledge/chunks/${id}`);
        const item = res?.data || res;
        $("#editChunkId").value = id;
        $("#editChunkText").value = item.text || "";
        $("#editChunkModal")?.showModal();
      } catch (err) {
        q().toast(err.message, true);
      }
      return;
    }
    const delBtn = e.target.closest("[data-del-chunk]");
    if (!delBtn) return;
    if (!confirm("Удалить фрагмент?")) return;
    try {
      await q().api(`/knowledge/chunks/${delBtn.dataset.delChunk}`, { method: "DELETE" });
      q().toast("Фрагмент удалён");
      await refreshStats();
      await loadChunks();
    } catch (err) {
      q().toast(err.message, true);
    }
  });

  const modal = $("#editChunkModal");
  $("#closeChunkModal")?.addEventListener("click", () => modal?.close());
  $("#cancelChunkModal")?.addEventListener("click", () => modal?.close());
  $("#editChunkForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("#editChunkId").value;
    const text = $("#editChunkText").value;
    try {
      await q().api(`/knowledge/chunks/${id}`, { method: "PUT", json: { text } });
      modal?.close();
      q().toast("Фрагмент обновлён");
      await loadChunks();
    } catch (err) {
      q().toast(err.message, true);
    }
  });

  document.addEventListener("quart:panel-shown", (event) => {
    if (event.detail.panel === "knowledge") {
      loadKnowledgePanel();
      restoreIndexTasks();
      updateModelField();
    }
  });

  document.addEventListener("quart:highlight-knowledge-doc", (ev) => {
    const docId = ev.detail?.documentId;
    const filter = $("#knowledgeDocFilter");
    if (docId && filter) {
      filter.value = docId;
      loadChunks(0);
    }
  });

  document.addEventListener("quart:index-dataset-knowledge", async (ev) => {
    const datasetId = ev.detail?.datasetId;
    if (!datasetId) return;
    try {
      await submitDatasetIndex(datasetId);
    } catch (err) {
      q().toast(err.message, true);
    }
  });
}

function waitForBridge() {
  if (window.__quart?.api) {
    setupKnowledge();
    return;
  }
  setTimeout(waitForBridge, 50);
}

waitForBridge();
