import { judgeStep, type AxisStep } from "./pika-axis-check";
import type { PikaSnapshot } from "./pika-view";

// 坐标轴标定: ask the mapper for new axes, wait for them, then walk the right-Pika hand check.
const CONFIRM = "站在机械臂后方、面向工作区；左 Pika 放左边、右 Pika 放右边，间隔 ≥ 20 cm，放好后不要碰。继续？";
const CALIBRATE_WAIT_MS = 20_000;
const STEP_MS = 30_000;
const STALE_MS = 1_000;
const CHECK_SIDE = "r";
const STEP_PROMPT: Record<AxisStep, string> = {
  right: "① 把右 Pika 向右移约 15 cm",
  forward: "② 把右 Pika 向前（工作区方向）移约 15 cm",
};

type Phase =
  | { kind: "idle" }
  | { kind: "waiting"; previous: number | null; until: number }
  | { kind: "step"; step: AxisStep; baseline: number[] | null; until: number; axesText: string };

type Result = { ok?: boolean; error?: string; output_tail?: string[] };

export function initPikaAxisCalibrate(button: HTMLButtonElement, line: HTMLElement) {
  let phase: Phase = { kind: "idle" };
  let lastAxesMs: number | null = null;

  function show(text: string, tone: "info" | "ok" | "warn" = "info") {
    line.hidden = false;
    line.dataset.tone = tone;
    line.textContent = text;
  }

  function finish(text: string, tone: "ok" | "warn") {
    phase = { kind: "idle" };
    button.disabled = false;
    show(text, tone);
  }

  async function run() {
    if (phase.kind !== "idle" || !window.confirm(CONFIRM)) return;
    button.disabled = true;
    const previous = lastAxesMs;
    show("标定中…");
    let status = 0;
    let result: Result = {};
    try {
      const response = await fetch("/api/pika/calibrate-axes", { method: "POST" });
      status = response.status;
      result = await response.json().catch(() => ({}));
    } catch (error) {
      result = { error: `请求失败：${String(error)}` };
    }
    if (status !== 200 || !result.ok) {
      const tail = result.output_tail?.length ? ` · ${result.output_tail.at(-1)}` : "";
      finish(`坐标轴标定失败：${result.error ?? `HTTP ${status}`}${tail}`, "warn");
      return;
    }
    phase = { kind: "waiting", previous, until: Date.now() + CALIBRATE_WAIT_MS };
    show("等待两个 Pika 静止取样…");
  }

  function axesText(snapshot: PikaSnapshot): string {
    const axes = snapshot.axes!;
    const vector = (values: number[]) => `(${values.map((value) => value.toFixed(3)).join(", ")})`;
    const time = new Date(axes.calibrated_ms).toLocaleTimeString("zh-CN", { hour12: false });
    return `已标定 ${time}  X${vector(axes.x)} Y${vector(axes.y)} Z${vector(axes.z)}`;
  }

  function observe(snapshot: PikaSnapshot | undefined) {
    const axesMs = snapshot?.axes?.calibrated_ms ?? null;
    const now = Date.now();
    if (phase.kind === "waiting") {
      if (snapshot && axesMs !== null && axesMs !== phase.previous) {
        phase = { kind: "step", step: "right", baseline: null, until: now + STEP_MS, axesText: axesText(snapshot) };
      } else if (now > phase.until) {
        finish("未完成：请把两个 Pika 静止放好，间隔 ≥ 20 cm", "warn");
      }
    }
    lastAxesMs = axesMs;
    if (phase.kind !== "step") return;
    const base = snapshot?.base_positions?.[CHECK_SIDE];
    if (!base || base.age_ms > STALE_MS) {
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]} · Pika 无数据`, "warn");
    } else if (phase.baseline === null) {
      phase.baseline = base.position_m;
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]}`);
    } else {
      const verdict = judgeStep(phase.step, phase.baseline, base.position_m);
      if (verdict.state === "fail") {
        finish(`${phase.axesText}\n${verdict.text}`, "warn");
        return;
      }
      if (verdict.state === "pass" && phase.step === "right") {
        phase = { kind: "step", step: "forward", baseline: null, until: now + STEP_MS, axesText: phase.axesText };
        show(`${phase.axesText}\n${STEP_PROMPT.forward}`);
        return;
      }
      if (verdict.state === "pass") {
        finish(`${phase.axesText}\n坐标轴正确`, "ok");
        return;
      }
      show(`${phase.axesText}\n${STEP_PROMPT[phase.step]} · ${verdict.text}`);
    }
    if (phase.kind === "step" && now > phase.until) {
      finish(`${phase.axesText}\n${STEP_PROMPT[phase.step]} 超时：没有看到足够的移动`, "warn");
    }
  }

  button.addEventListener("click", () => { void run(); });
  return {
    enable(on: boolean) { button.hidden = !on; },
    observe,
  };
}
