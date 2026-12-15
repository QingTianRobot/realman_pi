import "./theme.css";
import "./tool_calib.css";
import { ARM_ICON_SVG } from "./arm_icon";
import { STEPS, currentStep, gatesFor, guideFor, poseWarning, type GuideUi, type SaveMode } from "./tool_calib_guide";

// /tool-calib.html: touch one fixed point with the tool tip in several orientations, solve the
// tool offset, then overwrite a tool or save it as a new named tool in
// config/ros/realman_coordinates.yaml; the driver loads it at once. A guide tells the operator
// what to do at every step.

type Check = { ok: boolean; value: number | null; limit: number };
type Solution = {
  solved: boolean; applicable: boolean; applicable_new: boolean; checks: Record<string, Check>; residuals_mm: number[];
  xyz_m?: number[]; tip_base_m?: number[]; delta_m?: number[]; rms_mm?: number; max_mm?: number;
  condition?: number | null; max_rotation_spread_deg?: number;
};
type Sample = {
  index: number; time: string; joints_deg: number[]; position_m: number[]; quaternion_wxyz: number[];
  active_tool: string; excluded: boolean; residual_mm: number | null; min_angle_deg: number | null; closest_index: number | null;
};
type ToolEntry = { name: string; controller_name: string; xyz_m: number[]; is_default: boolean; is_active: boolean };
type Verify = {
  tool: string; xyz_m: number[]; count: number; min_samples: number; samples: { index: number; time: string; tip_m: number[] }[];
  spread_max_mm: number | null; spread_rms_mm: number | null; passed: boolean | null;
};
type State = {
  arm: string; tools: string[]; default_tool: string; tool: string; active_tool: string | null; tool_entries: ToolEntry[];
  current: { xyz_m: number[]; quaternion_wxyz: number[] }; sha: string; samples: Sample[]; solution: Solution;
  thresholds: Record<string, number>; guidance: { min_pose_angle_deg: number; verify_max_spread_mm: number };
  verify: Verify | null; restart_needed: string[];
};
type Reload = { success: boolean; api2_status: number; active_name: string; applied_xyz_m: number[]; message: string };
type Select = { success: boolean; api2_status: number; active_name: string; message: string };
type SaveResult = { state: State; write: { before?: number[]; after: number[]; backup: string; sha: string; name?: string };
  reload: Reload; restart_needed: string[] };

const CHECK_LABELS: Record<string, string> = {
  min_samples: "有效样本数", rms_mm: "残差 RMS (mm)", condition: "姿态条件数", delta_m: "与现值差 (m)", offset_m: "离法兰距离 (m)",
};
const ARMS = ["l", "m", "r"];
const NAME_RULE = /^[A-Za-z][A-Za-z0-9_]{0,8}$/;
// Bare words PyYAML reads as booleans or null (yaml.safe_load(name) != name).
const YAML_WORDS = new Set(["yes", "Yes", "YES", "no", "No", "NO", "true", "True", "TRUE", "false", "False", "FALSE",
  "on", "On", "ON", "off", "Off", "OFF", "null", "Null", "NULL"]);

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel tc-guide">
      <ol id="stepper" class="tc-stepper">${STEPS.map((title, index) => `<li data-step="${index + 1}"><span>${index + 1}</span>${title}</li>`).join("")}</ol>
      <div id="guide" class="tc-guide-box">
        <h2 id="guide-title"></h2>
        <ul id="guide-lines"></ul>
        <div class="tc-row">
          <button id="guide-next" class="button primary" type="button" hidden>下一步</button>
          <button id="guide-back" class="button ghost" type="button" hidden>回到当前步骤</button>
          <button id="guide-skip" class="button ghost" type="button" hidden>跳过复测</button>
          <button id="guide-restart" class="button ghost" type="button" hidden>开始新的标定</button>
        </div>
      </div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${ARMS.map((arm) => `<option value="${arm}">${arm}</option>`).join("")}</select></label>
        <label>基于工具<select id="tool"></select></label>
        <div class="tc-current">当前 xyz (mm)：<strong id="current-xyz" class="mono">—</strong></div>
        <div class="tc-current">控制器当前工具：<strong id="active-tool" class="mono">—</strong></div>
      </div>
      <p class="hint">样本只保存在 web_control 进程内，重启即丢失。</p>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SAMPLES</span><h2>采样</h2></div>
        <div class="tc-row"><button id="sample" class="button primary" type="button">采样当前位姿</button><button id="clear" class="button ghost" type="button">清空</button></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>关节角 (deg)</th><th>法兰位置 (mm)</th><th>残差 (mm)</th><th>与最近姿态差</th><th>排除</th><th></th></tr></thead><tbody id="samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SOLUTION</span><h2>求解与保存</h2></div>
        <div class="tc-row"><button id="apply" class="button primary" type="button" disabled>覆盖保存</button><button id="reload" class="button ghost" type="button" hidden>重试生效</button></div></div>
      <dl class="tc-solution">
        <div><dt>新 xyz (mm)</dt><dd id="solution-xyz" class="mono">—</dd></div>
        <div><dt>与现值差 (mm)</dt><dd id="solution-delta" class="mono">—</dd></div>
        <div><dt>尖点 BASE (mm)</dt><dd id="solution-tip" class="mono">—</dd></div>
        <div><dt>最大残差 / 最大转角</dt><dd id="solution-spread" class="mono">—</dd></div>
      </dl>
      <div class="tc-save">
        <label><input type="radio" name="mode" id="mode-overwrite" value="overwrite" checked /> 覆盖 <strong id="mode-tool"></strong></label>
        <label><input type="radio" name="mode" id="mode-new" value="new" /> 另存为新工具</label>
        <input id="new-name" type="text" maxlength="9" placeholder="新工具名，如 pen" autocomplete="off" disabled />
        <span id="name-error" class="tc-name-error"></span>
      </div>
      <ul id="checks" class="tc-checks"></ul>
      <div id="message" role="status" aria-live="polite"></div>
    </section>
    <section class="panel" id="verify-panel" hidden>
      <div class="panel-title"><div><span class="eyebrow">VERIFY</span><h2>复测</h2></div>
        <div class="tc-row"><button id="verify-sample" class="button primary" type="button">复测采样</button><button id="verify-clear" class="button ghost" type="button">清空复测</button></div></div>
      <p id="verify-summary" class="hint"></p>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>尖端 BASE (mm)</th></tr></thead><tbody id="verify-samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TOOLS</span><h2>工具列表</h2></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>名字</th><th>xyz (mm)</th><th>状态</th><th></th></tr></thead><tbody id="tool-list"></tbody></table></div>
      <p id="active-default-hint" class="hint" hidden></p>
      <p class="hint">“切换为当前工具”立即生效，驱动重启后回到默认工具。“设为默认”写入 yaml 并立即切换；自定义 IK 和重连后的默认选择在驱动重启后才使用新工具。“重载”把工具当前值从 yaml 再推进控制器（不切换）。</p>
    </section>
  </main>
  <dialog id="confirm-dialog" class="confirm-dialog"><form method="dialog" class="tc-dialog">
    <h2 id="confirm-title">写入并生效？</h2><div id="confirm-body"></div>
    <div class="dialog-actions"><button class="button ghost" value="cancel">取消</button><button id="confirm-apply" class="button primary" value="apply">写入并生效</button></div>
  </form></dialog>`;

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const query = new URLSearchParams(location.search);
let arm = ARMS.includes(query.get("arm") || "") ? query.get("arm")! : "l";
let current: State | null = null;
let busy = false;
let reloadTarget = "";
let reviewStep: number | null = null;
const freshUi = (): GuideUi => ({ targetConfirmed: false, pointReady: false, saved: false, finished: false, mode: "overwrite", reloadOk: true });
let ui = freshUi();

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

function setState(state: State) {
  current = state;
  reviewStep = null;
}

function nameError(): string | null {
  if (ui.mode !== "new") return null;
  const name = $<HTMLInputElement>("#new-name").value.trim();
  if (!name) return "请输入新工具名";
  if (!NAME_RULE.test(name)) return "字母开头，只含字母、数字、下划线，最多 9 个字符";
  if (YAML_WORDS.has(name)) return "这个名字会被 YAML 读成布尔或空值，换一个";
  if (current?.tool_entries.some((entry) => entry.name === name || entry.controller_name === name)) {
    return `臂 ${arm} 已有工具 ${name}`;
  }
  return null;
}

function renderGuide(state: State | null) {
  const step = currentStep(state, ui);
  const shown = reviewStep ?? step;
  const view = guideFor(shown, state, ui);
  $("#guide-title").textContent = view.title;
  $("#guide-lines").innerHTML = view.lines.map((line) => `<li>${escapeHtml(line)}</li>`).join("");
  $("#guide").className = `tc-guide-box ${view.tone}`;
  document.querySelectorAll<HTMLLIElement>("#stepper li").forEach((item) => {
    const number = Number(item.dataset.step);
    item.className = number === shown ? "current" : number < step ? "done" : "todo";
  });
  const reviewing = reviewStep !== null;
  const next = $<HTMLButtonElement>("#guide-next");
  next.hidden = reviewing || (step !== 1 && step !== 2);
  next.textContent = step === 2 ? "已准备好" : "下一步";
  next.disabled = busy || !state;
  $("#guide-back").hidden = !reviewing;
  $("#guide-skip").hidden = reviewing || step !== 7;
  $("#guide-restart").hidden = reviewing || step !== 8;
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
  $("#active-tool").textContent = state?.active_tool ?? "未知";
  $("#sha").textContent = state ? `yaml ${state.sha.slice(0, 8)}` : "";
  const minAngle = state?.guidance.min_pose_angle_deg ?? 20;
  $("#samples").innerHTML = (state?.samples || []).map((sample) => `
    <tr class="${sample.excluded ? "excluded" : ""}">
      <td>${sample.index + 1}</td><td class="mono">${escapeHtml(sample.time.slice(11))}</td>
      <td class="mono">${sample.joints_deg.map((value) => value.toFixed(1)).join(", ")}</td>
      <td class="mono">${mm(sample.position_m)}</td>
      <td class="mono ${sample.residual_mm !== null && state && sample.residual_mm > state.thresholds.max_rms_mm ? "bad" : ""}">${fmt(sample.residual_mm)}</td>
      <td class="mono ${sample.min_angle_deg !== null && sample.min_angle_deg < minAngle ? "warn" : ""}">${sample.min_angle_deg === null ? "—" : `${sample.min_angle_deg.toFixed(0)}°（#${(sample.closest_index ?? 0) + 1}）`}</td>
      <td><input type="checkbox" data-exclude="${sample.index}" ${sample.excluded ? "checked" : ""} ${busy ? "disabled" : ""} /></td>
      <td><button class="button ghost small" type="button" data-delete="${sample.index}" ${busy ? "disabled" : ""}>删除</button></td>
    </tr>`).join("") || `<tr><td colspan="8" class="muted">还没有样本</td></tr>`;
  const solution = state?.solution;
  $("#solution-xyz").textContent = solution?.solved ? mm(solution.xyz_m) : "—";
  $("#solution-delta").textContent = solution?.solved ? mm(solution.delta_m) : "—";
  $("#solution-tip").textContent = solution?.solved ? mm(solution.tip_base_m) : "—";
  $("#solution-spread").textContent = solution?.solved
    ? `${fmt(solution.max_mm)} mm / ${fmt(solution.max_rotation_spread_deg, 0)}°` : "—";
  const gates = gatesFor(ui.mode);
  const gateItems = Object.entries(solution?.checks || {}).filter(([name]) => gates.includes(name)).map(([name, check]) => `
    <li data-check="${escapeHtml(name)}" class="${check.ok ? "pass" : "fail"}">${check.ok ? "✓" : "✗"} ${escapeHtml(CHECK_LABELS[name] || name)}：
      <span class="mono">${typeof check.value === "number" ? (Number.isInteger(check.value) ? check.value : check.value.toFixed(3)) : "∞"}</span>
      <span class="muted">（${name === "min_samples" ? "≥" : "≤"} ${check.limit}）</span></li>`);
  const rmsCheck = solution?.checks?.["rms_mm"];
  const rmsItem = rmsCheck
    ? `<li data-check="rms_mm" class="info">残差 RMS (mm)：<span class="mono">${typeof rmsCheck.value === "number" ? rmsCheck.value.toFixed(3) : "∞"}</span>（仅记录，不作为门槛）</li>`
    : "";
  $("#checks").innerHTML = gateItems.join("") + rmsItem;
  $("#mode-tool").textContent = state?.tool ?? "";
  const nameInput = $<HTMLInputElement>("#new-name");
  nameInput.disabled = busy || ui.mode !== "new";
  const error = nameError();
  $("#name-error").textContent = error ?? "";
  const ready = ui.mode === "new" ? Boolean(solution?.applicable_new) && !error : Boolean(solution?.applicable);
  const apply = $<HTMLButtonElement>("#apply");
  apply.textContent = ui.mode === "new" ? "另存为新工具" : "覆盖保存";
  apply.disabled = busy || !ready;
  $<HTMLButtonElement>("#sample").disabled = busy || !state;
  $<HTMLButtonElement>("#clear").disabled = busy || !state?.samples.length;

  const verify = state?.verify ?? null;
  $("#verify-panel").hidden = !verify;
  if (verify) {
    $("#verify-summary").textContent = `复测 ${verify.tool}：已采 ${verify.count}/${verify.min_samples} 个`
      + (verify.spread_max_mm === null ? "" : `，尖端位置离散 ${verify.spread_max_mm.toFixed(2)} mm（RMS ${fmt(verify.spread_rms_mm)} mm）`)
      + (verify.passed === null ? "" : verify.passed ? "，通过" : `，未通过（要求 ≤ ${state!.guidance.verify_max_spread_mm} mm）`);
    $("#verify-samples").innerHTML = verify.samples.map((sample) => `<tr><td>${sample.index + 1}</td>`
      + `<td class="mono">${escapeHtml(sample.time.slice(11))}</td><td class="mono">${mm(sample.tip_m)}</td></tr>`).join("")
      || `<tr><td colspan="3" class="muted">还没有复测样本</td></tr>`;
  }
  $<HTMLButtonElement>("#verify-sample").disabled = busy;
  $<HTMLButtonElement>("#verify-clear").disabled = busy || !verify?.count;

  $("#tool-list").innerHTML = (state?.tool_entries || []).map((entry) => {
    const c = entry.calibration;
    const calibText = c
      ? escapeHtml(`RMS ${c.rms_mm.toFixed(2)} mm · n=${c.samples} · ${c.time}${c.source ? ` · 来自 ${c.source}` : ""}`)
      : "—";
    return `<tr><td class="mono">${escapeHtml(entry.name)}</td><td class="mono">${mm(entry.xyz_m)}</td>
      <td class="mono tc-calib-info">${calibText}</td>
      <td>${entry.is_active ? `<span class="tc-badge active">当前</span>` : ""}${entry.is_default ? `<span class="tc-badge">默认</span>` : ""}</td>
      <td><button class="button ghost small" type="button" data-activate="${escapeHtml(entry.name)}" ${busy || entry.is_active ? "disabled" : ""}>切换为当前工具</button>
        <button class="button ghost small" type="button" data-default="${escapeHtml(entry.name)}" ${busy || entry.is_default ? "disabled" : ""}>设为默认</button>
        <button class="button ghost small" type="button" data-reload="${escapeHtml(entry.name)}" ${busy ? "disabled" : ""}>重载</button></td></tr>`;
  }).join("");
  // Item F: show hint when active_tool is known and differs from default's controller_name.
  const activeDefaultHint = $<HTMLParagraphElement>("#active-default-hint");
  if (state?.active_tool && state.active_tool !== (state.tool_entries.find((e) => e.is_default)?.controller_name ?? "")) {
    activeDefaultHint.textContent = `当前工具与默认工具不同：驱动重启或重连后会回到默认工具 ${state.default_tool}。`;
    activeDefaultHint.hidden = false;
  } else {
    activeDefaultHint.hidden = true;
  }
  renderGuide(state);
}

async function load() {
  setState(await call(`/api/tool-calib/state?arm=${arm}`));
}

function confirmSave() {
  const state = current!;
  const solution = state.solution;
  const name = $<HTMLInputElement>("#new-name").value.trim();
  const target = ui.mode === "new"
    ? `<li>新工具 <strong>${escapeHtml(name)}</strong>（${escapeHtml(state.arm)}）：<strong class="mono">${mm(solution.xyz_m)}</strong> mm，姿态和负载从 ${escapeHtml(state.tool)} 复制</li>`
    : `<li>${escapeHtml(state.arm)} / ${escapeHtml(state.tool)}：<span class="mono">${mm(state.current.xyz_m)}</span> → <strong class="mono">${mm(solution.xyz_m)}</strong> mm</li>`;
  $("#confirm-title").textContent = ui.mode === "new" ? "另存为新工具？" : "写入并生效？";
  $("#confirm-body").innerHTML = `<ul class="confirm-summary">${target}
    <li>RMS <span class="mono">${fmt(solution.rms_mm)}</span> mm，样本 ${solution.checks.min_samples.value} 个，条件数 <span class="mono">${fmt(solution.condition, 1)}</span></li>
    <li>写入前自动备份；写入后驱动立即${ui.mode === "new" ? "加载新工具（不切换当前工具）" : "重载该工具"}并回读校验。</li></ul>`;
  $<HTMLDialogElement>("#confirm-dialog").showModal();
}

function reportSave(result: SaveResult, mode: SaveMode, typedName?: string) {
  setState(result.state);
  ui.saved = true;
  ui.finished = false;
  ui.targetConfirmed = true; // saving implies the user worked through the guide
  ui.reloadOk = result.reload.success;
  const restart = result.restart_needed.length ? [`需要重启后才使用新值：${result.restart_needed.join("、")}`] : [];
  const rmsVal = typeof result.state.solution?.rms_mm === "number" ? result.state.solution.rms_mm.toFixed(2) : null;
  const rmsSuffix = rmsVal !== null ? `，残差 RMS ${rmsVal} mm` : "";
  const lines = mode === "new"
    ? [`已另存为新工具 ${result.write.name ?? typedName}：${mm(result.write.after)} mm${rmsSuffix}（备份 ${result.write.backup}）`]
    : [`已写入 realman_coordinates.yaml：${mm(result.write.before)} → ${mm(result.write.after)} mm${rmsSuffix}（备份 ${result.write.backup}）`];
  reloadTarget = mode === "new" ? String(result.write.name ?? typedName ?? "") : current!.tool;
  if (result.reload.success) {
    $("#reload").hidden = true;
    const loaded = mode === "new"
      ? `已加载进控制器，当前工具仍是 ${result.reload.active_name || "（未知）"}`
      : `控制器已生效：${result.reload.active_name || "（该工具未被选中）"}`;
    showMessage("ok", [...lines, loaded, ...restart]);
  } else {
    $("#reload").hidden = false;
    showMessage("warn", [...lines, `文件已保存，控制器未生效：${result.reload.message}（API2 ${result.reload.api2_status}）`, `停止运动后点“重试生效”，或重启驱动按文件恢复。`, ...restart]);
  }
}

// Read the choice before run(): run() re-renders first, which resets the select to the old value.
$<HTMLSelectElement>("#arm").addEventListener("change", (event) => {
  const chosen = (event.target as HTMLSelectElement).value;
  run(async () => {
  arm = chosen;
  history.replaceState(null, "", `?arm=${arm}`);
  $("#reload").hidden = true;
  $("#message").textContent = "";
  ui = { ...freshUi(), mode: ui.mode };
  current = null;
  render();
  await load();
  });
});
$<HTMLSelectElement>("#tool").addEventListener("change", (event) => {
  const tool = (event.target as HTMLSelectElement).value;
  run(async () => {
  if (current?.samples.length && !confirm("切换工具会清空本臂已有样本，继续？")) { render(); return; }
  setState(await call("/api/tool-calib/select", { arm, tool }));
  ui.saved = false;
  ui.finished = false;
  });
});
$("#sample").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/sample", { arm, tool: current!.tool }));
  ui.saved = false;
  ui.finished = false;
  ui.targetConfirmed = true;
  ui.pointReady = true;
  const warning = poseWarning(current!);
  if (warning) showMessage("warn", [warning]);
  else showMessage("ok", [`已采样第 ${current!.samples.length} 个点`]);
}));
$("#clear").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂全部样本？")) return;
  setState(await call("/api/tool-calib/delete", { arm }));
  ui.saved = false;
  ui.finished = false;
}));
$("#samples").addEventListener("change", (event) => {
  const input = event.target as HTMLInputElement;
  if (!input.dataset.exclude) return;
  run(async () => { setState(await call("/api/tool-calib/exclude", { arm, index: Number(input.dataset.exclude), excluded: input.checked })); });
});
$("#samples").addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-delete]");
  if (!button) return;
  run(async () => { setState(await call("/api/tool-calib/delete", { arm, index: Number(button.dataset.delete) })); });
});
document.querySelectorAll<HTMLInputElement>("input[name='mode']").forEach((input) => input.addEventListener("change", () => {
  ui.mode = input.value === "new" ? "new" : "overwrite";
  render();
}));
$("#new-name").addEventListener("input", render);
$("#apply").addEventListener("click", confirmSave);
$<HTMLDialogElement>("#confirm-dialog").addEventListener("close", () => {
  if ($<HTMLDialogElement>("#confirm-dialog").returnValue !== "apply") return;
  const mode = ui.mode;
  run(async () => {
    if (mode === "new") {
      const typedName = $<HTMLInputElement>("#new-name").value.trim();
      reportSave(await call("/api/tool-calib/save-as", { arm, name: typedName, expected_sha: current!.sha }), "new", typedName);
    } else {
      reportSave(await call("/api/tool-calib/apply", { arm, tool: current!.tool, expected_sha: current!.sha }), "overwrite");
    }
  });
});
$("#reload").addEventListener("click", () => run(async () => {
  const result = await call("/api/tool-calib/reload", { arm, tool: reloadTarget || current!.tool });
  setState(result.state);
  if (result.reload.success) {
    $("#reload").hidden = true;
    ui.reloadOk = true;
    showMessage("ok", [`控制器已生效：${result.reload.active_name}`]);
  } else showMessage("warn", [`控制器仍未生效：${result.reload.message}`]);
}));
$("#verify-sample").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/verify-sample", { arm }));
}));
$("#verify-clear").addEventListener("click", () => run(async () => {
  setState(await call("/api/tool-calib/verify-clear", { arm }));
}));
const RELOAD_HINT = `若提示未知工具，先点该行“重载”把它加载进控制器。`;
$("#tool-list").addEventListener("click", (event) => {
  const activate = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-activate]");
  const makeDefault = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-default]");
  const reloadBtn = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-reload]");
  if (activate) {
    const tool = activate.dataset.activate!;
    run(async () => {
      const result: { state: State; select: Select } = await call("/api/tool-calib/activate", { arm, tool });
      setState(result.state);
      if (result.select.success) showMessage("ok", [`已切换为当前工具：${result.select.active_name || tool}。驱动重启后回到默认工具 ${current!.default_tool}。`]);
      else showMessage("warn", [`切换失败：${result.select.message}（API2 ${result.select.api2_status}）`, RELOAD_HINT]);
    });
  } else if (makeDefault) {
    const tool = makeDefault.dataset.default!;
    if (!confirm(`把 ${tool} 设为臂 ${arm} 的默认工具？会写入 realman_coordinates.yaml 并立即切换。`)) return;
    run(async () => {
      const result: { state: State; select: Select; write: { before: string; after: string; backup: string }; restart_needed: string[] } =
        await call("/api/tool-calib/set-default", { arm, tool, expected_sha: current!.sha });
      setState(result.state);
      const restart = `自定义 IK、重连后的默认选择在驱动重启后才使用新工具。需要重启：${result.restart_needed.join("、")}`;
      if (result.select.success) showMessage("ok", [`已设为默认并已切换：${tool}（备份 ${result.write.backup}）。`, restart]);
      else showMessage("warn", [`已设为默认（yaml 已写，备份 ${result.write.backup}），但切换失败：${result.select.message}（API2 ${result.select.api2_status}）`, RELOAD_HINT, restart]);
    });
  } else if (reloadBtn) {
    const tool = reloadBtn.dataset.reload!;
    run(async () => {
      const result: { state: State; reload: Reload } = await call("/api/tool-calib/reload", { arm, tool });
      setState(result.state);
      if (result.reload.success) {
        if (ui.saved && reloadTarget === tool) ui.reloadOk = true;
        showMessage("ok", [`已重载进控制器：${result.reload.active_name || tool}`]);
      } else {
        showMessage("warn", [`重载失败：${result.reload.message}（API2 ${result.reload.api2_status}）`]);
      }
    });
  }
});
$("#stepper").addEventListener("click", (event) => {
  const item = (event.target as HTMLElement).closest<HTMLLIElement>("li[data-step]");
  if (!item) return;
  const step = Number(item.dataset.step);
  const now = currentStep(current, ui);
  reviewStep = step < now ? step : null;
  render();
});
$("#guide-next").addEventListener("click", () => {
  if (currentStep(current, ui) === 1) ui.targetConfirmed = true;
  else ui.pointReady = true;
  render();
});
$("#guide-back").addEventListener("click", () => { reviewStep = null; render(); });
$("#guide-skip").addEventListener("click", () => { ui.finished = true; render(); });
$("#guide-restart").addEventListener("click", () => run(async () => {
  if (!confirm("清空本臂样本和复测，重新开始？")) return;
  await call("/api/tool-calib/verify-clear", { arm });
  setState(await call("/api/tool-calib/delete", { arm }));
  ui = { ...freshUi(), targetConfirmed: true, mode: ui.mode, reloadOk: true };
  $("#reload").hidden = true;
  $("#message").textContent = "";
}));

run(load);
