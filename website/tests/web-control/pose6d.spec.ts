import { expect, test } from "@playwright/test";

// 1x1 transparent PNG stands in for every overlay image.
const PIXEL = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");
const OLD_RUN = "20261207T080000_000Z-aaaaaaaa";
const NEW_RUN = "20261207T081500_000Z-bbbbbbbb";

const okReport = {
  run_id: OLD_RUN, arm_id: "l", object_id: "box", started_at: 1796630400, duration_sec: 1.84,
  stages: [
    { stage: "capture", elapsed_sec: 0.01, duration_sec: 0.2 },
    { stage: "segment", elapsed_sec: 0.21, duration_sec: 0.9 },
    { stage: "pose", elapsed_sec: 1.11, duration_sec: 0.5 },
    { stage: "screen", elapsed_sec: 1.61, duration_sec: 0.2 },
    { stage: "select", elapsed_sec: 1.81, duration_sec: 0.03 },
  ],
  outcome: {
    reason: "ok", message: "selected box/0 grasp g3", score: 0.91, candidate_count: 4, instance_count: 2,
    prepare_position_m: [0.3, -0.1, 0.25], prepare_quaternion_wxyz: [0, 1, 0, 0], prepare_joint_degrees: [1, 2, 3, 4, 5, 6],
    grasp_position_m: [0.3, -0.1, 0.2], grasp_quaternion_wxyz: [0, 1, 0, 0], grasp_joint_degrees: [1, 2, 3, 4, 5, 7], object_width_m: 0.031,
  },
  instances: [
    { instance_id: "box/0", colour_index: 0, class_name: "box", confidence: 0.93, mask_pixels: 5120, valid_depth_pixels: 4800,
      pose_status: "ok", pose_score: 0.91, within_group: 2.1, reliability_threshold: 5, pose_reliable: true,
      selection_status: "selected", candidate_count: 4, rejection_reasons: [], selected: true },
    { instance_id: "box/1", colour_index: 1, class_name: "box", confidence: 0.61, mask_pixels: 900, valid_depth_pixels: 30,
      pose_status: "failed", selection_status: "rejected", selection_reason: "too_few_depth_points", candidate_count: 0,
      rejection_reasons: ["depth"], selected: false },
  ],
  grasp: { instance_id: "box/0", grasp_id: "g3", roll_degrees: 180, contact_z_base_m: 0.2, object_width_m: 0.031, joint_travel_score_deg: 12.5 },
  images: ["rgb.jpg", "yolo.jpg", "sam.jpg", "pose.jpg", "depth.jpg"],
};
const REJECTED_RUN = "20261207T083000_000Z-cccccccc";
const rejectedReport = {
  run_id: REJECTED_RUN, arm_id: "r", object_id: "eu_plug_1124", duration_sec: 1.15, image_size: [640, 480],
  stages: [{ stage: "capture", elapsed_sec: 0 }, { stage: "select", elapsed_sec: 1.1 }],
  outcome: { reason: "no_candidate", candidate_count: 0, instance_count: 2,
    message: "实例 #0：位姿可靠性筛选未通过（within_group -27.209 < 10.000）；实例 #1：抓取位 grasp_01 IK 可达性检查未完成（抓取位 IK roll 0°：timeout；准备位 IK roll 0°：timeout）；实例 #1：抓取位 grasp_02 下压角 162.8° 超过上限 40.0°" },
  instances: [
    { instance_id: "o:0", colour_index: 0, class_name: "eu", bbox: [10, 20, 60, 70], selected: false, rejection_reasons: [] },
    { instance_id: "o:1", colour_index: 1, class_name: "eu", bbox: [366, 284, 415, 333], selected: false, rejection_reasons: [],
      grasps: [
        { grasp_id: "grasp_01", status: "rejected", reason: "GRASP_CHECK_UNAVAILABLE", pixel: [390, 300], normal_tip_pixel: [390, 280] },
        { grasp_id: "grasp_02", status: "rejected", reason: "DOWN_ANGLE_EXCEEDED", down_angle_deg: 162.8, maximum_down_angle_deg: 40, pixel: [392, 310], normal_tip_pixel: [395, 330] },
      ] },
  ],
  grasp: null, images: ["pose.jpg"],
};
const failedReport = {
  run_id: NEW_RUN, arm_id: "l", object_id: "", duration_sec: 0.4, stages: [{ stage: "capture", elapsed_sec: 0.01 }, { stage: "segment", elapsed_sec: 0.2 }],
  outcome: { reason: "no_object", message: "YOLO found no object", candidate_count: 0, instance_count: 0 },
  instances: [], grasp: null, images: ["rgb.jpg", "yolo.jpg"],
};

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    class FakeWebSocket {
      readyState = 0;
      listeners: Record<string, ((event: any) => void)[]> = {};
      sent: string[] = [];
      constructor() {
        (window as any).__pose6dMessages = this.sent;
        (window as any).__pose6dSocket = this;
        setTimeout(() => {
          this.readyState = 1;
          this.emit("open", {});
          this.emit("message", { data: JSON.stringify({ type: "hello", read_only: false }) });
        }, 10);
      }
      addEventListener(type: string, callback: (event: any) => void) { (this.listeners[type] ||= []).push(callback); }
      emit(type: string, event: any) { for (const callback of this.listeners[type] || []) callback(event); }
      send(value: string) { this.sent.push(value); }
      close() { this.readyState = 3; }
    }
    (window as any).WebSocket = FakeWebSocket;
  });
  let runs = [{ run_id: OLD_RUN, reason: "ok", arm_id: "l", object_id: "box", duration_sec: 1.84, instance_count: 2, message: "selected" }];
  await page.route("**/api/pose6d/config", (route) => route.fulfill({ json: {
    default_arm: "l", arms: ["l", "r"], default_object_id: "box", object_ids: ["box", "cable"], tool_name: "tcpgrip", debug_enabled: true, keep_runs: 50,
  } }));
  await page.route("**/api/pose6d/runs?**", (route) => route.fulfill({ json: { runs } }));
  await page.route("**/api/pose6d/runs/*/*", (route) => {
    const [runId, name] = new URL(route.request().url()).pathname.split("/").slice(-2);
    if (name === "report.json") return route.fulfill({ json: runId === OLD_RUN ? okReport : runId === REJECTED_RUN ? rejectedReport : failedReport });
    return route.fulfill({ body: PIXEL, contentType: "image/png" });
  });
  (page as any).__setRuns = (value: typeof runs) => { runs = value; };
});

test("pose6d page shows the latest run's overlays, instances and grasp", async ({ page }) => {
  await page.goto("pose6d.html");
  await expect(page.getByRole("heading", { level: 1, name: "6DoF 识别监控" })).toBeVisible();
  await expect(page.locator("#image")).toHaveAttribute("src", `/api/pose6d/runs/${OLD_RUN}/pose.jpg`);
  await expect(page.locator("#grasp-state")).toHaveText("READY");
  await expect(page.locator("#grasp")).toContainText("300.0, -100.0, 250.0");
  await expect(page.locator("#grasp")).toContainText("box/0 · g3");
  await expect(page.locator("#grasp")).toContainText("300.0, -100.0, 200.0");
  await expect(page.locator("#grasp")).toContainText("31.0 mm");
  await expect(page.locator("#instances tbody tr")).toHaveCount(2);
  await expect(page.locator("#instances tbody tr.selected")).toContainText("选中");
  await expect(page.locator("#instances")).toContainText("too_few_depth_points");
  await expect(page.locator("#stages .stage.done")).toHaveCount(5);
  await page.getByRole("tab", { name: "SAM 分割" }).click();
  await expect(page.locator("#image")).toHaveAttribute("src", `/api/pose6d/runs/${OLD_RUN}/sam.jpg`);
});

test("pose6d page sends a test detection and follows live events", async ({ page }) => {
  await page.goto("pose6d.html");
  await expect(page.locator("#detect")).toBeEnabled();
  await expect(page.locator("#object")).toHaveValue("box");
  await page.locator("#arm").selectOption("r");
  await page.locator("#detect").click();
  const sent = await page.evaluate(() => (window as any).__pose6dMessages.map((value: string) => JSON.parse(value)));
  const request = sent.find((message: any) => message.type === "detect_pose6d");
  expect(request).toMatchObject({ arm_id: "r", object_id: "box", timeout_sec: 20 });
  await expect(page.locator("#detect")).toBeDisabled();

  const emit = (payload: object) => page.evaluate((data) => (window as any).__pose6dSocket.emit("message", { data: JSON.stringify(data) }), payload);
  await emit({ type: "pose6d_event", event: { type: "pose6d_stage", run_id: NEW_RUN, stage: "start", arm_id: "r", object_id: "box", elapsed_sec: 0 } });
  await emit({ type: "pose6d_event", event: { type: "pose6d_stage", run_id: NEW_RUN, stage: "capture", elapsed_sec: 0.01 } });
  await emit({ type: "pose6d_event", event: { type: "pose6d_stage", run_id: NEW_RUN, stage: "segment", elapsed_sec: 0.2 } });
  await expect(page.locator("#stages .stage.running")).toContainText("YOLO + SAM2");
  await expect(page.locator("#run-state")).toHaveText("RUNNING");

  (page as any).__setRuns([{ run_id: NEW_RUN, reason: "no_object", arm_id: "r", duration_sec: 0.4, instance_count: 0 }]);
  await emit({ type: "pose6d_event", event: { type: "pose6d_result", run_id: NEW_RUN, bundle: NEW_RUN, arm_id: "r", object_id: "box", reason: "no_object", message: "YOLO found no object", duration_sec: 0.4, instance_count: 0, candidate_count: 0 } });
  await emit({ type: "pose6d_detect_result", request_id: request.request_id, accepted: true, reason: "no_object", message: "YOLO found no object" });
  await expect(page.locator("#stages .stage.failed")).toContainText("YOLO + SAM2");
  await expect(page.locator("#run-state")).toHaveText("NO_OBJECT");
  await expect(page.locator("#grasp")).toContainText("未生成抓取");
  await expect(page.locator("#image")).toHaveAttribute("src", `/api/pose6d/runs/${NEW_RUN}/yolo.jpg`);
  await expect(page.getByRole("tab", { name: "SAM 分割" })).toBeDisabled();
  await expect(page.locator("#detect")).toBeEnabled();
});

test("pose6d page highlights the DetectPose6dTarget node of the running tree", async ({ page }) => {
  await page.goto("pose6d.html");
  await page.evaluate(() => (window as any).__pose6dSocket.emit("message", { data: JSON.stringify({
    type: "bt_runtime",
    runtime: { available: true, tree_id: "pose6d_pick", sequence: 1, timestamp_ms: 0, root_status: "RUNNING", failure_reason: "", nodes: [
      { path: "0", name: "Root", registration_name: "Sequence", kind: "Control", status: "RUNNING", failure_reason: "" },
      { path: "0/0", name: "Detect", registration_name: "DetectPose6dTarget", kind: "Action", status: "RUNNING", failure_reason: "" },
    ] },
  }) }));
  await expect(page.locator("#bt-state")).toContainText("pose6d_pick");
  await expect(page.locator("#bt-detect")).toContainText("Detect");
  await expect(page.locator(".bt-node.detect-highlight")).toHaveCount(1);
});

test("pose6d page lists one rejection per line and outlines the hovered instance", async ({ page }) => {
  (page as any).__setRuns([{ run_id: REJECTED_RUN, reason: "no_candidate", arm_id: "r", duration_sec: 1.15, instance_count: 2 }]);
  await page.goto("pose6d.html");
  const lines = page.locator("#run-summary .message-lines li");
  await expect(lines).toHaveCount(3);
  // The "；" inside the IK detail does not start a new line.
  await expect(lines.nth(1)).toContainText("准备位 IK roll 0°：timeout）");
  await expect(page.locator("#grasp .message-lines")).toHaveCount(0);  // reasons are shown once, in the pipeline panel

  await lines.nth(2).hover();
  await expect(page.locator("#image-highlight rect.instance-box")).toHaveAttribute("x", "366");
  await expect(page.locator("#image-highlight")).toContainText("#1 eu");
  await expect(page.locator(".instance-line.hovered")).toHaveCount(3);  // 2 summary lines + table row
  // The hovered line names grasp_02: the inset lists every annotated grasp with its verdict.
  await expect(page.locator("#image-highlight .grasp-inset circle")).toHaveCount(2);
  await expect(page.locator("#image-highlight")).toContainText("2 grasp_02 · 下压角 162.8° > 40°");
  await expect(page.locator("#image-highlight")).toContainText("1 grasp_01 · IK 检查失败");
  // The legend panel is widened to its longest line and stays inside the image.
  const fit = await page.evaluate(() => {
    const panel = document.querySelector(".inset-panel")!.getBoundingClientRect();
    const image = document.querySelector("#image")!.getBoundingClientRect();
    const right = Math.max(...[...document.querySelectorAll(".inset-legend")].map((text) => text.getBoundingClientRect().right));
    const legend = document.querySelector(".inset-legend")!;
    // The SVG is scaled with the image; the legend's on-screen size must match the reason lines.
    const legendPx = Number(legend.getAttribute("font-size")) * image.width / (document.querySelector("#image-highlight") as SVGSVGElement).viewBox.baseVal.width;
    const reasonPx = parseFloat(getComputedStyle(document.querySelector("#run-summary")!).fontSize);
    return { textInside: right <= panel.right, panelInside: panel.left >= image.left && panel.right <= image.right + 0.5,
      sameSize: Math.abs(legendPx - reasonPx) < 0.1 };
  });
  expect(fit).toEqual({ textInside: true, panelInside: true, sameSize: true });
  await page.locator("#instances tbody tr").first().hover();
  await expect(page.locator("#image-highlight rect.instance-box")).toHaveAttribute("x", "10");
  await page.locator(".topbar").hover();
  await expect(page.locator("#image-highlight rect.instance-box")).toHaveCount(0);
});
