import "./theme.css";
import "./tool_calib.css";
import { ARM_ICON_SVG } from "./arm_icon";

// /tool-calib.html: touch one fixed point with the tool tip in several orientations, solve the
// tool offset, write it to config/ros/realman_coordinates.yaml and have the driver reload it.

type Check = { ok: boolean; value: number | null; limit: number };
type Solution = {
  solved: boolean; applicable: boolean; checks: Record<string, Check>; residuals_mm: number[];
  xyz_m?: number[]; tip_base_m?: number[]; delta_m?: number[]; rms_mm?: number; max_mm?: number;
  condition?: number | null; max_rotation_spread_deg?: number;
};
type Sample = {
  index: number; time: string; joints_deg: number[]; position_m: number[]; quaternion_wxyz: number[];
  active_tool: string; excluded: boolean; residual_mm: number | null;
};
type State = {
  arm: string; tools: string[]; default_tool: string; tool: string;
  current: { xyz_m: number[]; quaternion_wxyz: number[] }; sha: string; samples: Sample[]; solution: Solution;
  thresholds: Record<string, number>; restart_needed: string[];
};
type Reload = { success: boolean; api2_status: number; active_name: string; applied_xyz_m: number[]; message: string };
type ApplyResult = { state: State; write: { before: number[]; after: number[]; backup: string; sha: string };
  reload: Reload; restart_needed: string[] };

const CHECK_LABELS: Record<string, string> = {
  min_samples: "有效样本数", rms_mm: "残差 RMS (mm)", condition: "姿态条件数", delta_m: "与现值差 (m)",
};
const ARMS = ["l", "m", "r"];

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${ARMS.map((arm) => `<option value="${arm}">${arm}</option>`).join("")}</select></label>
        <label>工具<select id="tool"></select></label>
        <div class="tc-current">当前 xyz (mm)：<strong id="current-xyz" class="mono">—</strong></div>
      </div>
      <p class="hint">尖点固定不动；每个姿态只靠关节运动改变、尖端始终贴住尖点；姿态间转角尽量 ≥ 30°，至少 4 个点，建议 6 个以上。样本只保存在 web_control 进程内，重启即丢失。</p>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SAMPLES</span><h2>采样</h2></div>
        <div class="tc-row"><button id="sample" class="button primary" type="button">采样当前位姿</button><button id="clear" class="button ghost" type="button">清空</button></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>关节角 (deg)</th><th>法兰位置 (mm)</th><th>残差 (mm)</th><th>排除</th><th></th></tr></thead><tbody id="samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SOLUTION</span><h2>求解结果</h2></div>
        <div class="tc-row"><button id="apply" class="button primary" type="button" disabled>应用</button><button id="reload" class="button ghost" type="button" hidden>重试生效</button></div></div>
      <dl class="tc-solution">
        <div><dt>新 xyz (mm)</dt><dd id="solution-xyz" class="mono">—</dd></div>
        <div><dt>与现值差 (mm)</dt><dd id="solution-delta" class="mono">—</dd></div>
        <div><dt>尖点 BASE (mm)</dt><dd id="solution-tip" class="mono">—</dd></div>
        <div><dt>最大残差 / 最大转角</dt><dd id="solution-spread" class="mono">—</dd></div>
      </dl>
      <ul id="checks" class="tc-checks"></ul>
      <div id="message" role="status" aria-live="polite"></div>
    </section>
  </main>
  <dialog id="confirm-dialog" class="confirm-dialog"><form method="dialog" class="tc-dialog">
    <h2>写入并生效？</h2><div id="confirm-body"></div>
    <div class="dialog-actions"><button class="button ghost" value="cancel">取消</button><button id="confirm-apply" class="button primary" value="apply">写入并生效</button></div>
  </form></dialog>`;

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const query = new URLSearchParams(location.search);
let arm = ARMS.includes(query.get("arm") || "") ? query.get("arm")! : "l";
let current: State | null = null;
let busy = false;

const mm = (values: number[] | undefined) => values ? values.map((value) => (value * 1000).toFixed(1)).join(", ") : "—";
const fmt = (value: number | null | undefined, digits = 2) => value === null || value === undefined ? "—" : value.toFixed(digits);
function escapeHtml(value: unknown): string {
  return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function showMessage(kind: "ok" | "error" | "warn", lines: string[]) {
  const box = $("#message");
  box.className = kind === "ok" ? "message" : kind === "warn" ? "notice" : "error";
  box.textContent = lines.join("\n");
}

async function call(path: string, body?: unknown): Promise<any> {
  const response = await fetch(path, body === undefined ? { cache: "no-store" } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function run(action: () => Promise<void>) {
  if (busy) return;
  busy = true;
  render();
  try { await action(); } catch (error) { showMessage("error", [String((error as Error).message || error)]); }
  busy = false;
  render();
}

function render() {
  const state = current;
  $<HTMLSelectElement>("#arm").value = arm;
  const toolSelect = $<HTMLSelectElement>("#tool");
  if (state) {
    toolSelect.innerHTML = state.tools.map((tool) => `<option value="${escapeHtml(tool)}">${escapeHtml(tool)}${tool === state.default_tool ? "（默认）" : ""}</option>`).join("");
    toolSelect.value = state.tool;
  }
  $("#current-xyz").textContent = state ? mm(state.current.xyz_m) : "—";
  $("#sha").textContent = state ? `yaml ${state.sha.slice(0, 8)}` : "";
  $("#samples").innerHTML = (state?.samples || []).map((sample) => `
    <tr class="${sample.excluded ? "excluded" : ""}">
      <td>${sample.index + 1}</td><td class="mono">${escapeHtml(sample.time.slice(11))}</td>
      <td class="mono">${sample.joints_deg.map((value) => value.toFixed(1)).join(", ")}</td>
      <td class="mono">${mm(sample.position_m)}</td>
      <td class="mono ${sample.residual_mm !== null && state && sample.residual_mm > state.thresholds.max_rms_mm ? "bad" : ""}">${fmt(sample.residual_mm)}</td>
      <td><input type="checkbox" data-exclude="${sample.index}" ${sample.excluded ? "checked" : ""} ${busy ? "disabled" : ""} /></td>
      <td><button class="button ghost small" type="button" data-delete="${sample.index}" ${busy ? "disabled" : ""}>删除</button></td>
    </tr>`).join("") || `<tr><td colspan="7" class="muted">还没有样本</td></tr>`;
  const solution = state?.solution;
  $("#solution-xyz").textContent = solution?.solved ? mm(solution.xyz_m) : "—";
  $("#solution-delta").textContent = solution?.solved ? mm(solution.delta_m) : "—";
  $("#solution-tip").textContent = solution?.solved ? mm(solution.tip_base_m) : "—";
  $("#solution-spread").textContent = solution?.solved
    ? `${fmt(solution.max_mm)} mm / ${fmt(solution.max_rotation_spread_deg, 0)}°` : "—";
  $("#checks").innerHTML = Object.entries(solution?.checks || {}).map(([name, check]) => `
    <li data-check="${escapeHtml(name)}" class="${check.ok ? "pass" : "fail"}">${check.ok ? "✓" : "✗"} ${escapeHtml(CHECK_LABELS[name] || name)}：
      <span class="mono">${typeof check.value === "number" ? (Number.isInteger(check.value) ? check.value : check.value.toFixed(3)) : "∞"}</span>
      <span class="muted">（${name === "min_samples" ? "≥" : "≤"} ${check.limit}）</span></li>`).join("");
  $<HTMLButtonElement>("#apply").disabled = busy || !solution?.applicable;
  $<HTMLButtonElement>("#sample").disabled = busy || !state;
  $<HTMLButtonElement>("#clear").disabled = busy || !state?.samples.length;
}

async function load() {
  current = await call(`/api/tool-calib/state?arm=${arm}`);
}

function confirmApply() {
  const state = current!;
  const solution = state.solution;
  $("#confirm-body").innerHTML = `<ul class="confirm-summary">
    <li>${escapeHtml(state.arm)} / ${escapeHtml(state.tool)}：<span class="mono">${mm(state.current.xyz_m)}</span> → <strong class="mono">${mm(solution.xyz_m)}</strong> mm</li>
    <li>RMS <span class="mono">${fmt(solution.rms_mm)}</span> mm，样本 ${solution.checks.min_samples.value} 个，条件数 <span class="mono">${fmt(solution.condition, 1)}</span></li>
    <li>写入前自动备份；写入后驱动立即重载该工具并回读校验。</li></ul>`;
  $<HTMLDialogElement>("#confirm-dialog").showModal();
}

function reportApply(result: ApplyResult) {
  current = result.state;
  const lines = [`已写入 realman_coordinates.yaml：${mm(result.write.before)} → ${mm(result.write.after)} mm（备份 ${result.write.backup}）`];
  const restart = result.restart_needed.length ? [`需要重启后才使用新值：${result.restart_needed.join("、")}`] : [];
  if (result.reload.success) {
    $("#reload").hidden = true;
    showMessage("ok", [...lines, `控制器已生效：${result.reload.active_name || "（该工具未被选中）"}`, ...restart]);
  } else {
    $("#reload").hidden = false;
    showMessage("warn", [...lines, `文件已保存，控制器未生效：${result.reload.message}（API2 ${result.reload.api2_status}）`, "停止运动后点“重试生效”，或重启驱动按文件恢复。", ...restart]);
  }
}

$<HTMLSelectElement>("#arm").addEventListener("change", (event) => run(async () => {
  arm = (event.target as HTMLSelectElement).value;
  history.replaceState(null, "", `?arm=${arm}`);
  $("#reload").hidden = true;
  $("#message").textContent = "";
  await load();
}));
$<HTMLSelectElement>("#tool").addEventListener("change", (event) => run(async () => {
  const tool = (event.target as HTMLSelectElement).value;
  if (current?.samples.length && !confirm("切换工具会清空本臂已有样本，继续？")) { render(); return; }
  current = await call("/api/tool-calib/select", { arm, tool });
}));
$("#sample").addEventListener("click", () => run(async () => {
  current = await call("/api/tool-calib/sample", { arm, tool: current!.tool });
  showMessage("ok", [`已采样第 ${current!.samples.length} 个点`]);
}));
$("#clear").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂全部样本？")) return;
  current = await call("/api/tool-calib/delete", { arm });
}));
$("#samples").addEventListener("change", (event) => {
  const input = event.target as HTMLInputElement;
  if (!input.dataset.exclude) return;
  run(async () => { current = await call("/api/tool-calib/exclude", { arm, index: Number(input.dataset.exclude), excluded: input.checked }); });
});
$("#samples").addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-delete]");
  if (!button) return;
  run(async () => { current = await call("/api/tool-calib/delete", { arm, index: Number(button.dataset.delete) }); });
});
$("#apply").addEventListener("click", confirmApply);
$<HTMLDialogElement>("#confirm-dialog").addEventListener("close", () => {
  if ($<HTMLDialogElement>("#confirm-dialog").returnValue !== "apply") return;
  run(async () => reportApply(await call("/api/tool-calib/apply", { arm, tool: current!.tool, expected_sha: current!.sha })));
});
$("#reload").addEventListener("click", () => run(async () => {
  const result = await call("/api/tool-calib/reload", { arm, tool: current!.tool });
  current = result.state;
  if (result.reload.success) { $("#reload").hidden = true; showMessage("ok", [`控制器已生效：${result.reload.active_name}`]); }
  else showMessage("warn", [`控制器仍未生效：${result.reload.message}`]);
}));

run(load);
