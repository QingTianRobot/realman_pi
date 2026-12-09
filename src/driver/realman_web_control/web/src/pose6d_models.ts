// /pose6d.html "物体模型" panel: upload an OBJ, generate its grasp table on the server, preview the table in
// 3D and enable it for detection. API: /api/pose6d/models (realman_web_control/pose6d_models.py).
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";

type TableSummary = { passing: number; rejected: number; created_at?: string; stale?: boolean } | null;
type Job = { state: string; progress?: number; message?: string } | null;
type ModelSummary = {
  object_id: string; label: string; mesh_scale_to_m: number; configured: boolean; registered: boolean; mesh_present: boolean;
  job: Job; draft: TableSummary; enabled: TableSummary;
};
type ModelList = { root: string; models: ModelSummary[]; pose_server_models: string[] | null };
type PreviewGrasp = { index: number; T_O_G: number[][]; width_m: number; score: number; entry_depth_m: number; pad_offset_m?: number };
type Preview = { which: string; mesh_scale_to_m: number; rejected_by: Record<string, number>; grasps: PreviewGrasp[] };

const REJECT_TEXT: Record<string, string> = {
  closing_blocked: "夹爪先碰到其他表面", finger_overlaps_object_when_open: "张开的手指与物体重叠", palm_object_clearance: "掌部碰到物体",
};
const JOB_TEXT: Record<string, string> = { queued: "排队", running: "生成中", done: "完成", failed: "失败" };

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
    <p id="model-message" class="hint">上传 OBJ 后点"生成抓取表"，预览确认后"启用"，下一次识别即使用。YOLO 与 WAPR 只认启动时注册的物体：新物体还需另行训练 YOLO、在 WAPR 注册网格并重启 pose6d_perception。</p>
    <div class="table-wrap"><table id="models"><thead><tr><th>物体</th><th>WAPR</th><th>生成</th><th>草稿</th><th>启用</th><th></th></tr></thead><tbody><tr><td colspan="6" class="hint">读取中…</td></tr></tbody></table></div>
    <div id="model-preview" class="model-preview" hidden>
      <div class="preview-head"><strong id="preview-title"></strong><label>显示前 <input id="preview-top" type="range" min="1" max="200" value="30" /> <span id="preview-top-value">30</span> 个</label></div>
      <canvas id="preview-canvas"></canvas>
      <p id="preview-stats" class="hint"></p>
    </div>
  </section>`;

const PAD_WIDTH = 0.023, PAD_LENGTH = 0.06, FINGER = 0.012, PALM_FACE = 0.123, CLEARANCE = 0.005;

/** Line segments of the AG2F90-C in its grasp frame G (+y closing toward contact 0, +z approach).
 *  Draws the pre-grasp open jaw: pad faces at ±(width/2 + CLEARANCE), finger outer edges at ±(width/2 + CLEARANCE + FINGER). */
export function gripperSegments(width: number): number[][] {
  const segments: number[][] = [];
  const box = (lo: number[], hi: number[]) => {
    const c = [0, 1].flatMap((i) => [0, 1].flatMap((j) => [0, 1].map((k) => [i ? hi[0] : lo[0], j ? hi[1] : lo[1], k ? hi[2] : lo[2]])));
    for (const [a, b] of [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]) segments.push(c[a], c[b]);
  };
  const half = width / 2, hx = PAD_WIDTH / 2;
  for (const sign of [1, -1]) {
    const inner = sign * (half + CLEARANCE), outer = sign * (half + CLEARANCE + FINGER);
    box([-hx, Math.min(inner, outer), -PALM_FACE], [hx, Math.max(inner, outer), PAD_LENGTH / 2]);
  }
  box([-hx, -(half + CLEARANCE + FINGER), -PALM_FACE - 0.012], [hx, half + CLEARANCE + FINGER, -PALM_FACE]);
  segments.push([0, 0, -PALM_FACE - 0.012], [0, 0, -PALM_FACE - 0.06]);
  return segments;
}

export function mountModelsPanel(log: (message: string) => void) {
  const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
  const body = $("#models").querySelector("tbody")!;
  const message = $<HTMLParagraphElement>("#model-message");
  const preview = $<HTMLDivElement>("#model-preview");
  const canvas = $<HTMLCanvasElement>("#preview-canvas");
  const topInput = $<HTMLInputElement>("#preview-top");
  let pollTimer: number | undefined;
  let current: { id: string; which: string } | undefined;
  let renderer: THREE.WebGLRenderer | undefined;
  let activeControls: OrbitControls | undefined;
  let activeScene: THREE.Scene | undefined;
  let meshCache: { id: string; text: string } | undefined;

  const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
  async function api(path: string, init?: RequestInit) {
    const response = await fetch(path, { cache: "no-store", ...init });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    return payload;
  }
  const tableText = (table: TableSummary, prefix = "") => table ? `${prefix}${table.passing} 通过${table.stale ? "（网格已变更）" : ""}` : "—";

  function render(list: ModelList) {
    const running = list.models.some((m) => m.job && (m.job.state === "queued" || m.job.state === "running"));
    body.innerHTML = list.models.length ? list.models.map((model) => {
      const wapr = list.pose_server_models === null ? `<span class="status">未知</span>`
        : list.pose_server_models.includes(model.object_id) ? `<span class="status ready">已注册</span>` : `<span class="status warn">未注册</span>`;
      const job = model.job ? `${JOB_TEXT[model.job.state] ?? escape(model.job.state)}${model.job.state === "running" ? ` ${Math.round((model.job.progress ?? 0) * 100)}%` : ""}<br><small>${escape(model.job.message)}</small>` : "—";
      const actions = [
        `<button class="button ghost" data-action="generate" ${running || !model.mesh_present ? "disabled" : ""}>生成抓取表</button>`,
        model.draft ? `<button class="button ghost" data-action="preview" data-which="draft">预览草稿</button>` : "",
        model.draft && !model.draft.stale ? `<button class="button primary" data-action="enable">启用</button>` : "",
        model.enabled ? `<button class="button ghost" data-action="preview" data-which="enabled">预览启用</button>` : "",
      ].join("");
      return `<tr data-id="${escape(model.object_id)}"><td><strong>${escape(model.label)}</strong><br><small>${escape(model.object_id)}${model.configured ? " · 配置文件" : ""}</small></td><td>${wapr}</td><td>${job}</td><td>${tableText(model.draft)}</td><td>${tableText(model.enabled, "启用中 ")}</td><td class="actions">${actions}</td></tr>`;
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
      if (meshCache?.id === query.get("object_id")) meshCache = undefined;   // a replaced mesh must be refetched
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
      } else if (button.dataset.action === "preview") {
        current = { id, which: button.dataset.which ?? "draft" };
        await showPreview();
      }
    } catch (error) { message.textContent = `${button.textContent}失败：${(error as Error).message}`; }
  });

  topInput.addEventListener("input", () => { $("#preview-top-value").textContent = topInput.value; void showPreview(); });
  $("#models-refresh").addEventListener("click", () => void refresh());

  async function showPreview() {
    if (!current) return;
    const { id, which } = current;
    const meshPromise = meshCache?.id === id
      ? Promise.resolve(meshCache.text)
      : fetch(`/api/pose6d/models/${id}/mesh.obj`, { cache: "no-store" }).then((r) => r.text());
    const [meshText, table] = await Promise.all([
      meshPromise,
      api(`/api/pose6d/models/${id}/table?which=${which}&top=${topInput.value}`) as Promise<Preview>,
    ]);
    if (meshCache?.id !== id) meshCache = { id, text: meshText };
    preview.hidden = false;
    $("#preview-title").textContent = `${id} · ${which === "draft" ? "草稿" : "启用中"}`;
    const rejected = Object.entries(table.rejected_by).map(([key, count]) => `${REJECT_TEXT[key] ?? key} ${count}`).join("，");
    $("#preview-stats").textContent = `显示 ${table.grasps.length} 个抓取（颜色越绿分数越高）。生成时淘汰：${rejected || "无"}。`;
    draw(meshText, table);
  }

  function draw(meshText: string, table: Preview) {
    const width = canvas.clientWidth || 640, height = 360;
    // Dispose previous OrbitControls so old event listeners are removed.
    if (activeControls) { activeControls.dispose(); activeControls = undefined; }
    // Dispose previous scene geometries and materials to prevent memory growth.
    if (activeScene) {
      activeScene.traverse((obj) => {
        const mesh = obj as THREE.Mesh;
        if (mesh.geometry) mesh.geometry.dispose();
        if (mesh.material) {
          if (Array.isArray(mesh.material)) mesh.material.forEach((m) => m.dispose());
          else mesh.material.dispose();
        }
      });
      activeScene = undefined;
    }
    try {
      renderer ??= new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    } catch {
      $("#preview-stats").textContent += " 浏览器不支持 WebGL，无法显示 3D 预览。";
      return;
    }
    renderer.setSize(width, height, false);
    const scene = new THREE.Scene();
    scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const light = new THREE.DirectionalLight(0xffffff, 0.8);
    light.position.set(1, 1, 2);
    scene.add(light);
    const object = new OBJLoader().parse(meshText);
    object.scale.setScalar(table.mesh_scale_to_m);
    object.traverse((child) => { if ((child as THREE.Mesh).isMesh) (child as THREE.Mesh).material = new THREE.MeshStandardMaterial({ color: 0x9aa4b2, transparent: true, opacity: 0.85 }); });
    scene.add(object);
    const best = table.grasps[0]?.score ?? 1, worst = table.grasps[table.grasps.length - 1]?.score ?? 0;
    for (const grasp of table.grasps) {
      const points = gripperSegments(grasp.width_m).map(([x, y, z]) => new THREE.Vector3(x, y, z));
      const t = best > worst ? (grasp.score - worst) / (best - worst) : 1;
      const lines = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(points),
        new THREE.LineBasicMaterial({ color: new THREE.Color().setHSL(0.33 * t, 0.8, 0.45) }));
      const m = grasp.T_O_G, o = grasp.pad_offset_m ?? 0;
      lines.matrixAutoUpdate = false;
      // The gripper body sits pad_offset_m back along the approach (-z of G): translate by -o * z axis.
      lines.matrix.set(m[0][0], m[0][1], m[0][2], m[0][3] - o * m[0][2], m[1][0], m[1][1], m[1][2], m[1][3] - o * m[1][2],
        m[2][0], m[2][1], m[2][2], m[2][3] - o * m[2][2], 0, 0, 0, 1);
      scene.add(lines);
    }
    const bounds = new THREE.Box3().setFromObject(object);
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    const camera = new THREE.PerspectiveCamera(40, width / height, 0.001, 10);
    camera.position.copy(sphere.center).add(new THREE.Vector3(1, 0.8, 1.2).multiplyScalar(Math.max(sphere.radius, 0.02) * 4));
    const controls = new OrbitControls(camera, canvas);
    controls.target.copy(sphere.center);
    controls.update();
    activeScene = scene;
    activeControls = controls;
    const frame = () => renderer!.render(scene, camera);
    controls.addEventListener("change", frame);
    frame();
  }

  void refresh();
}
