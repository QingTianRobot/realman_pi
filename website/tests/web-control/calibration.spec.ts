import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    class FakeWebSocket {
      static OPEN = 1;
      readyState = 0;
      listeners: Record<string, ((event: any) => void)[]> = {};
      sent: string[] = [];

      constructor() {
        (window as any).__calibrationMessages = this.sent;
        (window as any).__calibrationSocket = this;
        setTimeout(() => {
          this.readyState = 1;
          this.emit("open", {});
          this.emit("message", { data: JSON.stringify({ type: "hello", read_only: false }) });
        }, 10);
      }

      addEventListener(type: string, callback: (event: any) => void) {
        (this.listeners[type] ||= []).push(callback);
      }

      emit(type: string, event: any) {
        for (const callback of this.listeners[type] || []) callback(event);
      }

      send(value: string) {
        this.sent.push(value);
      }

      close() {
        this.readyState = 3;
      }
    }
    (window as any).WebSocket = FakeWebSocket;
  });
});

test("calibration page loads config and sends atomic capture/solve requests", async ({ page }) => {
  await page.goto("calibration.html");
  await expect(page.getByRole("heading", { level: 1, name: "ChArUco 手眼标定" })).toBeVisible();
  const topActionHeights = await page.evaluate(() => {
    const back = document.querySelector<HTMLElement>(".top-actions .button");
    const connection = document.querySelector<HTMLElement>(".top-actions .status");
    return [back?.getBoundingClientRect().height, connection?.getBoundingClientRect().height];
  });
  expect(topActionHeights[0]).toBe(topActionHeights[1]);
  await expect(page.locator("#config-state")).toHaveText("CONFIG LOADED");
  await expect(page.locator("#config")).toContainText("DICT_5X5_100");
  await expect(page.locator("#config")).toContainText("每臂最少样本：30");
  await expect(page.locator("#config")).toContainText("参与机械臂：l / r");
  await expect(page.locator("#config")).toContainText("固定相机 global：至少 5 次检测");
  await expect(page.locator("#arm-list")).toContainText("LEFT / l / left");
  await expect(page.locator("#arm-list")).toContainText("RIGHT / r / right");
  await expect(page.locator("#arm-list")).toContainText("FIXED / global");
  await expect(page.locator("#arm-list")).not.toContainText("MIDDLE");
  await expect(page.locator("#capture")).toBeEnabled();
  await page.evaluate(() => {
    (window as any).__calibrationSocket.emit("message", {
      data: JSON.stringify({
        type: "camera_health",
        inputs: [{
          camera_id: "left", arm_id: "l", status: "healthy", message: "Image and CameraInfo are current",
          image_received: true, camera_info_received: true, image_age_sec: 0.02,
          camera_info_age_sec: 0.03, image_timestamp_delay_sec: 0.04,
          camera_info_timestamp_delay_sec: 0.04, image_camera_info_skew_sec: 0.01,
          image_width: 640, image_height: 480, fixed: false, required: true,
        }, {
          camera_id: "middle", arm_id: "m", status: "missing", message: "not installed",
          fixed: false, required: false,
        }, {
          camera_id: "global", arm_id: "", status: "healthy", message: "Image and CameraInfo are current",
          image_received: true, camera_info_received: true, image_width: 640, image_height: 480,
          fixed: true, required: true, expected_image_size: "1920x1080",
        }],
      }),
    });
  });
  await expect(page.locator("#health-state")).toHaveText("HEALTHY");
  await expect(page.locator("#camera-health")).toContainText("640 × 480");
  await expect(page.locator("#camera-health")).toContainText("1920 × 1080 · 当前不符");
  await expect(page.locator("#camera-health")).not.toContainText("MIDDLE");

  await page.locator("#capture").click();
  const capture = await page.evaluate(() => {
    const messages = (window as any).__calibrationMessages as string[];
    return JSON.parse(messages.find((value) => JSON.parse(value).type === "capture_calibration_sample")!);
  });
  expect(capture.arm_ids).toEqual(["l", "r"]);
  expect(capture.start_new_session).toBe(true);

  // A rejected batch still shows every camera's latest frame.
  await page.evaluate((requestId) => {
    (window as any).__calibrationSocket.emit("message", {
      data: JSON.stringify({
        type: "calibration_capture_result",
        request_id: requestId,
        success: false,
        session_id: "session-test",
        camera_ids: ["left", "right", "global"],
        latest_image_paths: ["/api/calibration/preview/x.png", "/api/calibration/preview/y.png", "/api/calibration/preview/z.png"],
        detection_statuses: ["detected", "not_detected", "not_detected"],
        detection_messages: ["l: detected 40", "r: ChArUco board not visible", "global: ChArUco board not visible"],
        fixed_camera_ids: ["global"],
        fixed_sample_counts: [0],
        message: "capture rejected atomically: r: ChArUco board not visible",
      }),
    });
  }, capture.request_id);
  await expect(page.locator("#previews img")).toHaveCount(3);
  await expect(page.locator("#preview-state")).toHaveText("1/3 DETECTED");
  await expect(page.locator("#log")).toContainText("采样拒绝");
  await page.locator("#capture").click();

  await page.evaluate((requestId) => {
    (window as any).__calibrationSocket.emit("message", {
      data: JSON.stringify({
        type: "calibration_capture_result",
        request_id: requestId,
        success: true,
        session_id: "session-test",
        batch_id: "batch-1",
        captured_arm_ids: ["l", "r"],
        sample_counts: [1, 1],
        fixed_camera_ids: ["global"],
        fixed_sample_counts: [0],
        camera_ids: ["left", "right", "global"],
        latest_image_paths: ["/api/calibration/preview/a.png", "/api/calibration/preview/b.png", "/api/calibration/preview/c.png"],
        detection_statuses: ["detected", "detected", "not_detected"],
        detection_messages: ["l: detected 40", "r: detected 38", "global: ChArUco board not visible"],
        message: "captured",
      }),
    });
  }, capture.request_id);
  await expect(page.locator("#session-state")).toHaveText("SAMPLES L 1/30 · R 1/30 · GLOBAL 0/5");
  await expect(page.locator("#preview-state")).toHaveText("2/3 DETECTED");
  await expect(page.locator("#previews")).toContainText("FIXED / global · 未检测到 ChArUco");
  await expect(page.locator("#solve")).toBeEnabled();

  await page.locator("#solve").click();
  const solve = await page.evaluate(() => {
    const messages = (window as any).__calibrationMessages as string[];
    return JSON.parse(messages.find((value) => JSON.parse(value).type === "solve_calibration")!);
  });
  expect(solve.session_id).toBe("session-test");
  await page.evaluate((requestId) => {
    (window as any).__calibrationSocket.emit("message", {
      data: JSON.stringify({
        type: "calibration_solve_result",
        request_id: requestId,
        success: true,
        layout_updated: true,
        layout_backup_file: "/opt/rm65_ws/config/ros/three_robots.yaml.bak",
        camera_tf_updated: true,
        camera_tf_files: ["/opt/rm65_ws/config/ros/cameras_ros2.local.yaml"],
        result_json: JSON.stringify({ hand_eye: { l: {} }, relative_base_poses: {} }),
        message: "solved",
      }),
    });
  }, solve.request_id);
  await expect(page.locator("#solve-state")).toHaveText("SOLVED");
  await expect(page.locator("#result")).toContainText("relative_base_poses");
  await expect(page.locator("#log")).toContainText("相对位置已写回配置");
  await expect(page.locator("#log")).toContainText("固定相机外参已写入 /opt/rm65_ws/config/ros/cameras_ros2.local.yaml");
});

test("calibration page loads a historical session and solves that exact session", async ({ page }) => {
  await page.route("**/api/calibration/sessions", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        sessions: [{
          session_id: "session-20260821T102303.053863Z",
          created_at: "2026-08-21T10:23:03+00:00",
          sample_counts: { l: 30, m: 30, r: 30 },
          solved: false,
        }],
      }),
    });
  });
  await page.goto("calibration.html");
  await expect(page.locator("#session-history")).toHaveValue("");
  await page.locator("#session-history").selectOption("session-20260821T102303.053863Z");
  await page.locator("#load-session").click();
  await expect(page.locator("#session")).toHaveValue("session-20260821T102303.053863Z");
  await expect(page.locator("#new-session")).not.toBeChecked();
  await expect(page.locator("#session-state")).toContainText("LOADED L 30/30 · R 30/30 · GLOBAL 0/5");
  await expect(page.locator("#solve")).toBeEnabled();

  await page.locator("#solve").click();
  const solve = await page.evaluate(() => {
    const messages = (window as any).__calibrationMessages as string[];
    return JSON.parse(messages.find((value) => JSON.parse(value).type === "solve_calibration")!);
  });
  expect(solve.session_id).toBe("session-20260821T102303.053863Z");
});

test("calibration page prunes empty sessions on refresh and deletes a selected session", async ({ page }) => {
  const requests: { method: string; url: string }[] = [];
  await page.route("**/api/calibration/sessions**", async (route) => {
    const request = route.request();
    requests.push({ method: request.method(), url: request.url() });
    if (request.method() === "DELETE") {
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ deleted_session_id: "session-delete" }) });
      return;
    }
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        sessions: [{
          session_id: "session-delete",
          created_at: "2026-08-21T10:23:03+00:00",
          sample_counts: { l: 1, m: 1, r: 1 },
          solved: false,
        }],
        deleted_session_ids: request.url().includes("delete_empty=true") ? ["session-empty"] : [],
      }),
    });
  });
  await page.goto("calibration.html");
  await page.locator("#refresh-sessions").click();
  await expect(page.locator("#log")).toContainText("已清理 1 个 0/30 空会话");
  expect(requests.some((request) => request.method === "GET" && request.url.includes("delete_empty=true"))).toBe(true);

  await page.locator("#session-history").selectOption("session-delete");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#delete-session").click();
  await expect(page.locator("#log")).toContainText("已删除历史会话 session-delete");
  expect(requests.some((request) => request.method === "DELETE" && request.url.endsWith("/session-delete"))).toBe(true);
});
