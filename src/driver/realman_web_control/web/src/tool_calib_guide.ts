// Step-by-step guidance for /tool-calib.html. Pure functions over the server state and the
// page's own flags: the step shown is always derived, never stored.

export type SaveMode = "overwrite" | "new";
export type GuideUi = { targetConfirmed: boolean; pointReady: boolean; saved: boolean; finished: boolean; mode: SaveMode; reloadOk: boolean };
export type GuideCheck = { ok: boolean; value: number | null; limit: number };
export type GuideSample = {
  index: number; excluded: boolean; residual_mm: number | null; min_angle_deg: number | null; closest_index: number | null;
};
export type GuideVerify = {
  tool: string; count: number; min_samples: number; spread_max_mm: number | null; spread_rms_mm: number | null; passed: boolean | null;
};
export type GuideState = {
  tool: string;
  active_tool?: string | null;
  samples: GuideSample[];
  solution: { solved: boolean; applicable: boolean; applicable_new: boolean; checks: Record<string, GuideCheck> };
  thresholds: Record<string, number>;
  guidance: { min_pose_angle_deg: number; verify_max_spread_mm: number };
  verify: GuideVerify | null;
  restart_needed: string[];
};
export type Guide = { step: number; title: string; lines: string[]; tone: "info" | "warn" | "ok" };

export const STEPS = ["选臂和工具", "准备参考尖点", "第一个样本", "换姿态继续采样", "检查结果", "保存", "复测", "收尾"];
// rms_mm is informational only — a large residual does not block saving.
export const OVERWRITE_GATES = ["min_samples", "condition", "delta_m"];
export const NEW_GATES = ["min_samples", "condition", "offset_m"];

export function gatesFor(mode: SaveMode): string[] {
  return mode === "new" ? NEW_GATES : OVERWRITE_GATES;
}

export function validCount(state: GuideState): number {
  return state.samples.filter((sample) => !sample.excluded).length;
}

export function currentStep(state: GuideState | null, ui: GuideUi): number {
  if (!state || !ui.targetConfirmed) return 1;
  if (ui.saved) return ui.finished || state.verify?.passed === true ? 8 : 7;
  const valid = validCount(state);
  if (valid === 0) return ui.pointReady ? 3 : 2;
  if (valid < state.thresholds.min_samples) return 4;
  const ok = ui.mode === "new" ? state.solution.applicable_new : state.solution.applicable;
  return ok ? 6 : 5;
}

export function poseWarning(state: GuideState): string | null {
  const last = [...state.samples].reverse().find((sample) => !sample.excluded);
  if (!last || last.min_angle_deg === null || last.closest_index === null) return null;
  const limit = state.guidance.min_pose_angle_deg;
  if (last.min_angle_deg >= limit) return null;
  return `第 ${last.index + 1} 个样本和第 ${last.closest_index + 1} 个太像（只差 ${last.min_angle_deg.toFixed(0)}°，要求 ≥ ${limit}°），`
    + "几乎不提供信息，建议删除后换个姿态重采。";
}

function worstSample(state: GuideState): GuideSample | null {
  let worst: GuideSample | null = null;
  for (const sample of state.samples) {
    if (sample.excluded || sample.residual_mm === null) continue;
    if (!worst || (worst.residual_mm ?? 0) < sample.residual_mm) worst = sample;
  }
  return worst;
}

export function gateAdvice(state: GuideState, mode: SaveMode): string[] {
  const lines: string[] = [];
  for (const name of gatesFor(mode)) {
    const check = state.solution.checks[name];
    if (!check || check.ok) continue;
    if (name === "min_samples") {
      lines.push(`样本不够：还差 ${check.limit - (check.value ?? 0)} 个，继续换姿态采样。`);
    } else if (name === "condition") {
      lines.push("姿态变化不够，解不稳定：再加 1–2 个绕之前没用过的轴转出来的姿态（例如前面都是前后倾，就加左右倾或绕工具轴转）。");
    } else if (name === "delta_m") {
      lines.push(`结果与现值相差超过 ${(check.limit * 1000).toFixed(0)} mm：通常是采样时不是同一个尖点，或者选错了工具。确认后重采；如果这本来就是另一个工具，改用”另存为新工具”。`);
    } else if (name === "offset_m") {
      lines.push(`结果离法兰超过 ${(check.limit * 1000).toFixed(0)} mm，几乎肯定是采样出错，检查尖点和每个样本。`);
    }
  }
  return lines;
}

export function guideFor(step: number, state: GuideState | null, ui: GuideUi): Guide {
  const title = `第 ${step} 步：${STEPS[step - 1]}`;
  const warning = state ? poseWarning(state) : null;
  switch (step) {
    case 1: {
      const lines: string[] = [
        `在上方选择要标定的臂，以及”基于哪个工具”。另存为新工具时，新工具的姿态和负载从这个工具复制。`,
        "采样读的是法兰位姿，控制器当前用哪个工具不影响结果。",
        `确认后点”下一步”。`,
      ];
      if (state !== null && state.active_tool === null) {
        lines.push("驱动没有发布坐标状态，先检查 bringup 是否在运行。");
      }
      return { step, title, tone: state?.active_tool === null ? "warn" : "info", lines };
    }
    case 2:
      return { step, title, tone: "info", lines: [
        "在这条臂的工作范围内固定一个尖的参考点（顶针、锥尖），确保它不会被碰动。",
        "工具尖端要能从多个方向接近这个点。尖点越尖、固定越牢，结果越准。",
        `准备好后点“已准备好”。`,
      ] };
    case 3:
      return { step, title, tone: "info", lines: [
        "用示教器、拖动示教或 :8765 点动，把工具尖端轻轻对准尖点：刚接触，不要压弯或顶歪。",
        `停稳后点“采样当前位姿”。`,
      ] };
    case 4: {
      const missing = state ? state.thresholds.min_samples - validCount(state) : 0;
      const lines = [
        `抬起工具，绕尖点转到一个明显不同的姿态，再把尖端对准同一个尖点，然后采样。还差 ${missing} 个样本。`,
        "每次至少转 30°，并且换着绕不同的轴：前后倾、左右倾、绕工具轴转。",
      ];
      return { step, title, tone: warning ? "warn" : "info", lines: warning ? [...lines, warning] : lines };
    }
    case 5: {
      const advice = state ? gateAdvice(state, ui.mode) : [];
      const lines = ["看下面的求解结果。没通过的检查和处理办法：", ...advice];
      return { step, title, tone: "warn", lines: warning ? [...lines, warning] : lines };
    }
    case 6: {
      const rms = state?.solution.checks["rms_mm"];
      const rmsVal = typeof rms?.value === "number" ? rms.value.toFixed(2) : null;
      const maxRms = state?.thresholds.max_rms_mm ?? 1.0;
      const saveLines: string[] = [
        "检查全部通过。选择保存方式：",
        `覆盖：把结果写进当前工具 ${state?.tool ?? ""}。`,
        `另存为新工具：起一个新名字（字母开头，只含字母、数字、下划线，最多 9 个字符），姿态和负载从 ${state?.tool ?? ""} 复制。`,
        "保存会先自动备份，再写入 realman_coordinates.yaml，并立即加载进控制器。",
      ];
      if (rmsVal !== null) {
        saveLines.push(`本次残差 RMS ${rmsVal} mm（会写进配置注释，并显示在工具列表里）。`);
        if (rms && typeof rms.value === "number" && rms.value > maxRms) {
          const worst = worstSample(state!);
          saveLines.push(`残差偏大：可以保存，但建议排除残差最大的样本${worst ? `（第 ${worst.index + 1} 个）` : ""}或补采后再保存。`);
        }
      }
      return { step, title, tone: "ok", lines: saveLines };
    }
    case 7: {
      const verify = state?.verify ?? null;
      const limit = state?.guidance.verify_max_spread_mm ?? 0.5;
      const minSamples = verify?.min_samples ?? 4;
      const lines: string[] = [];
      if (!ui.reloadOk) {
        lines.push(`文件已保存，但控制器尚未取到新值——先点”重试生效”或工具列表里的”重载”，再做复测。`);
      } else {
        lines.push(`新值已生效。用同一个尖点再采 ${minSamples} 个不同姿态（下方”复测采样”），检查尖端位置是否重合。`);
      }
      if (verify) lines.push(`已采 ${verify.count}/${verify.min_samples} 个。`);
      if (verify?.passed === false) {
        lines.push(`尖端位置离散 ${(verify.spread_max_mm ?? 0).toFixed(2)} mm，超过 ${limit} mm。先用示教器的法兰读数核对 flange_pose，不要直接再标一次。`);
      }
      lines.push(`也可以点”跳过复测”。`);
      return { step, title, tone: verify?.passed === false || !ui.reloadOk ? "warn" : "info", lines };
    }
    default: {
      const verify = state?.verify ?? null;
      const lines = [
        verify?.passed ? `复测通过：尖端位置离散 ${(verify.spread_max_mm ?? 0).toFixed(2)} mm。` : "已跳过复测。",
        `以下服务要重启才会用新值：${(state?.restart_needed ?? []).join("、")}。`,
        `新工具可以在下方工具列表里“切换为当前工具”或“设为默认”。`,
        `点“开始新的标定”可以清空样本重新开始。`,
      ];
      return { step, title, tone: "ok", lines };
    }
  }
}

export function guide(state: GuideState | null, ui: GuideUi): Guide {
  return guideFor(currentStep(state, ui), state, ui);
}
