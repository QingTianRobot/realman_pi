import { expect, test } from "@playwright/test";

const baseSnapshot = {
  type: "recording_snapshot",
  recording: { state: 0, detail: "实时观测", elapsed_sec: 0, remaining_sec: 0, dropped_samples: 0 },
  arms: {}, grippers: {}, preview_cameras: {},
};
const side = (name: string) => ({
  state: "live", pose_topic: `/pika_pose_${name}`, frame_id: "pika_world", position_m: [0, 0, 0],
  orientation_xyzw: [0, 0, 0, 1], pose_age_ms: 8, speed_mps: 0, command_topic: `/pika/${name}/cartesian_velocity`,
  command_active: false, command_frame_id: "", command_linear_mps: null, command_angular_radps: null, command_age_ms: null,
});
const axes = (ms: number) => ({ calibrated_ms: ms, origin: [0, 0, 0], x: [0, -0.9, 0.44], y: [0, 0.44, 0.9], z: [-1, 0, 0] });
const frame = (ms: number, right: number[] | null) => JSON.stringify({
  ...baseSnapshot,
  pika: {
    sides: { l: side("l"), r: side("r") }, axes: axes(ms),
    base_positions: { l: { position_m: [0, -0.15, 0], age_ms: 20 }, r: right && { position_m: right, age_ms: 20 } },
  },
});

async function openWithAxisButton(page: import("@playwright/test").Page) {
  await page.route("**/api/layout", async (route) => {
    const response = await route.fetch();
    route.fulfill({ response, json: { ...(await response.json()), pika_axis_calibration: true } });
  });
  page.on("dialog", (dialog) => dialog.accept());
}

test("judgeStep passes, fails and waits at ±0.10 m", async ({ page }) => {
  await page.goto("/");
  const results = await page.evaluate(async () => {
    const { judgeStep } = await import("/src/pika-axis-check.ts");
    return [
      judgeStep("right", [0, 0, 0], [0, 0.12, 0]).state,
      judgeStep("right", [0, 0, 0], [0, -0.12, 0]).state,
      judgeStep("right", [0, 0, 0], [0.3, 0.05, 0]).state,
      judgeStep("forward", [0, 0, 0], [-0.11, 0, 0]).state,
      judgeStep("forward", [0, 0, 0], [0.11, 0, 0]).state,
    ];
  });
  expect(results).toEqual(["pass", "fail", "pending", "pass", "fail"]);
});

test("坐标轴标定 waits for new axes, then passes right and forward", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.15, 0])); });
  let posted = 0;
  await page.route("**/api/pika/calibrate-axes", (route) => { posted += 1; route.fulfill({ json: { ok: true, action: "calibrate_axes" } }); });
  await openWithAxisButton(page);
  await page.goto("/");

  const button = page.locator("#pika-axis-calibrate");
  const line = page.locator("#pika-axis-line");
  await expect(button).toBeVisible({ timeout: 15_000 });
  await button.click();
  await expect(line).toContainText("等待两个 Pika 静止取样");
  expect(posted).toBe(1);

  send(frame(2000, [0, 0.15, 0]));
  send(frame(2000, [0, 0.15, 0]));
  await expect(line).toContainText("① 把右 Pika 向右移约 15 cm");
  send(frame(2000, [0.01, 0.28, 0]));
  await expect(line).toContainText("② 把右 Pika 向前");
  send(frame(2000, [0.01, 0.28, 0]));
  send(frame(2000, [-0.12, 0.28, 0]));
  await expect(line).toContainText("坐标轴正确");
  await expect(line).toHaveAttribute("data-tone", "ok");
});

test("坐标轴标定 reports reversed Y", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.15, 0])); });
  await page.route("**/api/pika/calibrate-axes", (route) => route.fulfill({ json: { ok: true } }));
  await openWithAxisButton(page);
  await page.goto("/");

  await page.locator("#pika-axis-calibrate").click();
  await expect(page.locator("#pika-axis-line")).toContainText("等待两个 Pika 静止取样");
  send(frame(3000, [0, 0.15, 0]));
  send(frame(3000, [0, 0.15, 0]));
  send(frame(3000, [0, 0.0, 0]));
  await expect(page.locator("#pika-axis-line")).toContainText("Y 反了");
  await expect(page.locator("#pika-axis-line")).toHaveAttribute("data-tone", "warn");
});

test("坐标轴标定 shows a refusal", async ({ page }) => {
  await page.routeWebSocket("/ws", (socket) => socket.send(frame(1000, [0, 0, 0])));
  await page.route("**/api/pika/calibrate-axes", (route) =>
    route.fulfill({ status: 409, json: { ok: false, error: "录制进行中，不能标定坐标轴" } }));
  await openWithAxisButton(page);
  await page.goto("/");
  await page.locator("#pika-axis-calibrate").click();
  await expect(page.locator("#pika-axis-line")).toContainText("录制进行中，不能标定坐标轴");
});

test("坐标轴标定 waits on Pika 无数据 after new axes, then baselines on the first fresh position", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.0, 0])); });
  await page.route("**/api/pika/calibrate-axes", (route) => route.fulfill({ json: { ok: true } }));
  await openWithAxisButton(page);
  await page.goto("/");

  const line = page.locator("#pika-axis-line");
  await page.locator("#pika-axis-calibrate").click();
  await expect(line).toContainText("等待两个 Pika 静止取样");
  // The recorder dropped the old-frame position when the new axes arrived.
  send(frame(2000, null));
  await expect(line).toContainText("① 把右 Pika 向右移约 15 cm · Pika 无数据");
  send(frame(2000, [0, 0.15, 0]));
  await expect(line).not.toContainText("Pika 无数据");
  send(frame(2000, [0, 0.28, 0]));
  await expect(line).toContainText("② 把右 Pika 向前");
});

test("坐标轴标定 ignores a snapshot without axes when picking the previous calibration", async ({ page }) => {
  test.setTimeout(30_000);
  let send: (text: string) => void = () => undefined;
  await page.routeWebSocket("/ws", (socket) => { send = (text) => socket.send(text); socket.send(frame(1000, [0, 0.15, 0])); });
  await page.route("**/api/pika/calibrate-axes", (route) => route.fulfill({ json: { ok: true } }));
  await openWithAxisButton(page);
  await page.goto("/");

  const line = page.locator("#pika-axis-line");
  await expect(page.locator("#pika-axis-calibrate")).toBeVisible({ timeout: 15_000 });
  send(JSON.stringify(baseSnapshot));
  await page.locator("#pika-axis-calibrate").click();
  await expect(line).toContainText("等待两个 Pika 静止取样");
  send(frame(1000, [0, 0.15, 0]));
  send(frame(1000, [0, 0.15, 0]));
  await page.waitForTimeout(300);
  await expect(line).toContainText("等待两个 Pika 静止取样");
  send(frame(2000, [0, 0.15, 0]));
  await expect(line).toContainText("① 把右 Pika 向右移约 15 cm");
});

test("坐标轴标定 times out waiting for new axes without further snapshots", async ({ page }) => {
  test.setTimeout(30_000);
  await page.clock.install();
  await page.routeWebSocket("/ws", (socket) => socket.send(frame(1000, [0, 0.15, 0])));
  await page.route("**/api/pika/calibrate-axes", (route) => route.fulfill({ json: { ok: true } }));
  await openWithAxisButton(page);
  await page.goto("/");

  const line = page.locator("#pika-axis-line");
  await page.locator("#pika-axis-calibrate").click();
  await expect(line).toContainText("等待两个 Pika 静止取样");
  await page.clock.fastForward(21_000);
  await expect(line).toContainText("未完成：请把两个 Pika 静止放好，间隔 ≥ 20 cm");
  await expect(line).toHaveAttribute("data-tone", "warn");
  await expect(page.locator("#pika-axis-calibrate")).toBeEnabled();
});
