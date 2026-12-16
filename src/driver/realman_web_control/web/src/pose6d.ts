// /pose6d.html: watch the 6DoF behavior tree and every DetectGraspTarget run (YOLO boxes, SAM2
// masks, WAPR poses, the chosen gripper grasp) and trigger a perception-only test detection.
import "./theme.css";
import "./calibration.css";
import "./pose6d.css";
import { ARM_ICON_SVG } from "./arm_icon";
import { buildBtTree, renderBtNode, statusPill, type BtRuntime, type BtTreeNode } from "./bt_tree";
import { MODELS_PANEL_HTML, mountModelsPanel } from "./pose6d_models";

type EventMessage = Record<string, any> & { type: string };
type Pose6dConfig = {
  default_arm: string; arms: string[]; default_object_id: string; object_ids: string[];
  tool_name: string; debug_enabled: boolean; keep_runs: number;
};
type RunSummary = {
  run_id: string; started_at?: number; duration_sec?: number; arm_id?: string; object_id?: string;
  reason?: string; message?: string; instance_count?: number; candidate_count?: number; images?: string[];
};
type InstanceRow = Record<string, any>;
type Report = Record<string, any> & { run_id: string; instances: InstanceRow[]; images: string[]; outcome: Record<string, any> };

const STAGES = ["capture", "segment", "pose", "screen", "select"] as const;
const STAGE_LABELS: Record<string, string> = { capture: "采集 RGB-D", segment: "YOLO + SAM2", pose: "WAPR 6D 位姿", screen: "夹爪抓取筛选", select: "选择抓取" };
const IMAGE_TABS: [string, string][] = [["pose.jpg", "6D 位姿与抓取"], ["yolo.jpg", "YOLO 检测"], ["sam.jpg", "SAM 分割"], ["depth.jpg", "深度"], ["rgb.jpg", "原图"]];
const REASON_TEXT: Record<string, string> = {
  ok: "识别成功", no_object: "没有可用目标", no_candidate: "没有可达抓取位", vision_failed: "视觉服务失败",
  calibration_unavailable: "相机外参不可用", capture_failed: "采集失败", tool_mismatch: "工具不匹配",
  ik_unavailable: "IK 不可用", invalid_goal: "请求无效", canceled: "已取消",
};
// Instance colours match debug_bundle.PALETTE (BGR there, RGB here).
const PALETTE = ["rgb(255 180 60)", "rgb(80 200 80)", "rgb(60 140 255)", "rgb(220 80 200)", "rgb(220 220 40)", "rgb(255 90 90)", "rgb(80 200 255)", "rgb(160 160 160)"];

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / POSE6D</span><h1>6DoF 识别监控</h1><p>行为树 · YOLO 检测 · SAM2 分割 · WAPR 6D 位姿 · 夹爪抓取位置</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">返回控制界面</a><span id="connection" class="status offline">OFFLINE</span></div>
  </header>
  <main class="pose-grid">
    <div class="pose-col pose-col-left">
    <section class="panel bt-watch"><div class="panel-title"><div><span class="eyebrow">BEHAVIOR TREE</span><h2>行为树运行</h2></div><span id="bt-state" class="status">WAITING</span></div><div id="bt-detect" class="detect-nodes"></div><ul id="bt-tree" class="bt-tree"><li class="hint">等待行为树执行器…</li></ul></section>
    <section class="panel pipeline-panel"><div class="panel-title"><div><span class="eyebrow">PIPELINE</span><h2>识别流水线</h2></div><span id="run-state" class="status">IDLE</span></div><ol id="stages" class="stages"></ol><div id="run-summary" class="run-summary hint">尚无识别记录。行为树里的 DetectPose6dTarget 或下方“执行一次识别”都会出现在这里。</div></section>
    <section class="panel trigger-panel"><div class="panel-title"><div><span class="eyebrow">TEST DETECTION</span><h2>执行一次识别</h2></div><span id="trigger-state" class="status">READY</span></div>
      <div class="trigger-row"><label>机械臂<select id="arm"></select></label><label>物体<select id="object"></select></label><label>超时 (s)<input id="timeout" type="number" min="1" max="120" step="1" value="20" /></label></div>
      <button id="detect" class="button primary" type="button" disabled>执行一次识别（不运动）</button>
      <p id="trigger-hint" class="hint">只做感知：采集 → 分割 → 位姿 → 筛选 → 选点，机械臂不会运动。</p></section>
    <section class="panel history-panel"><div class="panel-title"><div><span class="eyebrow">HISTORY</span><h2>识别记录</h2></div><button id="refresh" class="button ghost" type="button">刷新</button></div><ul id="runs" class="runs"><li class="hint">读取中…</li></ul></section>
    </div>
    <div class="pose-col pose-col-right">
    <section class="panel image-panel"><div class="panel-title"><div><span class="eyebrow">OVERLAYS</span><h2>识别画面</h2></div><span id="image-run" class="status">—</span></div><div id="image-tabs" class="image-tabs" role="tablist"></div><figure class="image-stage"><div id="image-frame" class="image-frame" hidden><img id="image" alt="" /><svg id="image-highlight" class="image-highlight" aria-hidden="true"></svg></div><figcaption id="image-empty" class="hint">选择一次识别记录后显示 YOLO 框、SAM 掩码、6D 坐标轴和抓取点。</figcaption></figure><p class="hint legend">坐标轴：<b class="ax-x">X</b> <b class="ax-y">Y</b> <b class="ax-z">Z</b>；粗轴 = 可靠位姿，细轴 = 未通过 within-group 阈值；灰点 = 候选抓取点，空心圈 = 被淘汰的标注抓取位（短线为外法线），红点 = 选中抓取 TCP，紫线 = 夹爪闭合方向与物体宽度，黄箭头 = 预备点 → 抓取点。鼠标悬停失败原因或实例明细，可在图上看该实例的每个抓取位及淘汰原因。</p></section>
    <section class="panel grasp-panel"><div class="panel-title"><div><span class="eyebrow">GRASP</span><h2>生成的抓取位置</h2></div><span id="grasp-state" class="status">—</span></div><div id="grasp" class="grasp hint">无选中的抓取。</div></section>
    <section class="panel instance-panel"><div class="panel-title"><div><span class="eyebrow">INSTANCES</span><h2>实例明细</h2></div><span id="instance-count" class="status">0</span></div><div class="table-wrap"><table id="instances"><thead><tr><th></th><th>类别</th><th>置信度</th><th>掩码像素</th><th>有效深度</th><th>位姿</th><th>within-group</th><th>候选</th><th>结果</th></tr></thead><tbody><tr><td colspan="9" class="hint">—</td></tr></tbody></table></div></section>
    </div>
    ${MODELS_PANEL_HTML}
    <section class="panel log-panel"><div class="panel-title"><div><span class="eyebrow">EVENTS</span><h2>实时事件</h2></div></div><pre id="log"></pre></section>
  </main>
`;

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const connection = $("#connection");
const btState = $("#bt-state");
const btTree = $("#bt-tree");
const btDetect = $("#bt-detect");
const stagesList = $("#stages");
const runState = $("#run-state");
const runSummary = $("#run-summary");
const armSelect = $<HTMLSelectElement>("#arm");
const objectSelect = $<HTMLSelectElement>("#object");
const timeoutInput = $<HTMLInputElement>("#timeout");
const detectButton = $<HTMLButtonElement>("#detect");
const triggerState = $("#trigger-state");
const triggerHint = $("#trigger-hint");
const imageTabs = $("#image-tabs");
const image = $<HTMLImageElement>("#image");
const imageFrame = $("#image-frame");
const imageHighlight = document.querySelector<SVGSVGElement>("#image-highlight")!;
const imageEmpty = $("#image-empty");
const imageRun = $("#image-run");
const grasp = $("#grasp");
const graspState = $("#grasp-state");
const instancesBody = $("#instances").querySelector("tbody")!;
const instanceCount = $("#instance-count");
const runsList = $("#runs");
const log = $("#log");

let socket: WebSocket | undefined;
let connected = false;
let detectRequest = "";
let config: Pose6dConfig | undefined;
let runs: RunSummary[] = [];
let shownRun = "";
let shownImages: string[] = [];
let activeImage = "pose.jpg";
let shownReport: Report | undefined;
// Live run as reported by /pose6d_perception/events.
let live: { run_id: string; stages: { stage: string; elapsed_sec: number }[]; arm_id?: string; object_id?: string; result?: Record<string, any> } | undefined;
const btToggled = new Map<string, boolean>();

function escapeHtml(value: unknown) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);
}
function requestId(prefix: string) { return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`; }
function writeLog(message: string) { log.textContent = `${new Date().toLocaleTimeString()} ${message}\n${log.textContent}`.slice(0, 12000); }
function send(message: Record<string, any>) { socket?.send(JSON.stringify(message)); }
function fmt(value: unknown, digits = 2) { return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "—"; }
function mm(values: unknown) { return Array.isArray(values) ? values.map((value) => fmt(Number(value) * 1000, 1)).join(", ") : "—"; }
function list(values: unknown, digits = 3) { return Array.isArray(values) ? values.map((value) => fmt(Number(value), digits)).join(", ") : "—"; }
function runTime(run: { started_at?: number; run_id: string }) {
  if (typeof run.started_at === "number") return new Date(run.started_at * 1000).toLocaleString();
  const match = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})/.exec(run.run_id);
  return match ? new Date(Date.UTC(+match[1], +match[2] - 1, +match[3], +match[4], +match[5], +match[6])).toLocaleString() : run.run_id;
}
// The node joins one rejection per instance/grasp with "；" (IK details nest "；" inside parentheses, so
// only split before the next "实例 #N：").
function messageLines(message: unknown) {
  const text = String(message ?? "").trim();
  if (!text) return "";
  const lines = text.split(/；(?=实例 #)/).map((line) => {
    const match = /^实例 #(\d+)：/.exec(line);
    if (!match) return `<li>${escapeHtml(line)}</li>`;
    const index = Number(match[1]);
    const graspId = /抓取位 (\S+) /.exec(line)?.[1];
    return `<li class="instance-line" data-instance="${index}"${graspId ? ` data-grasp="${escapeHtml(graspId)}"` : ""}><span class="swatch" style="background:${PALETTE[index % PALETTE.length]}"></span><span>${escapeHtml(line)}</span></li>`;
  });
  return `<ul class="message-lines">${lines.join("")}</ul>`;
}
function reasonPill(reason?: string) {
  const ok = reason === "ok";
  return `<span class="status ${ok ? "ready" : reason ? "offline" : ""}">${escapeHtml(reason ? `${reason} · ${REASON_TEXT[reason] ?? ""}` : "—")}</span>`;
}

// ---- behavior tree -------------------------------------------------------------------------

function detectNodes(root: BtTreeNode | undefined): BtTreeNode[] {
  const found: BtTreeNode[] = [];
  const walk = (node: BtTreeNode) => {
    if (/pose6d|grasp/i.test(node.registration_name) || /pose6d|grasp/i.test(node.name)) found.push(node);
    node.children.forEach(walk);
  };
  if (root) walk(root);
  return found;
}

function renderBt(runtime: BtRuntime) {
  if (!runtime.available) {
    btState.textContent = "OFFLINE"; btState.className = "status offline";
    btTree.innerHTML = `<li class="hint">行为树执行器不可用。</li>`;
    btDetect.innerHTML = "";
    return;
  }
  btState.textContent = `${runtime.tree_id} · ${runtime.root_status}`;
  btState.className = `status ${runtime.root_status === "FAILURE" ? "offline" : runtime.root_status === "RUNNING" || runtime.root_status === "SUCCESS" ? "ready" : ""}`;
  const root = buildBtTree(runtime.nodes);
  const nodes = detectNodes(root);
  btDetect.innerHTML = nodes.length
    ? nodes.map((node) => `<div class="detect-node"><strong>${escapeHtml(node.name || node.registration_name)}</strong>${statusPill(node.status)}${node.failure_reason ? `<span>${escapeHtml(node.failure_reason)}</span>` : ""}</div>`).join("")
    : `<p class="hint">当前树 ${escapeHtml(runtime.tree_id)} 不含 DetectPose6dTarget 识别节点。</p>`;
  btTree.innerHTML = root ? renderBtNode(root, btToggled) : `<li class="hint">空树</li>`;
  for (const node of nodes) btTree.querySelector(`[data-path="${CSS.escape(node.path)}"]`)?.classList.add("detect-highlight");
}

btTree.addEventListener("click", (event) => {
  const toggle = (event.target as HTMLElement).closest<HTMLElement>("[data-bt-toggle]");
  if (!toggle) return;
  const path = toggle.dataset.btToggle!;
  btToggled.set(path, toggle.getAttribute("aria-expanded") === "true");
  if (lastRuntime) renderBt(lastRuntime);
});
let lastRuntime: BtRuntime | undefined;

// ---- live pipeline -------------------------------------------------------------------------

function renderStages() {
  const stages = live?.stages ?? [];
  const reached = new Map(stages.map((item, index) => [item.stage, { ...item, duration: (stages[index + 1]?.elapsed_sec ?? (live?.result ? live.result.duration_sec : undefined)) }]));
  const finished = Boolean(live?.result);
  const failed = finished && live?.result?.reason !== "ok";
  const lastStage = stages[stages.length - 1]?.stage;
  stagesList.innerHTML = STAGES.map((stage) => {
    const item = reached.get(stage);
    let state = "waiting";
    if (item) state = !finished && stage === lastStage ? "running" : failed && stage === lastStage ? "failed" : "done";
    const duration = item && typeof item.duration === "number" ? `${((item.duration - item.elapsed_sec) * 1000).toFixed(0)} ms` : state === "running" ? "…" : "";
    return `<li class="stage ${state}"><span class="stage-dot"></span><strong>${STAGE_LABELS[stage]}</strong><span>${escapeHtml(stage)}</span><em>${duration}</em></li>`;
  }).join("");
  if (!live) return;
  if (live.result) {
    runState.textContent = live.result.reason === "ok" ? "OK" : String(live.result.reason).toUpperCase();
    runState.className = `status ${live.result.reason === "ok" ? "ready" : "offline"}`;
    runSummary.innerHTML = `<div>${reasonPill(live.result.reason)}</div>${messageLines(live.result.message)}<div class="meta">运行 ${escapeHtml(live.run_id)} · 臂 ${escapeHtml(live.arm_id ?? live.result.arm_id)} · 物体 ${escapeHtml(live.result.object_id || live.object_id || "默认")} · ${fmt(live.result.duration_sec, 2)} s · 实例 ${escapeHtml(live.result.instance_count)} · 候选 ${escapeHtml(live.result.candidate_count)}</div>`;
  } else {
    runState.textContent = "RUNNING"; runState.className = "status ready running";
    runSummary.innerHTML = `<div class="meta">运行 ${escapeHtml(live.run_id)} · 臂 ${escapeHtml(live.arm_id)} · 物体 ${escapeHtml(live.object_id || "默认")} · 阶段 ${escapeHtml(lastStage ?? "start")}</div>`;
  }
}

function onPose6dEvent(event: Record<string, any>) {
  if (event.type === "pose6d_stage") {
    if (event.stage === "start" || !live || live.run_id !== event.run_id) {
      live = { run_id: event.run_id, stages: [], arm_id: event.arm_id, object_id: event.object_id };
      writeLog(`识别开始 ${event.run_id}（臂 ${event.arm_id}，物体 ${event.object_id || "默认"}）`);
    }
    if (event.stage !== "start") {
      live.stages.push({ stage: event.stage, elapsed_sec: Number(event.elapsed_sec) || 0 });
      writeLog(`阶段 ${event.stage} @ ${fmt(event.elapsed_sec, 2)} s`);
    }
  } else if (event.type === "pose6d_result") {
    if (!live || live.run_id !== event.run_id) live = { run_id: event.run_id, stages: [], arm_id: event.arm_id, object_id: event.object_id };
    live.result = event;
    writeLog(`识别结束 ${event.reason}：${event.message}`);
    void refreshRuns().then(() => { if (event.bundle) void showRun(event.bundle); });
  }
  renderStages();
}

// ---- runs and bundles ----------------------------------------------------------------------

async function refreshRuns() {
  try {
    const response = await fetch("/api/pose6d/runs?limit=50", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    runs = (await response.json()).runs ?? [];
  } catch (error) {
    runsList.innerHTML = `<li class="hint">读取识别记录失败：${escapeHtml(error)}</li>`;
    return;
  }
  runsList.innerHTML = runs.length
    ? runs.map((run) => `<li><button type="button" class="run${run.run_id === shownRun ? " selected" : ""}" data-run="${escapeHtml(run.run_id)}"><span class="run-time">${escapeHtml(runTime(run))}</span>${reasonPill(run.reason)}<span class="run-meta">臂 ${escapeHtml(run.arm_id)} · ${escapeHtml(run.object_id || "默认")} · ${fmt(run.duration_sec, 1)} s · 实例 ${escapeHtml(run.instance_count)}</span><span class="run-message">${escapeHtml(run.message)}</span></button></li>`).join("")
    : `<li class="hint">还没有识别记录（需要 pose6d_perception 节点运行并开启 debug）。</li>`;
}

runsList.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLElement>("[data-run]");
  if (button) void showRun(button.dataset.run!);
});

function renderImageTabs() {
  imageTabs.innerHTML = IMAGE_TABS.map(([name, label]) => `<button type="button" role="tab" data-image="${name}" class="${name === activeImage ? "selected" : ""}" ${shownImages.includes(name) ? "" : "disabled"}>${label}</button>`).join("");
  if (shownRun && shownImages.includes(activeImage)) {
    image.src = `/api/pose6d/runs/${encodeURIComponent(shownRun)}/${activeImage}`;
    image.alt = `${shownRun} ${activeImage}`;
    imageFrame.hidden = false; imageEmpty.hidden = true;
  } else {
    imageFrame.hidden = true; imageEmpty.hidden = false;
    imageEmpty.textContent = shownRun ? "这次识别没有该画面（多半在采集或分割前就失败了）。" : "选择一次识别记录后显示 YOLO 框、SAM 掩码、6D 坐标轴和抓取点。";
  }
}

imageTabs.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-image]");
  if (!button || button.disabled) return;
  activeImage = button.dataset.image!;
  renderImageTabs();
});

function renderInstances(rows: InstanceRow[]) {
  instanceCount.textContent = String(rows.length);
  instancesBody.innerHTML = rows.length ? rows.map((row, index) => {
    const pose = row.pose_status ? `${escapeHtml(row.pose_status)}${row.pose_reliable === true ? " · 可靠" : row.pose_reliable === false ? " · 不可靠" : ""}` : "—";
    const reasonText = row.selection_reason && SELECTION_REASON_TEXT[row.selection_reason];
    const verdict = row.selected ? `<b class="chosen">选中</b>` : escapeHtml([row.selection_status, row.selection_reason, reasonText].filter(Boolean).join(" · ") || row.segmentation_message || "—");
    const tableProblem = row.table_problem ? `<div class="reasons">${escapeHtml(row.table_problem)}</div>` : "";
    const rejections = (row.rejection_reasons ?? []).length ? `<div class="reasons">${escapeHtml(row.rejection_reasons.join(", "))}</div>` : "";
    return `<tr class="instance-line${row.selected ? " selected" : ""}" data-instance="${index}"><td><span class="swatch" style="background:${PALETTE[row.colour_index ?? 0]}"></span></td><td>${escapeHtml(row.class_name ?? "—")}</td><td>${fmt(row.confidence)}</td><td>${escapeHtml(row.mask_pixels ?? 0)}</td><td>${escapeHtml(row.valid_depth_pixels ?? 0)}</td><td>${pose}${row.pose_score !== undefined && row.pose_score !== null ? `<div class="reasons">score ${fmt(row.pose_score)}</div>` : ""}</td><td>${fmt(row.within_group, 1)} / ${fmt(row.reliability_threshold, 1)}</td><td>${escapeHtml(row.candidate_count ?? 0)}</td><td>${verdict}${tableProblem}${rejections}</td></tr>`;
  }).join("") : `<tr><td colspan="9" class="hint">这次识别没有分割出实例。</td></tr>`;
}

function renderGrasp(report: Report) {
  const outcome = report.outcome ?? {};
  const chosen = report.grasp;
  if (outcome.reason !== "ok" || !chosen) {
    graspState.textContent = outcome.reason ? String(outcome.reason).toUpperCase() : "—";
    graspState.className = `status ${outcome.reason ? "offline" : ""}`;
    grasp.className = "grasp hint";
    // The per-instance reasons are already listed under 识别流水线; do not repeat them here.
    grasp.textContent = outcome.reason ? "未生成抓取，原因见「识别流水线」。" : "无选中的抓取。";
    return;
  }
  graspState.textContent = "READY"; graspState.className = "status ready";
  grasp.className = "grasp";
  grasp.innerHTML = `
    <dl>
      <div><dt>实例 / 抓取区</dt><dd>${escapeHtml(chosen.instance_id)} · ${escapeHtml(chosen.grasp_id)}</dd></div>
      <div><dt>WAPR 得分</dt><dd>${fmt(outcome.score)}</dd></div>
      <div><dt>夹爪朝向 roll</dt><dd>${fmt(chosen.roll_degrees, 1)}°</dd></div>
      <div><dt>物体宽度 (夹爪间)</dt><dd>${fmt((chosen.object_width_m ?? NaN) * 1000, 1)} mm</dd></div>
      <div><dt>下降前张开到</dt><dd>${fmt((chosen.required_opening_m ?? NaN) * 1000, 0)} mm（不要全开）</dd></div>
      <div><dt>接触点高度 (base z)</dt><dd>${fmt((chosen.contact_z_base_m ?? NaN) * 1000, 1)} mm</dd></div>
      <div class="wide"><dt>路径检查</dt><dd>${outcome.motion_checked
        ? `采集位 → 过渡位 → 预备点 → 直线到抓取点，与其他臂最小间隙 ${fmt((outcome.arm_clearance_m ?? NaN) * 1000, 0)} mm`
        : "未检查（不要运动）"}</dd></div>
      <div class="wide"><dt>过渡位关节 (°)</dt><dd>${outcome.motion_checked ? list(outcome.transit_joint_degrees, 2) : "—"}</dd></div>
      <div class="wide"><dt>预备点 position (mm, ${escapeHtml(report.arm_id)}/base_link)</dt><dd>${mm(outcome.prepare_position_m)}</dd></div>
      <div class="wide"><dt>预备点 quaternion (w, x, y, z)</dt><dd>${list(outcome.prepare_quaternion_wxyz, 4)}</dd></div>
      <div class="wide"><dt>预备点关节 (°)</dt><dd>${list(outcome.prepare_joint_degrees, 2)}</dd></div>
      <div class="wide"><dt>抓取点 TCP position (mm)</dt><dd>${mm(outcome.grasp_position_m)}</dd></div>
      <div class="wide"><dt>抓取点 quaternion (w, x, y, z)</dt><dd>${list(outcome.grasp_quaternion_wxyz, 4)}</dd></div>
      <div class="wide"><dt>抓取点关节 (°)</dt><dd>${list(outcome.grasp_joint_degrees, 2)}</dd></div>
      <div><dt>候选 / 实例</dt><dd>${escapeHtml(outcome.candidate_count)} / ${escapeHtml(outcome.instance_count)}</dd></div>
      <div><dt>关节行程评分</dt><dd>${fmt(chosen.joint_travel_score_deg, 1)}°</dd></div>
    </dl>`;
}

async function showRun(runId: string) {
  let report: Report;
  try {
    const response = await fetch(`/api/pose6d/runs/${encodeURIComponent(runId)}/report.json`, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    report = await response.json();
  } catch (error) {
    writeLog(`读取识别记录 ${runId} 失败：${String(error)}`);
    return;
  }
  shownRun = runId;
  shownReport = report;
  highlightInstance(undefined);
  shownImages = report.images ?? [];
  if (!shownImages.includes(activeImage)) activeImage = IMAGE_TABS.map(([name]) => name).find((name) => shownImages.includes(name)) ?? "pose.jpg";
  imageRun.textContent = `${runTime(report)} · ${report.outcome?.reason ?? "—"}`;
  imageRun.className = `status ${report.outcome?.reason === "ok" ? "ready" : "offline"}`;
  renderImageTabs();
  renderInstances(report.instances ?? []);
  renderGrasp(report);
  if (!live || live.run_id !== runId) {
    // Show the stored timings for a historical run.
    live = { run_id: runId, stages: (report.stages ?? []).map((item: any) => ({ stage: item.stage, elapsed_sec: Number(item.elapsed_sec) || 0 })), arm_id: report.arm_id, object_id: report.object_id,
      result: { ...report.outcome, duration_sec: report.duration_sec, object_id: report.object_id, arm_id: report.arm_id } };
    renderStages();
  }
  runsList.querySelectorAll(".run").forEach((element) => element.classList.toggle("selected", (element as HTMLElement).dataset.run === runId));
}

// ---- instance hover ------------------------------------------------------------------------

const GRASP_REASON_TEXT: Record<string, string> = {
  DOWN_ANGLE_EXCEEDED: "下压角超限", PREPARE_WORKSPACE_INVALID: "准备位越界", GRASP_PATH_COLLISION: "接近通道碰撞",
  NO_ROLL_WITH_GRASP_AND_PREPARE_IK: "IK 不可达", GRASP_CHECK_UNAVAILABLE: "IK 检查失败", OBJECT_WIDER_THAN_GRIPPER: "物体过宽",
  JAW_AXIS_UNAVAILABLE: "夹爪方向不可用", INVALID_CONTACT_OR_PREPARE_POSE: "接触位无效", ANNOTATION_DEPRECATED: "标注已停用",
  GRASP_IK_UNREACHABLE: "抓取位 IK 无解", PREPARE_IK_UNREACHABLE: "准备位 IK 无解",
  WIDTH_EXCEEDS_GRIPPER: "宽度超夹爪开口", WIDTH_BELOW_MINIMUM: "宽度小于最小夹持宽度", TABLE_FILTERED: "抓取表预筛选淘汰",
  DEPTH_MISSING_OR_OCCLUDED: "深度缺失或遮挡", BIN_COLLISION: "料箱碰撞", OBJECT_COVERED: "物体被压住", POSE_OUTSIDE_IMAGE: "位姿不在图像内",
  // motion_plan (pose6d_perception/motion_plan.py); texts as MOTION_TEXTS in selection.py.
  ARM_PATH_COLLISION: "路径碰到其他机械臂", APPROACH_IK_UNREACHABLE: "直线接近路径 IK 无解",
  APPROACH_BRANCH_JUMP: "直线接近时 IK 换解", APPROACH_NOT_LINEAR: "无法直线接近", TRANSIT_IK_UNREACHABLE: "过渡位 IK 无解",
};
// Same texts as WALL_TEXTS in pose6d_perception/selection.py.
const BIN_WALL_TEXT: Record<string, string> = {
  floor: "箱底", wall_x_neg: "x− 箱壁", wall_x_pos: "x+ 箱壁", wall_y_neg: "y− 箱壁", wall_y_pos: "y+ 箱壁",
  prepare_outside_bin: "准备位不在箱口内",
};
// Instance-level selection_reason codes that need words (the others are shown as their code).
const SELECTION_REASON_TEXT: Record<string, string> = {
  GRASP_TABLE_UNAVAILABLE: "抓取表不可用",
  GRASP_TABLE_FAILED: "抓取表不可用或筛选出错，已配置料箱，不回退到接触圆盘",
};
function graspVerdict(marker: Record<string, any>) {
  if (marker.status === "selected") return "选中";
  if (marker.status === "candidate") return "可行候选";
  if (marker.status === "unscreened") return "位姿不可靠，未筛选";
  if (marker.status !== "rejected") return "—";
  if (marker.reason === "DOWN_ANGLE_EXCEEDED") return `下压角 ${fmt(marker.down_angle_deg, 1)}° > ${fmt(marker.maximum_down_angle_deg, 0)}°`;
  const PARTS: Record<string, string> = { finger: "手指", palm: "掌部", wrist: "腕部" };
  if (marker.reason === "GRASP_PATH_COLLISION" && marker.part === "support") return "夹爪指尖会碰到带面";
  if (marker.reason === "GRASP_PATH_COLLISION" && marker.part) return `夹爪${PARTS[marker.part] ?? marker.part}路径有障碍`;
  if (marker.reason === "BIN_COLLISION" && marker.wall) return `料箱碰撞（${BIN_WALL_TEXT[marker.wall] ?? marker.wall}）`;
  return GRASP_REASON_TEXT[marker.reason] ?? String(marker.reason ?? "淘汰");
}

// Annotated grasp regions of one instance (report.json instances[].grasps). The object is only a few
// dozen pixels wide, so they are drawn in a magnified inset (dot at the contact, line along the outward
// normal, number) with a legend giving each verdict; a hovered line naming a grasp emphasises that one.
function graspInset(row: InstanceRow, colour: string, width: number, height: number, bbox: number[], focus?: string) {
  const markers = (row.grasps ?? []).filter((marker: Record<string, any>) =>
    [...(marker.pixel ?? []), ...(marker.normal_tip_pixel ?? [])].length === 4
    && [...marker.pixel, ...marker.normal_tip_pixel].every(Number.isFinite));
  if (!markers.length) return "";
  const [x0, y0, x1, y1] = bbox;
  // Zoom on the contacts and their normals (they sit within a centimetre or two of each other).
  const xs = markers.flatMap((marker: Record<string, any>) => [marker.pixel[0], marker.normal_tip_pixel[0]]);
  const ys = markers.flatMap((marker: Record<string, any>) => [marker.pixel[1], marker.normal_tip_pixel[1]]);
  const side = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys), 24) * 1.5;
  const cx = (Math.max(...xs) + Math.min(...xs)) / 2, cy = (Math.max(...ys) + Math.min(...ys)) / 2;
  const crop = [cx - side / 2, cy - side / 2, side, side];
  const size = Math.min(width, height) * 0.46;
  const pad = width / 80;
  // Put the inset in the top corner away from the object.
  const left = (x0 + x1) / 2 > width / 2 ? pad : width - size - pad;
  const top = pad;
  const unit = side / 100;  // marker sizes in crop pixels
  const imageHref = escapeHtml(image.getAttribute("src") ?? "");
  const dots = markers.map((marker: Record<string, any>, index: number) => {
    const [x, y] = marker.pixel;
    const [tx, ty] = marker.normal_tip_pixel;
    const focused = focus === marker.grasp_id;
    const ok = marker.status === "selected" || marker.status === "candidate";
    const fill = marker.status === "selected" ? "rgb(255 60 60)" : ok ? "rgb(220 220 220)" : "rgb(0 0 0 / .55)";
    const radius = unit * (focused ? 3.6 : 2.6);
    return `<g class="grasp-marker${focus !== undefined && !focused ? " faded" : ""}">`
      + `<line x1="${x}" y1="${y}" x2="${tx}" y2="${ty}" stroke="${colour}" stroke-width="${unit * 1.2}" />`
      + `<circle cx="${x}" cy="${y}" r="${radius}" fill="${fill}" stroke="${ok ? "#fff" : colour}" stroke-width="${unit * 1}" />`
      + `<text x="${x}" y="${y + unit * 1.3}" text-anchor="middle" font-size="${unit * 3.6}" font-weight="700" fill="#fff">${index + 1}</text></g>`;
  }).join("");
  const line = size / 11;
  const legend = markers.map((marker: Record<string, any>, index: number) => {
    const focused = focus === marker.grasp_id;
    return `<text class="inset-legend${focus !== undefined && !focused ? " faded" : ""}" x="${left + line * 0.4}" y="${top + size + line * (index + 1.05)}" font-size="${line * 0.72}" font-weight="${focused ? 700 : 500}" fill="#fff" stroke="rgb(0 0 0 / .8)" stroke-width="${line * 0.18}" paint-order="stroke">${index + 1} ${escapeHtml(marker.grasp_id)} · ${escapeHtml(graspVerdict(marker))}</text>`;
  }).join("");
  return `<g class="inset-group" data-pad="${pad}"><rect class="inset-panel" x="${left}" y="${top}" width="${size}" height="${size + line * (markers.length + 0.4)}" rx="${pad}" fill="rgb(0 0 0 / .55)" stroke="${colour}" stroke-width="${pad / 4}" />`
    + `<svg class="grasp-inset" x="${left}" y="${top}" width="${size}" height="${size}" viewBox="${crop.join(" ")}">`
    + `<image href="${imageHref}" x="0" y="0" width="${width}" height="${height}" />`
    + `<rect x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" fill="none" stroke="${colour}" stroke-width="${unit * 0.8}" stroke-dasharray="${unit * 3} ${unit * 2}" />`
    + dots + `</svg>` + legend + `</g>`;
}

// The legend is sized from the inset image; once rendered, widen the panel to the longest legend line and
// keep the whole group inside the image.
function fitInset(width: number) {
  const group = imageHighlight.querySelector<SVGGElement>(".inset-group");
  const panel = group?.querySelector<SVGRectElement>(".inset-panel");
  if (!group || !panel) return;
  const pad = Number(group.dataset.pad) || 0;
  const left = Number(panel.getAttribute("x"));
  const texts = [...group.querySelectorAll<SVGTextElement>(".inset-legend")];
  const textRight = Math.max(0, ...texts.map((text) => { const box = text.getBBox(); return box.x + box.width; }));
  const panelWidth = Math.min(width - 2 * pad, Math.max(Number(panel.getAttribute("width")), textRight - left + pad));
  panel.setAttribute("width", String(panelWidth));
  const shift = Math.min(0, width - pad - (left + panelWidth));
  group.setAttribute("transform", `translate(${shift} 0)`);
}

// Outline one instance's YOLO box on the shown image, dim the rest and show its annotated grasp regions;
// undefined clears it.
function highlightInstance(index: number | undefined, graspId?: string) {
  document.querySelectorAll(".instance-line.hovered").forEach((element) => element.classList.remove("hovered"));
  const row = index === undefined ? undefined : shownReport?.instances?.[index];
  const size = shownReport?.image_size;
  const bbox = row?.bbox;
  if (index === undefined || !Array.isArray(size) || size.length !== 2 || !Array.isArray(bbox) || bbox.length !== 4) {
    imageHighlight.innerHTML = "";
    return;
  }
  document.querySelectorAll(`.instance-line[data-instance="${index}"]`).forEach((element) => element.classList.add("hovered"));
  const [width, height] = size.map(Number);
  const box = bbox.map(Number);
  const [x0, y0, x1, y1] = box;
  const colour = PALETTE[row.colour_index ?? index % PALETTE.length];
  const stroke = Math.max(2, width / 320);
  imageHighlight.setAttribute("viewBox", `0 0 ${width} ${height}`);
  imageHighlight.innerHTML = `<path class="dim" fill-rule="evenodd" d="M0 0H${width}V${height}H0Z M${x0} ${y0}V${y1}H${x1}V${y0}Z" />`
    + `<rect class="instance-box" x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" fill="none" stroke="${colour}" stroke-width="${stroke}" />`
    + `<text x="${x0}" y="${Math.max(y0 - stroke * 2, stroke * 8)}" fill="${colour}" font-size="${stroke * 8}" font-weight="700">#${index} ${escapeHtml(row.class_name ?? "")}</text>`
    + graspInset(row, colour, width, height, box, graspId);
  fitInset(width);
}

function onInstanceHover(event: Event) {
  const line = (event.target as HTMLElement).closest<HTMLElement>(".instance-line");
  // A live summary belongs to the shown bundle only once showRun has loaded it.
  const sameRun = !line || !runSummary.contains(line) || live?.run_id === shownRun;
  highlightInstance(line && sameRun ? Number(line.dataset.instance) : undefined, line?.dataset.grasp);
}
for (const container of [runSummary, instancesBody]) {
  container.addEventListener("mouseover", onInstanceHover);
  container.addEventListener("mouseleave", () => highlightInstance(undefined));
}

// ---- trigger -------------------------------------------------------------------------------

function updateButtons() {
  detectButton.disabled = !connected || !config || Boolean(detectRequest);
  triggerState.textContent = detectRequest ? "RUNNING" : connected ? "READY" : "OFFLINE";
  triggerState.className = `status ${detectRequest ? "ready running" : connected ? "ready" : "offline"}`;
}

async function loadConfig() {
  try {
    const response = await fetch("/api/pose6d/config", { cache: "no-store" });
    if (!response.ok) throw new Error(await response.text() || `HTTP ${response.status}`);
    config = await response.json() as Pose6dConfig;
  } catch (error) {
    triggerHint.textContent = `读取 config/ros/pose6d_perception.yaml 失败：${String(error)}`;
    updateButtons();
    return;
  }
  armSelect.innerHTML = config.arms.map((arm) => `<option value="${escapeHtml(arm)}" ${arm === config!.default_arm ? "selected" : ""}>${escapeHtml(arm)}</option>`).join("");
  objectSelect.innerHTML = config.object_ids.map((id) => `<option value="${escapeHtml(id)}" ${id === config!.default_object_id ? "selected" : ""}>${escapeHtml(id)}</option>`).join("");
  triggerHint.textContent = `识别节点服务 ${config.arms.join(" / ") || "（无）"} 臂。只做感知，机械臂不会运动。需要 pose6d_perception 节点在运行、所选臂的工具为 ${config.tool_name || "tcpgrip"}，并且腕部相机输出深度。${config.debug_enabled ? `保留最近 ${config.keep_runs} 次记录。` : "（debug 记录已关闭，页面只能看到实时阶段。）"}`;
  updateButtons();
}

detectButton.addEventListener("click", () => {
  const timeout = Number(timeoutInput.value);
  detectRequest = requestId("pose6d");
  send({ type: "detect_pose6d", request_id: detectRequest, arm_id: armSelect.value, object_id: objectSelect.value, timeout_sec: Number.isFinite(timeout) && timeout > 0 ? timeout : 20 });
  writeLog(`请求识别：臂 ${armSelect.value}，物体 ${objectSelect.value || "默认"}`);
  updateButtons();
});

// ---- socket --------------------------------------------------------------------------------

function handle(message: EventMessage) {
  if (message.type === "hello") {
    connected = true; connection.textContent = "CONNECTED"; connection.className = "status ready"; updateButtons();
  } else if (message.type === "bt_runtime") {
    lastRuntime = message.runtime?.available === true ? message.runtime as BtRuntime : { available: false };
    renderBt(lastRuntime);
  } else if (message.type === "pose6d_event") {
    onPose6dEvent(message.event ?? {});
  } else if (message.type === "pose6d_detect_result") {
    if (message.request_id !== detectRequest) return;
    detectRequest = "";
    writeLog(message.accepted ? `识别完成：${message.reason} ${message.message}` : `识别未执行：${message.message}`);
    updateButtons();
  } else if (message.type === "error") {
    if (message.request_id && message.request_id === detectRequest) {
      detectRequest = "";
      writeLog(`${message.code}: ${message.message}`);
      updateButtons();
    }
  }
}

function connect() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${protocol}://${location.host}/ws`);
  socket.addEventListener("open", () => { connected = true; connection.textContent = "CONNECTED"; connection.className = "status ready"; updateButtons(); });
  socket.addEventListener("close", () => { connected = false; connection.textContent = "OFFLINE"; connection.className = "status offline"; updateButtons(); window.setTimeout(connect, 2000); });
  socket.addEventListener("message", (event) => { try { handle(JSON.parse(event.data)); } catch { writeLog("收到无法解析的服务器消息"); } });
}

$("#refresh").addEventListener("click", () => { void refreshRuns(); });
renderStages();
renderImageTabs();
void loadConfig();
void refreshRuns().then(() => { if (runs[0]) void showRun(runs[0].run_id); });
connect();
mountModelsPanel(writeLog);
