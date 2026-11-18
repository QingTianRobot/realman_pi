// Pure judgement of the 坐标轴标定 hand check: right Pika to the right (+Y), then forward (−X).
export type AxisStep = "right" | "forward";
export type StepResult = { state: "pending" | "pass" | "fail"; text: string };

export const AXIS_THRESHOLD_M = 0.1;

const fmt = (value: number) => `${value >= 0 ? "+" : ""}${value.toFixed(3)}`;

export function deltaText(baseline: number[], current: number[]): string {
  const [dx, dy, dz] = current.map((value, index) => value - baseline[index]);
  return `dX ${fmt(dx)}  dY ${fmt(dy)}  dZ ${fmt(dz)} m`;
}

export function judgeStep(step: AxisStep, baseline: number[], current: number[]): StepResult {
  const delta = current.map((value, index) => value - baseline[index]);
  const text = deltaText(baseline, current);
  if (step === "right") {
    if (delta[1] >= AXIS_THRESHOLD_M) return { state: "pass", text };
    if (delta[1] <= -AXIS_THRESHOLD_M) return { state: "fail", text: `Y 反了：确认左右 Pika 没放反、人站在机械臂后方，再标定一次（${text}）` };
    return { state: "pending", text };
  }
  if (delta[0] <= -AXIS_THRESHOLD_M) return { state: "pass", text };
  if (delta[0] >= AXIS_THRESHOLD_M) return { state: "fail", text: `X 反了：确认人站在机械臂后方、面向工作区，再标定一次（${text}）` };
  return { state: "pending", text };
}
