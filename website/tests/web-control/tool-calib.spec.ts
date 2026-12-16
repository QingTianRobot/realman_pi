import { expect, test } from "@playwright/test";

function check(ok: boolean, value: number, limit: number) { return { ok, value, limit }; }

const TCPGRIP = { name: "tcpgrip", controller_name: "tcpgrip", xyz_m: [0, 0, 0.25], is_default: true, is_active: true, calibration: { time: "2026-12-15 14:30", rms_mm: 0.42, samples: 6, source: null } };
const PEN = { name: "pen", controller_name: "pen", xyz_m: [0.002, -0.001, 0.231], is_default: false, is_active: false, calibration: { time: "2026-12-15 15:00", rms_mm: 0.55, samples: 5, source: "tcpgrip" } };

function state(applicable: boolean, samples = 6, extra: Record<string, unknown> = {}): any {
  const solved = samples >= 3;
  return {
    arm: "r", tools: ["tcpgrip"], default_tool: "tcpgrip", tool: "tcpgrip", active_tool: "tcpgrip",
    tool_entries: [TCPGRIP],
    current: { xyz_m: [0, 0, 0.25], quaternion_wxyz: [1, 0, 0, 0] }, sha: "sha-1",
    samples: Array.from({ length: samples }, (_, index) => ({
      index, time: `2026-12-15T09:00:0${index}`, joints_deg: [0, 10, 20, 30, 40, 50],
      position_m: [0.4, 0.1, 0.4], quaternion_wxyz: [1, 0, 0, 0], active_tool: "tcpgrip",
      excluded: false, residual_mm: solved ? (index === 2 ? 3.2 : 0.2) : null,
      min_angle_deg: samples > 1 ? 40 : null, closest_index: samples > 1 ? (index === 0 ? 1 : 0) : null,
    })),
    solution: solved ? {
      solved: true, applicable, applicable_new: applicable,
      checks: { min_samples: check(samples >= 4, samples, 4), rms_mm: check(false, 1.4, 1),
        condition: check(applicable, applicable ? 7.1 : 25, 20), delta_m: check(true, 0.019, 0.05), offset_m: check(true, 0.231, 0.5) },
      xyz_m: [0.002, -0.001, 0.231], tip_base_m: [0.4, 0.1, 0.2], delta_m: [0.002, -0.001, -0.019],
      residuals_mm: [], rms_mm: applicable ? 0.3 : 1.4, max_mm: 3.2, condition: 7.1, max_rotation_spread_deg: 48,
    } : { solved: false, applicable: false, applicable_new: false, checks: { min_samples: check(false, samples, 4) }, residuals_mm: [] },
    thresholds: { min_samples: 4, max_rms_mm: 1, max_condition: 20, max_delta_m: 0.05, max_new_tool_offset_m: 0.5 },
    guidance: { min_pose_angle_deg: 20, verify_max_spread_mm: 0.5 },
    verify: null, restart_needed: ["pose6d_perception"], ...extra,
  };
}

function verify(count: number, passed: boolean | null, spread: number | null) {
  return { tool: "tcpgrip", xyz_m: [0.002, -0.001, 0.231], count, min_samples: 4,
    samples: Array.from({ length: count }, (_, index) => ({ index, time: `2026-12-15T09:10:0${index}`, tip_m: [0.4, 0.1, 0.2] })),
    spread_max_mm: spread, spread_rms_mm: spread, passed };
}

const OK_RELOAD = { success: true, api2_status: 0, active_name: "tcpgrip", applied_xyz_m: [0.002, -0.001, 0.231], message: "ok" };

test("blocks apply until the gates pass, then writes and reloads", async ({ page }) => {
  let current = state(false);
  const posts: Array<{ url: string; body: any }> = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/exclude", async (route: any) => {
    const reqBody = route.request().postDataJSON();
    posts.push({ url: "exclude", body: reqBody });
    current = state(true, 6);
    current.samples[reqBody.index].excluded = reqBody.excluded;
    await route.fulfill({ json: current });
  });
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    posts.push({ url: "apply", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: { ...current, verify: verify(0, null, null) },
      write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "/x/.backups/realman_coordinates.yaml.20261215_090010", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });

  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#solution-xyz")).toContainText("231.0");
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='condition']")).toHaveClass(/fail/);
  await expect(page.locator("[data-check='rms_mm']")).toHaveClass(/info/);
  await expect(page.locator("[data-check='offset_m']")).toHaveCount(0);

  await page.locator("[data-exclude='2']").check();
  await expect(page.locator("#apply")).toBeEnabled();
  expect(posts[0]).toEqual({ url: "exclude", body: { arm: "r", index: 2, excluded: true } });

  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toContainText("250.0");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已写入");
  await expect(page.locator("#message")).toContainText("控制器已生效");
  await expect(page.locator("#message")).toContainText("pose6d_perception");
  expect(posts[1]).toEqual({ url: "apply", body: { arm: "r", tool: "tcpgrip", expected_sha: "sha-1" } });
});

test("tool name with HTML characters renders as literal text, not as markup", async ({ page }) => {
  const evil = { ...TCPGRIP, name: "<b>x</b>", controller_name: "<b>x</b>", is_default: false, is_active: false };
  const s = { ...state(false), tools: ["<b>x</b>", "tcpgrip"], tool_entries: [evil, TCPGRIP] };
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: s }));
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#tool option").first()).toHaveText("<b>x</b>");
  await expect(page.locator("#tool b")).toHaveCount(0);
  await expect(page.locator("#tool-list b")).toHaveCount(0);
});

test("shows a retry button when the controller did not take the new value", async ({ page }) => {
  const current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", (route: any) => route.fulfill({ json: { state: current,
    write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
    reload: { success: false, api2_status: -1, active_name: "", applied_xyz_m: [], message: "arm r is busy; tool reload refused" },
    restart_needed: [] } }));
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("控制器未生效");
  await expect(page.locator("#reload")).toBeVisible();
});

test("saves the result as a new named tool", async ({ page }) => {
  const current = state(true);
  const posts: any[] = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/save-as", async (route: any) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({ json: {
      state: { ...current, tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP], verify: { ...verify(0, null, null), tool: "pen" } },
      write: { name: "pen", source: "tcpgrip", after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#mode-new").check();
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='offset_m']")).toBeVisible();
  await expect(page.locator("[data-check='delta_m']")).toHaveCount(0);
  await page.locator("#new-name").fill("1pen");
  await expect(page.locator("#name-error")).toContainText("字母开头");
  await page.locator("#new-name").fill("tcpgrip");
  await expect(page.locator("#name-error")).toContainText("已有");
  await page.locator("#new-name").fill("on");
  await expect(page.locator("#name-error")).toContainText("YAML");
  await page.locator("#new-name").fill("pen");
  await expect(page.locator("#name-error")).toHaveText("");
  await expect(page.locator("#apply")).toBeEnabled();
  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toContainText("pen");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已另存为新工具 pen");
  expect(posts[0]).toEqual({ arm: "r", name: "pen", expected_sha: "sha-1" });
  await expect(page.locator("#tool-list")).toContainText("pen");
  await expect(page.locator("#guide-title")).toContainText("复测");
});

test("switches and sets the default tool from the tool list", async ({ page }) => {
  const current = state(false, 0, { tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] });
  const posts: any[] = [];
  page.on("dialog", (dialog) => dialog.accept());
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/activate", async (route: any) => {
    posts.push({ url: "activate", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, select: { success: true, api2_status: 0, active_name: "pen", message: "matched" } } });
  });
  await page.route("**/api/tool-calib/set-default", async (route: any) => {
    posts.push({ url: "set-default", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, write: { before: "tcpgrip", after: "pen", backup: "b", sha: "sha-2" },
      select: { success: false, api2_status: -1, active_name: "", message: "arm r is busy" }, restart_needed: ["pose6d_perception"] } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#tool-list [data-activate='tcpgrip']")).toBeDisabled();
  await expect(page.locator("#tool-list [data-default='tcpgrip']")).toBeDisabled();
  await page.locator("#tool-list [data-activate='pen']").click();
  await expect(page.locator("#message")).toContainText("已切换为当前工具：pen");
  expect(posts[0]).toEqual({ url: "activate", body: { arm: "r", tool: "pen" } });
  await page.locator("#tool-list [data-default='pen']").click();
  await expect(page.locator("#message")).toContainText("已设为默认");
  await expect(page.locator("#message")).toContainText("切换失败");
  expect(posts[1]).toEqual({ url: "set-default", body: { arm: "r", tool: "pen", expected_sha: "sha-1" } });
});

test("guides the operator step by step", async ({ page }) => {
  let current = state(false, 0);
  let next = state(false, 1);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/sample", async (route: any) => { current = next; await route.fulfill({ json: current }); });
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#guide-title")).toContainText("第 1 步");
  await page.locator("#guide-next").click();
  await expect(page.locator("#guide-title")).toContainText("准备参考尖点");
  await page.locator("#guide-next").click();
  await expect(page.locator("#guide-title")).toContainText("第一个样本");
  await expect(page.locator("#stepper [data-step='3']")).toHaveClass(/current/);

  await page.locator("#sample").click();
  await expect(page.locator("#guide-title")).toContainText("换姿态继续采样");
  await expect(page.locator("#guide-lines")).toContainText("还差 3 个样本");

  next = state(false, 2);
  next.samples[1].min_angle_deg = 5;
  next.samples[1].closest_index = 0;
  await page.locator("#sample").click();
  await expect(page.locator("#guide-lines")).toContainText("和第 1 个太像");
  await expect(page.locator("#message")).toContainText("太像");

  next = state(false, 6);
  await page.locator("#sample").click();
  await expect(page.locator("#guide-title")).toContainText("检查结果");
  await expect(page.locator("#guide-lines")).toContainText("姿态变化不够");

  await page.locator("#stepper [data-step='2']").click();
  await expect(page.locator("#guide-title")).toContainText("准备参考尖点");
  await page.locator("#guide-back").click();
  await expect(page.locator("#guide-title")).toContainText("检查结果");
});

test("arm change with a failing state request leaves apply disabled and shows the error", async ({ page }) => {
  let callCount = 0;
  await page.route("**/api/tool-calib/state**", async (route: any) => {
    callCount++;
    if (callCount === 1) {
      await route.fulfill({ json: state(true) });
    } else {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: "x" }) });
    }
  });
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#apply")).toBeEnabled();
  await page.locator("#arm").selectOption("l");
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("#message")).toContainText("x");
});

test("new sample after a save resets the guide out of 复测", async ({ page }) => {
  let current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    current = { ...current, verify: verify(0, null, null) };
    await route.fulfill({ json: { state: current,
      write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: [] } });
  });
  await page.route("**/api/tool-calib/sample", async (route: any) => {
    current = state(false, 6);
    await route.fulfill({ json: current });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#guide-title")).toContainText("复测");
  await page.locator("#sample").click();
  await expect(page.locator("#guide-title")).not.toContainText("复测");
  await expect(page.locator("#guide-title")).toContainText("检查结果");
});

test("reload row button posts to /api/tool-calib/reload with arm and tool", async ({ page }) => {
  const current = state(false, 0, { tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] });
  const posts: any[] = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/reload", async (route: any) => {
    posts.push(route.request().postDataJSON());
    await route.fulfill({ json: { state: current, reload: { success: true, api2_status: 0, active_name: "pen", applied_xyz_m: [0.002, -0.001, 0.231], message: "ok" } } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#tool-list [data-reload='pen']").click();
  expect(posts[0]).toEqual({ arm: "r", tool: "pen" });
  await expect(page.locator("#message")).toContainText("pen");
});

test("activate failure shows reload hint", async ({ page }) => {
  const current = state(false, 0, { tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] });
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/activate", async (route: any) => {
    await route.fulfill({ json: { state: current, select: { success: false, api2_status: -1, active_name: "", message: "unknown tool name: pen" } } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#tool-list [data-activate='pen']").click();
  await expect(page.locator("#message")).toContainText("重载");
});

test("step 7 guide text indicates controller has not taken value when reload failed", async ({ page }) => {
  let current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    current = { ...current, verify: verify(0, null, null) };
    await route.fulfill({ json: { state: current,
      write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: { success: false, api2_status: -1, active_name: "", applied_xyz_m: [], message: "arm r is busy; tool reload refused" },
      restart_needed: [] } });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#guide-title")).toContainText("复测");
  // Now navigate to step 7 (wrap-up) via the stepper by going to step 7 in the guide
  // After apply the guide is at step 7 (verify/retest), not step 7 of the main flow.
  // Actually after apply we're in verify mode (step 7), so check for the reload-failed text
  await expect(page.locator("#guide-lines")).toContainText("控制器尚未取到新值");
});

test("re-test after saving reaches the wrap-up step when the tips agree", async ({ page }) => {
  let current = state(true);
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    current = { ...current, verify: verify(0, null, null) };
    await route.fulfill({ json: { state: current, write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231], backup: "b", sha: "sha-2" },
      reload: OK_RELOAD, restart_needed: ["pose6d_perception"] } });
  });
  await page.route("**/api/tool-calib/verify-sample", async (route: any) => {
    current = { ...current, verify: verify(4, true, 0.21) };
    await route.fulfill({ json: current });
  });
  await page.goto("/tool-calib.html?arm=r");
  await page.locator("#apply").click();
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#guide-title")).toContainText("复测");
  await expect(page.locator("#verify-panel")).toBeVisible();
  await page.locator("#verify-sample").click();
  await expect(page.locator("#guide-title")).toContainText("收尾");
  await expect(page.locator("#guide-lines")).toContainText("0.21");
  await expect(page.locator("#guide-lines")).toContainText("pose6d_perception");
});

test("switching the arm and tool selects really changes them", async ({ page }) => {
  const arms: string[] = [];
  const selects: any[] = [];
  await page.route("**/api/tool-calib/state**", (route: any) => {
    const requested = new URL(route.request().url()).searchParams.get("arm") || "";
    arms.push(requested);
    route.fulfill({ json: { ...state(false, 0), arm: requested, tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] } });
  });
  await page.route("**/api/tool-calib/select", async (route: any) => {
    const reqBody = route.request().postDataJSON();
    selects.push(reqBody);
    await route.fulfill({ json: { ...state(false, 0), arm: reqBody.arm, tool: reqBody.tool, tools: ["pen", "tcpgrip"], tool_entries: [PEN, TCPGRIP] } });
  });
  await page.goto("/tool-calib.html?arm=l");
  await expect(page.locator("#arm")).toHaveValue("l");
  await page.locator("#arm").selectOption("r");
  await expect(page.locator("#arm")).toHaveValue("r");
  await expect.poll(() => arms).toEqual(["l", "r"]);
  expect(page.url()).toContain("arm=r");
  await page.locator("#tool").selectOption("pen");
  await expect.poll(() => selects).toEqual([{ arm: "r", tool: "pen" }]);
  await expect(page.locator("#tool")).toHaveValue("pen");
});

test("tool list shows calibration from fixture and rms_mm check is info", async ({ page }) => {
  const tcpWithCalib = { ...TCPGRIP, calibration: { time: "2026-12-15 14:30", rms_mm: 0.42, samples: 6, source: null } };
  const penWithCalib = { ...PEN, calibration: { time: "2026-12-15 15:00", rms_mm: 0.55, samples: 5, source: "tcpgrip" } };
  const current = { ...state(true, 6), tools: ["pen", "tcpgrip"], tool_entries: [penWithCalib, tcpWithCalib] };
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.goto("/tool-calib.html?arm=r");
  // calibration column shows RMS
  await expect(page.locator("#tool-list")).toContainText("RMS 0.42 mm");
  await expect(page.locator("#tool-list")).toContainText("RMS 0.55 mm");
  // pen has source annotation
  await expect(page.locator("#tool-list")).toContainText("tcpgrip");
  // rms_mm check is shown as info (not fail)
  await expect(page.locator("[data-check='rms_mm']")).toHaveClass(/info/);
  await expect(page.locator("[data-check='rms_mm']")).not.toHaveClass(/fail/);
  // apply is enabled because condition and other gates pass
  await expect(page.locator("#apply")).toBeEnabled();
});
