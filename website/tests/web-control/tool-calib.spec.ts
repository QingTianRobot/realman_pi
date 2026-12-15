import { expect, test } from "@playwright/test";

function check(ok: boolean, value: number, limit: number) { return { ok, value, limit }; }

function state(applicable: boolean, samples = 6) {
  return {
    arm: "r", tools: ["tcpgrip"], default_tool: "tcpgrip", tool: "tcpgrip",
    current: { xyz_m: [0, 0, 0.25], quaternion_wxyz: [1, 0, 0, 0] }, sha: "sha-1",
    samples: Array.from({ length: samples }, (_, index) => ({
      index, time: `2026-12-15T09:00:0${index}`, joints_deg: [0, 10, 20, 30, 40, 50],
      position_m: [0.4, 0.1, 0.4], quaternion_wxyz: [1, 0, 0, 0], active_tool: "tcpgrip",
      excluded: false, residual_mm: index === 2 ? 3.2 : 0.2,
    })),
    solution: {
      solved: true, applicable,
      checks: { min_samples: check(true, samples, 4), rms_mm: check(applicable, applicable ? 0.3 : 1.4, 1),
        condition: check(true, 7.1, 20), delta_m: check(true, 0.019, 0.05) },
      xyz_m: [0.002, -0.001, 0.231], tip_base_m: [0.4, 0.1, 0.2], delta_m: [0.002, -0.001, -0.019],
      residuals_mm: [], rms_mm: applicable ? 0.3 : 1.4, max_mm: 3.2, condition: 7.1, max_rotation_spread_deg: 48,
    },
    thresholds: { min_samples: 4, max_rms_mm: 1, max_condition: 20, max_delta_m: 0.05 },
    restart_needed: ["pose6d_perception"],
  };
}

test("blocks apply until the gates pass, then writes and reloads", async ({ page }) => {
  let current = state(false);
  const posts: Array<{ url: string; body: any }> = [];
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: current }));
  await page.route("**/api/tool-calib/exclude", async (route: any) => {
    const reqBody = route.request().postDataJSON();
    posts.push({ url: "exclude", body: reqBody });
    current = state(true, 6);
    // Reflect the exclusion in the returned state so the checkbox stays checked.
    current.samples[reqBody.index].excluded = reqBody.excluded;
    await route.fulfill({ json: current });
  });
  await page.route("**/api/tool-calib/apply", async (route: any) => {
    posts.push({ url: "apply", body: route.request().postDataJSON() });
    await route.fulfill({ json: { state: current, write: { before: [0, 0, 0.25], after: [0.002, -0.001, 0.231],
      backup: "/x/.backups/realman_coordinates.yaml.20261215_090010", sha: "sha-2" },
      reload: { success: true, api2_status: 0, active_name: "tcpgrip", applied_xyz_m: [0.002, -0.001, 0.231], message: "ok" },
      restart_needed: ["pose6d_perception"] } });
  });

  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#solution-xyz")).toContainText("231.0");
  await expect(page.locator("#apply")).toBeDisabled();
  await expect(page.locator("[data-check='rms_mm']")).toHaveClass(/fail/);

  await page.locator("[data-exclude='2']").check();
  await expect(page.locator("#apply")).toBeEnabled();
  expect(posts[0]).toEqual({ url: "exclude", body: { arm: "r", index: 2, excluded: true } });

  await page.locator("#apply").click();
  await expect(page.locator("#confirm-dialog")).toBeVisible();
  await expect(page.locator("#confirm-dialog")).toContainText("250.0");
  await page.locator("#confirm-apply").click();
  await expect(page.locator("#message")).toContainText("已写入");
  await expect(page.locator("#message")).toContainText("控制器已生效");
  await expect(page.locator("#message")).toContainText("pose6d_perception");
  expect(posts[1]).toEqual({ url: "apply", body: { arm: "r", tool: "tcpgrip", expected_sha: "sha-1" } });
});

test("tool name with HTML characters renders as literal text, not as markup", async ({ page }) => {
  const s = { ...state(false), tools: ["<b>x</b>", "tcpgrip"], default_tool: "tcpgrip", tool: "tcpgrip" };
  await page.route("**/api/tool-calib/state**", (route: any) => route.fulfill({ json: s }));
  await page.goto("/tool-calib.html?arm=r");
  await expect(page.locator("#tool option").first()).toHaveText("<b>x</b>");
  await expect(page.locator("#tool b")).toHaveCount(0);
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
