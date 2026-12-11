// /pose6d-models.html panel: upload an OBJ, generate its grasp table on the server, preview it in 3D, annotate grasps
// by hand (two surface clicks + approach), delete unusable grasps and enable the table for detection.
// API: /api/pose6d/models (realman_web_control/pose6d_models.py).
import { PreviewScene, approachFrom, type Mat4, type Vec3, type ViewGrasp } from "./pose6d_models_viewer";

export { gripperSegments } from "./pose6d_models_viewer";

type TableSummary = { passing: number; rejected: number; created_at?: string; stale?: boolean } | null;
type Job = { state: string; progress?: number; message?: string } | null;
type ModelSummary = {
  object_id: string; label: string; mesh_scale_to_m: number; configured: boolean; registered: boolean; mesh_present: boolean;
  job: Job; draft: TableSummary; enabled: TableSummary; manual?: number | null; excluded?: number | null;
};
type ModelList = { root: string; models: ModelSummary[]; pose_server_models: string[] | null };
type PreviewGrasp = {
  index: number; T_O_G: Mat4; width_m: number; score: number; entry_depth_m: number; pad_offset_m?: number;
  stage?: string; excluded?: boolean; source_id?: string;
};
type Preview = { which: string; mesh_scale_to_m: number; rejected_by: Record<string, number>; grasps: PreviewGrasp[]; draft_version?: string | null;
  width_counts?: Record<string, number> };
type ManualGrasp = { T_O_G: Mat4; width_m: number; pad_offset_m: number; feasible: boolean; reason: string; reason_text: string };
type ManualPreview = { feasible: boolean; reason_text: string; primary: ManualGrasp; neighbours: ManualGrasp[] };
type Annotation = { id: string; created_at?: string; rows?: number };
type Exclusion = { id: string; stage?: string; created_at?: string };

const REJECT_TEXT: Record<string, string> = {
  closing_blocked: "夹爪先碰到其他表面", finger_overlaps_object_when_open: "张开的手指与物体重叠", palm_object_clearance: "掌部碰到物体",
  manual_excluded: "人工删除",
};
const JOB_TEXT: Record<string, string> = { queued: "排队", running: "生成中", done: "完成", failed: "失败" };
const MANUAL_COLOR = "#2f80ed", SELECTED_COLOR = "#d6336c", EXCLUDED_COLOR = "#9aa4b2";
const HINT_SELECT = "点击夹爪线框选中，Shift 多选。";

export const MODELS_PANEL_HTML = `
  <section class="panel models-panel" id="models-panel">
    <div class="panel-title"><div><span class="eyebrow">OBJECT MODELS</span><h2>物体模型与抓取表</h2></div><button id="models-refresh" class="button ghost" type="button">刷新</button></div>
    <form id="model-upload" class="model-upload">
      <label>OBJ 文件<input id="model-file" type="file" accept=".obj" required /></label>
      <label>物体 ID<input id="model-id" pattern="[a-z0-9_]{1,48}" required placeholder="eu_plug_2" /></label>
      <label>名称<input id="model-label" placeholder="欧规插头 2" /></label>
      <label>单位<select id="model-unit"><option value="mm" selected>毫米</option><option value="cm">厘米</option><option value="m">米</option></select></label>
      <label class="check"><input id="model-replace" type="checkbox" />替换网格</label>
      <button class="button primary" type="submit">上传</button>
    </form>
    <p id="model-message" class="hint">上传 OBJ 后点"生成抓取表"，可以人工标注或删除抓取，预览确认后"启用"，下一次识别即使用。YOLO 与 WAPR 只认启动时注册的物体：新物体还需另行训练 YOLO、在 WAPR 注册网格并重启 pose6d_perception。</p>
    <div class="table-wrap"><table id="models"><thead><tr><th>物体</th><th>WAPR</th><th>生成</th><th>草稿</th><th>启用</th><th></th></tr></thead><tbody><tr><td colspan="6" class="hint">读取中…</td></tr></tbody></table></div>
    <div id="model-preview" class="model-preview" hidden>
      <div class="preview-head"><strong id="preview-title"></strong>
        <label>宽度 <select id="preview-width"><option value="">全部</option></select></label>
        <label>显示前 <input id="preview-top" type="range" min="1" max="2000" value="200" /> <span id="preview-top-value">200</span> 个</label>
        <label class="check"><input id="show-excluded" type="checkbox" checked />显示已删除</label></div>
      <div id="edit-bar" class="edit-bar">
        <button id="annotate-start" class="button ghost" type="button">人工标注</button>
        <span id="selection-info" class="hint">${HINT_SELECT}</span>
        <button id="exclude-selected" class="button ghost" type="button" disabled>删除所选</button>
        <button id="annotation-delete" class="button ghost" type="button" hidden>删除整条标注</button>
        <button id="exclude-undo" class="button ghost" type="button" disabled>撤销</button>
        <p id="edit-result" class="hint"></p>
      </div>
      <div id="annotate-bar" class="annotate-bar" hidden>
        <strong id="annotate-step"></strong>
        <label>接近角 <input id="annotate-angle" type="range" min="-180" max="180" step="5" value="0" /> <span id="annotate-angle-value">0°</span></label>
        <button id="annotate-view" class="button ghost" type="button">按当前视角</button>
        <button id="annotate-reset" class="button ghost" type="button">重选</button>
        <button id="annotate-save" class="button primary" type="button" disabled>保存标注</button>
        <button id="annotate-exit" class="button ghost" type="button">退出标注</button>
        <p id="annotate-result" class="hint"></p>
      </div>
      <canvas id="preview-canvas"></canvas>
      <p id="preview-stats" class="hint"></p>
      <details id="edit-lists" class="edit-lists"><summary id="edit-summary">人工标注 0 · 已删除 0</summary>
        <div class="edit-columns"><div><h3>人工标注</h3><ul id="annotation-list"></ul></div><div><h3>已删除</h3><ul id="excluded-list"></ul></div></div>
      </details>
    </div>
  </section>`;

export function mountModelsPanel(log: (message: string) => void) {
  const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
  const body = $("#models").querySelector("tbody")!;
  const message = $<HTMLParagraphElement>("#model-message");
  const preview = $<HTMLDivElement>("#model-preview");
  const canvas = $<HTMLCanvasElement>("#preview-canvas");
  const topInput = $<HTMLInputElement>("#preview-top");
  const showExcluded = $<HTMLInputElement>("#show-excluded");
  const widthSelect = $<HTMLSelectElement>("#preview-width");
  const editBar = $<HTMLDivElement>("#edit-bar");
  const selectionInfo = $<HTMLSpanElement>("#selection-info");
  const excludeButton = $<HTMLButtonElement>("#exclude-selected");
  const undoButton = $<HTMLButtonElement>("#exclude-undo");
  const annotationDelete = $<HTMLButtonElement>("#annotation-delete");
  const annotateBar = $<HTMLDivElement>("#annotate-bar");
  const annotateStep = $<HTMLElement>("#annotate-step");
  const angleInput = $<HTMLInputElement>("#annotate-angle");
  const saveButton = $<HTMLButtonElement>("#annotate-save");
  const resultText = $<HTMLParagraphElement>("#annotate-result");
  const editLists = $<HTMLDetailsElement>("#edit-lists");
  const annotationList = $<HTMLUListElement>("#annotation-list");
  const excludedList = $<HTMLUListElement>("#excluded-list");
  const editResult = $<HTMLParagraphElement>("#edit-result");

  let pollTimer: number | undefined;
  let listing: ModelList | undefined;
  let current: { id: string; which: string } | undefined;
  let scene: PreviewScene | undefined;
  let sceneId: string | undefined;
  let meshCache: { id: string; text: string } | undefined;
  let table: Preview | undefined;
  const selected = new Set<number>();
  let lastExcluded: string[] = [];
  let annotation: { p?: Vec3; q?: Vec3; view?: Vec3 } | undefined;
  let annotationVersion = 0;
  let previewTimer: number | undefined;
  let previewSeq = 0;
  let manualStale = false;
  let excludedStale = false;
  const jobActive = new Map<string, boolean>();   // per model: was its job queued/running at the last poll

  const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
  async function api(path: string, init?: RequestInit) {
    const response = await fetch(path, { cache: "no-store", ...init });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const errorMsg = response.status === 403
        ? "没有写权限（只读控制台或来源不被允许）"
        : payload.error || `HTTP ${response.status}`;
      throw Object.assign(new Error(errorMsg), { status: response.status });
    }
    return payload;
  }
  const post = (path: string, payload: unknown) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const remove = (path: string) => api(path, { method: "DELETE" });
  const tableText = (table: TableSummary, prefix = "") => table ? `${prefix}${table.passing} 通过${table.stale ? "（网格已变更）" : ""}` : "—";

  function render(list: ModelList) {
    listing = list;
    const active = (m: ModelSummary) => !!m.job && (m.job.state === "queued" || m.job.state === "running");
    const running = list.models.some(active);
    for (const model of list.models) {
      // A finished job rebuilt the draft: reload the open preview so its rows and draft_version are current.
      if (jobActive.get(model.object_id) && !active(model) && current?.id === model.object_id) void showPreview();
      jobActive.set(model.object_id, active(model));
    }
    body.innerHTML = list.models.length ? list.models.map((model) => {
      const wapr = list.pose_server_models === null ? `<span class="status">未知</span>`
        : list.pose_server_models.includes(model.object_id) ? `<span class="status ready">已注册</span>` : `<span class="status warn">未注册</span>`;
      const job = model.job ? `${JOB_TEXT[model.job.state] ?? escape(model.job.state)}${model.job.state === "running" ? ` ${Math.round((model.job.progress ?? 0) * 100)}%` : ""}<br><small>${escape(model.job.message)}</small>` : "—";
      const edits = [model.manual ? `人工标注 ${model.manual} 条` : "", model.excluded ? `已删除 ${model.excluded} 个` : ""].filter(Boolean).join(" · ");
      const actions = [
        `<button class="button ghost" data-action="generate" ${running || !model.mesh_present ? "disabled" : ""}>生成抓取表</button>`,
        `<button class="button ghost" data-action="annotate" ${!model.mesh_present ? "disabled" : ""}>人工标注</button>`,
        model.draft ? `<button class="button ghost" data-action="preview" data-which="draft">预览草稿</button>` : "",
        model.draft && !model.draft.stale ? `<button class="button primary" data-action="enable">启用</button>` : "",
        model.enabled ? `<button class="button ghost" data-action="preview" data-which="enabled">预览启用</button>` : "",
      ].join("");
      return `<tr data-id="${escape(model.object_id)}"><td><strong>${escape(model.label)}</strong><br><small>${escape(model.object_id)}${model.configured ? " · 配置文件" : ""}</small></td><td>${wapr}</td><td>${job}</td><td>${tableText(model.draft)}${edits ? `<br><small>${edits}</small>` : ""}</td><td>${tableText(model.enabled, "启用中 ")}</td><td class="actions">${actions}</td></tr>`;
    }).join("") : `<tr><td colspan="6" class="hint">${escape(list.root)} 里还没有模型。</td></tr>`;
    window.clearTimeout(pollTimer);
    if (running) pollTimer = window.setTimeout(refresh, 1000);
  }

  async function refresh() {
    try { render(await api("/api/pose6d/models")); } catch (error) { message.textContent = `读取模型失败：${(error as Error).message}`; }
  }

  $<HTMLFormElement>("#model-upload").addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = $<HTMLInputElement>("#model-file").files?.[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".obj")) { message.textContent = "请上传 .obj 文件"; return; }
    const query = new URLSearchParams({ object_id: $<HTMLInputElement>("#model-id").value.trim(), label: $<HTMLInputElement>("#model-label").value.trim(),
      unit: $<HTMLSelectElement>("#model-unit").value, replace: $<HTMLInputElement>("#model-replace").checked ? "1" : "0" });
    try {
      await api(`/api/pose6d/models?${query}`, { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } });
      if (meshCache?.id === query.get("object_id")) { meshCache = undefined; sceneId = undefined; }   // a replaced mesh must be refetched
      message.textContent = `已上传 ${query.get("object_id")}，可以生成抓取表。`;
      log(`上传模型 ${query.get("object_id")}`);
      await refresh();
    } catch (error) { message.textContent = `上传失败：${(error as Error).message}`; }
  });

  body.addEventListener("click", async (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-action]");
    const id = button?.closest<HTMLTableRowElement>("tr")?.dataset.id;
    if (!button || !id) return;
    try {
      if (button.dataset.action === "generate") {
        await api(`/api/pose6d/models/${id}/generate`, { method: "POST" });
        log(`开始生成 ${id} 的抓取表`);
        await refresh();
      } else if (button.dataset.action === "enable") {
        if (!window.confirm(`启用 ${id} 的抓取表？下一次识别起生效。`)) return;
        await api(`/api/pose6d/models/${id}/enable`, { method: "POST" });
        log(`已启用 ${id} 的抓取表`);
        await refresh();
      } else if (button.dataset.action === "preview" || button.dataset.action === "annotate") {
        if (current?.id !== id) {
          lastExcluded = [];
          // Immediately clear the old model's selection so buttons disable before the fetch resolves
          selected.clear();
          table = undefined;
          manualStale = false;
          excludedStale = false;
          updateSelection();
          annotationList.innerHTML = "";
          excludedList.innerHTML = "";
          $("#edit-summary").textContent = "";
        }
        if (current?.id !== id) widthSelect.value = "";   // a width filter belongs to one model
        current = { id, which: button.dataset.action === "annotate" ? "draft" : (button.dataset.which ?? "draft") };
        stopAnnotation();
        await showPreview();
        // Start annotating only if the model did not change while the preview loaded.
        if (button.dataset.action === "annotate" && current?.id === id) startAnnotation();
      }
    } catch (error) { message.textContent = `${button.textContent}失败：${(error as Error).message}`; }
  });

  topInput.addEventListener("input", () => { $("#preview-top-value").textContent = topInput.value; void showPreview(); });
  showExcluded.addEventListener("change", () => void showPreview());
  widthSelect.addEventListener("change", () => void showPreview());
  $("#models-refresh").addEventListener("click", () => void refresh());
  window.addEventListener("resize", () => { scene?.resize(); scene?.render(); });

  // -- preview ----------------------------------------------------------------------------------------
  /** One option per contact width (rounded mm) with its passing count; keeps the choice while it still exists. */
  function fillWidthOptions(counts: Record<string, number>) {
    const keep = widthSelect.value;
    const widths = Object.keys(counts).sort((a, b) => Number(a) - Number(b));
    const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
    widthSelect.replaceChildren(new Option(`全部（${total}）`, ""),
      ...widths.map((w) => new Option(`${w} mm（${counts[w]}）`, w)));
    widthSelect.value = widths.includes(keep) ? keep : "";
  }

  async function loadTable(): Promise<Preview> {
    const { id, which } = current!;
    try {
      const width = widthSelect.value ? `&width_mm=${encodeURIComponent(widthSelect.value)}` : "";
      return await api(`/api/pose6d/models/${id}/table?which=${which}&top=${topInput.value}&include_excluded=${showExcluded.checked ? 1 : 0}${width}`);
    } catch (error) {
      if ((error as { status?: number }).status === 404) return { which, mesh_scale_to_m: NaN, rejected_by: {}, grasps: [] };
      throw error;
    }
  }

  async function showPreview() {
    if (!current) return;
    const seq = ++previewSeq;
    const { id, which } = current;
    try {
      const meshPromise = meshCache?.id === id ? Promise.resolve(meshCache.text)
        : fetch(`/api/pose6d/models/${id}/mesh.obj`, { cache: "no-store" }).then((r) => { if (!r.ok) throw new Error(`网格 HTTP ${r.status}`); return r.text(); });
      const [meshText, loaded] = await Promise.all([meshPromise, loadTable()]);
      if (seq !== previewSeq || current?.id !== id) return;
      meshCache = { id, text: meshText };
      table = loaded;
      fillWidthOptions(table.width_counts ?? {});
      selected.clear();
      const wasHidden = preview.hidden;
      preview.hidden = false;
      if (wasHidden) canvas.scrollIntoView({ behavior: "instant", block: "nearest" });
      const editable = which === "draft";
      editBar.hidden = !editable;
      editLists.hidden = !editable;
      $("#preview-title").textContent = `${id} · ${editable ? "草稿" : "启用中"}`;
      const shown = table.grasps.filter((g) => !g.excluded).length;
      const rejected = Object.entries(table.rejected_by).map(([key, count]) => `${REJECT_TEXT[key] ?? key} ${count}`).join("，");
      $("#preview-stats").textContent = table.grasps.length
        ? `显示 ${shown} 个${widthSelect.value ? ` ${widthSelect.value} mm 宽的` : ""}抓取（颜色越绿分数越高，蓝色为人工标注${showExcluded.checked ? "，灰色为已删除" : ""}）。生成时淘汰：${rejected || "无"}。`
        : `还没有草稿：可以先人工标注，或点“生成抓取表”。`;
      scene ??= new PreviewScene(canvas);
      if (!scene.webgl) $("#preview-stats").textContent += " 浏览器不支持 WebGL，无法显示 3D 预览（仍可点选）。";
      if (sceneId !== id) {
        const scale = Number.isFinite(table.mesh_scale_to_m) ? table.mesh_scale_to_m
          : listing?.models.find((m) => m.object_id === id)?.mesh_scale_to_m ?? 1;
        scene.setMesh(meshText, scale);
        sceneId = id;
      }
      drawGrasps();
      updateSelection();
      if (editable) await loadEdits();
    } catch (error) {
      // Don't clobber the current model's UI if this showPreview was already superseded
      if (seq === previewSeq && current?.id === id) message.textContent = `预览失败：${(error as Error).message}`;
    }
  }

  function drawGrasps() {
    if (!scene || !table) return;
    const automatic = table.grasps.filter((g) => !g.excluded && g.stage !== "manual");
    const best = automatic[0]?.score ?? 1, worst = automatic[automatic.length - 1]?.score ?? 0;
    scene.setGrasps(table.grasps.map((grasp): ViewGrasp => {
      let color: string;
      if (selected.has(grasp.index)) color = SELECTED_COLOR;
      else if (grasp.excluded) color = EXCLUDED_COLOR;
      else if (grasp.stage === "manual") color = MANUAL_COLOR;
      else color = `hsl(${Math.round(119 * (best > worst ? (grasp.score - worst) / (best - worst) : 1))}, 80%, 45%)`;
      return { key: grasp.index, T_O_G: grasp.T_O_G, width_m: grasp.width_m, pad_offset_m: grasp.pad_offset_m, color, opacity: grasp.excluded ? 0.35 : 1, pickable: !grasp.excluded };
    }));
  }

  async function loadEdits() {
    if (!current) return;
    const id = current.id;
    const seq = ++previewSeq;
    const [manual, excluded] = await Promise.all([api(`/api/pose6d/models/${id}/manual`), api(`/api/pose6d/models/${id}/excluded`)]) as
      [{ annotations: Annotation[]; stale: boolean }, { excluded: Exclusion[]; stale?: boolean }];
    if (seq !== previewSeq || current?.id !== id) return;
    manualStale = manual.stale;
    excludedStale = !!excluded.stale;
    $("#edit-summary").textContent = `人工标注 ${manual.annotations.length} · 已删除 ${excluded.excluded.length}${manual.stale ? " · 网格已变更，请检查标注" : ""}${excluded.stale ? " · 网格已变更，请检查删除记录" : ""}`;
    if (manualStale) saveButton.disabled = true;
    updateSelection();  // re-evaluate excludeButton.disabled with updated excludedStale
    annotationList.innerHTML = manual.annotations.map((a) => `<li><span>${escape(a.id)} <small>${escape(a.created_at)}</small></span><button class="button ghost" type="button" data-annotation="${escape(a.id)}">删除</button></li>`).join("") || `<li class="hint">无</li>`;
    excludedList.innerHTML = excluded.excluded.map((x) => `<li><span>${escape(x.id)} <small>${x.stage === "manual" ? "人工" : "自动"} · ${escape(x.created_at)}</small></span><button class="button ghost" type="button" data-exclusion="${escape(x.id)}">恢复</button></li>`).join("") || `<li class="hint">无</li>`;
  }

  async function afterEdit() {
    await showPreview();
    await refresh();
  }

  // -- selection and deletion -------------------------------------------------------------------------
  function updateSelection() {
    const rows = table?.grasps.filter((g) => selected.has(g.index)) ?? [];
    excludeButton.disabled = rows.length === 0 || excludedStale;
    undoButton.disabled = lastExcluded.length === 0;
    const manualIds = [...new Set(rows.filter((g) => g.stage === "manual" && g.source_id).map((g) => g.source_id!))];
    annotationDelete.hidden = manualIds.length !== 1;
    annotationDelete.dataset.id = manualIds.length === 1 ? manualIds[0] : "";
    if (rows.length === 0) selectionInfo.textContent = HINT_SELECT;
    else if (rows.length === 1) {
      const g = rows[0];
      selectionInfo.textContent = `#${g.index} · ${g.stage === "manual" ? `人工 ${g.source_id}` : "自动"} · 分数 ${g.score.toFixed(2)} · 宽度 ${(g.width_m * 1000).toFixed(1)} mm`;
    } else selectionInfo.textContent = `已选 ${rows.length} 个抓取`;
  }

  function pickGrasp(x: number, y: number, additive: boolean) {
    if (current?.which !== "draft" || !table || !scene) return;
    const key = scene.pickGrasp(x, y);
    const grasp = key === null ? undefined : table.grasps.find((g) => g.index === key);
    if (!additive) selected.clear();
    if (grasp && !grasp.excluded) {
      if (additive && selected.has(grasp.index)) selected.delete(grasp.index);
      else selected.add(grasp.index);
    }
    drawGrasps();
    updateSelection();
  }

  excludeButton.addEventListener("click", async () => {
    if (!current || !table || selected.size === 0) return;
    // Capture the model id that owns `table` before any await; refuse to POST if it
    // no longer matches current.id when the request completes (model switched in flight).
    // draft_version lets the server refuse indices picked on an older draft (409).
    const ownId = current.id;
    const draftVersion = table.draft_version ?? "";
    editResult.textContent = "";
    try {
      const result = await post(`/api/pose6d/models/${ownId}/excluded`, { grasp_indices: [...selected], draft_version: draftVersion });
      if (current?.id !== ownId) return;
      lastExcluded = result.added;
      log(`删除 ${ownId} 的 ${result.added.length} 个抓取`);
      await afterEdit();
    } catch (error) { editResult.textContent = `删除失败：${(error as Error).message}`; }
  });

  undoButton.addEventListener("click", async () => {
    if (!current || lastExcluded.length === 0) return;
    editResult.textContent = "";
    const ownId = current.id;
    try {
      for (const xid of [...lastExcluded]) {
        if (current?.id !== ownId) return;
        await remove(`/api/pose6d/models/${ownId}/excluded/${xid}`);
        lastExcluded = lastExcluded.filter((x) => x !== xid);
      }
      log(`撤销删除`);
      await afterEdit();
    } catch (error) { editResult.textContent = `撤销失败：${(error as Error).message}`; }
  });

  async function deleteAnnotation(annotationId: string) {
    if (!current || !annotationId) return;
    if (!window.confirm(`删除人工标注 ${annotationId}（含它的全部附近位姿）？`)) return;
    editResult.textContent = "";
    try {
      await remove(`/api/pose6d/models/${current.id}/manual/${annotationId}`);
      log(`删除人工标注 ${annotationId}`);
      await afterEdit();
    } catch (error) { editResult.textContent = `删除标注失败：${(error as Error).message}`; }
  }

  annotationDelete.addEventListener("click", () => void deleteAnnotation(annotationDelete.dataset.id ?? ""));
  annotationList.addEventListener("click", (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-annotation]");
    if (button) void deleteAnnotation(button.dataset.annotation ?? "");
  });
  excludedList.addEventListener("click", async (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-exclusion]");
    if (!button || !current) return;
    editResult.textContent = "";
    try {
      await remove(`/api/pose6d/models/${current.id}/excluded/${button.dataset.exclusion}`);
      log(`恢复 ${button.dataset.exclusion}`);
      lastExcluded = lastExcluded.filter((id) => id !== button.dataset.exclusion);
      await afterEdit();
    } catch (error) { editResult.textContent = `恢复失败：${(error as Error).message}`; }
  });

  // -- annotation -------------------------------------------------------------------------------------
  const updateAngleText = () => { $("#annotate-angle-value").textContent = `${angleInput.value}°`; };

  function startAnnotation() {
    if (current?.which !== "draft") return;
    annotation = {};
    selected.clear();
    drawGrasps();
    updateSelection();
    annotateBar.hidden = false;
    angleInput.value = "0";
    updateAngleText();
    refreshAnnotation();
  }

  function stopAnnotation() {
    annotation = undefined;
    annotationVersion += 1;
    annotateBar.hidden = true;
    scene?.setOverlay([]);
    scene?.setMarkers([]);
  }

  function approach(): Vec3 | undefined {
    const a = annotation;
    return a?.p && a.q && a.view ? approachFrom(a.p, a.q, a.view, Number(angleInput.value)) : undefined;
  }

  function pickPoint(x: number, y: number) {
    const point = scene?.pickSurface(x, y);
    if (!point || !annotation) return;
    if (!annotation.p || annotation.q) annotation = { p: point };
    else annotation = { ...annotation, q: point, view: scene!.viewDirection() };
    refreshAnnotation();
  }

  function refreshAnnotation() {
    const a = annotation;
    if (!a) return;
    annotationVersion += 1;
    scene?.setMarkers([a.p, a.q].filter((point): point is Vec3 => point !== undefined));
    saveButton.disabled = true;
    window.clearTimeout(previewTimer);
    if (!a.p || !a.q) {
      annotateStep.textContent = a.p ? "点击模型表面选第二个接触点" : "点击模型表面选第一个接触点";
      resultText.textContent = "两个点的连线是夹爪闭合方向；接近方向默认取当前视角。";
      scene?.setOverlay([]);
      return;
    }
    annotateStep.textContent = "调整接近角，确认后保存";
    previewTimer = window.setTimeout(() => void requestManualPreview(annotationVersion), 150);
  }

  async function requestManualPreview(version: number) {
    const a = annotation, direction = approach();
    if (!a?.p || !a.q || !direction || !current) return;
    try {
      const result = await post(`/api/pose6d/models/${current.id}/manual/preview`, { p: a.p, q: a.q, approach: direction }) as ManualPreview;
      if (version !== annotationVersion) return;      // the points or the angle changed meanwhile
      scene?.setOverlay([
        ...result.neighbours.map((g, i): ViewGrasp => ({ key: -2 - i, T_O_G: g.T_O_G, width_m: g.width_m, pad_offset_m: g.pad_offset_m, color: "#7fd07f", opacity: 0.6 })),
        { key: -1, T_O_G: result.primary.T_O_G, width_m: result.primary.width_m || 0.04, pad_offset_m: result.primary.pad_offset_m, color: result.feasible ? "#1a9e3a" : "#e5484d" },
      ]);
      resultText.textContent = result.feasible
        ? `可行：宽度 ${(result.primary.width_m * 1000).toFixed(1)} mm，附近另有 ${result.neighbours.length} 个可行位姿（保存后每个位姿含两种夹爪朝向）。`
        : `不可行：${result.reason_text}`;
      saveButton.disabled = !result.feasible || manualStale;
    } catch (error) {
      if (version === annotationVersion) resultText.textContent = `不可行：${(error as Error).message}`;
    }
  }

  $("#annotate-start").addEventListener("click", () => startAnnotation());
  $("#annotate-exit").addEventListener("click", () => stopAnnotation());
  $("#annotate-reset").addEventListener("click", () => { if (annotation) { annotation = {}; refreshAnnotation(); } });
  $("#annotate-view").addEventListener("click", () => {
    if (!annotation?.q || !scene) return;
    annotation = { ...annotation, view: scene.viewDirection() };
    angleInput.value = "0";
    updateAngleText();
    refreshAnnotation();
  });
  angleInput.addEventListener("input", () => { updateAngleText(); refreshAnnotation(); });

  saveButton.addEventListener("click", async () => {
    const a = annotation, direction = approach();
    if (!a?.p || !a.q || !direction || !current) return;
    saveButton.disabled = true;
    try {
      const result = await post(`/api/pose6d/models/${current.id}/manual`, { p: a.p, q: a.q, approach: direction });
      log(`保存 ${current.id} 的人工标注 ${result.annotation.id}`);
      annotation = {};
      angleInput.value = "0";
      updateAngleText();
      await afterEdit();
      refreshAnnotation();
    } catch (error) {
      resultText.textContent = `保存失败：${(error as Error).message}`;
      saveButton.disabled = false;
    }
  });

  // A click (pointer barely moved) picks; a drag orbits the camera.
  // pointerup always sets suppressNextClick so the browser's click event (which fires after any
  // pointerup) is never handled twice, and a drag (>4 px) is never mistaken for a pick.
  // The click fallback handles rare environments where pointerup is not emitted at all.
  // pointerId tracks which finger started the interaction; a second finger cancels the pick.
  let down: { x: number; y: number; pointerId: number } | undefined;
  let suppressNextClick = false;
  canvas.addEventListener("pointerdown", (event) => {
    // A touch drag may send no click, so a stale suppression must not swallow the next tap.
    suppressNextClick = false;
    if (down !== undefined) {
      // A second pointer (pinch) cancels the pick for both fingers, including any trailing click.
      down = undefined;
      suppressNextClick = true;
      return;
    }
    down = { x: event.clientX, y: event.clientY, pointerId: event.pointerId };
  });
  canvas.addEventListener("pointerup", (event) => {
    const start = down;
    // Only the finger that started the gesture can pick.
    if (!start || start.pointerId !== event.pointerId) return;
    down = undefined;
    suppressNextClick = true;   // always suppress: either we pick here, or it was a drag — either way, skip click
    if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 4) return;
    if (annotation) pickPoint(event.clientX, event.clientY);
    else pickGrasp(event.clientX, event.clientY, event.shiftKey);
  });
  // Fallback for environments where pointerup is not emitted (e.g. some touch-only runtimes).
  canvas.addEventListener("click", (event) => {
    if (suppressNextClick) { suppressNextClick = false; return; }
    if (annotation) pickPoint(event.clientX, event.clientY);
    else pickGrasp(event.clientX, event.clientY, event.shiftKey);
  });

  void refresh();
}
