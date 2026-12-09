import { expect, test } from "@playwright/test";

const CUBE_OBJ = [
  "v -0.02 -0.02 -0.02", "v -0.02 -0.02 0.02", "v -0.02 0.02 -0.02", "v -0.02 0.02 0.02",
  "v 0.02 -0.02 -0.02", "v 0.02 -0.02 0.02", "v 0.02 0.02 -0.02", "v 0.02 0.02 0.02",
  "f 1 2 4 3", "f 5 7 8 6", "f 1 5 6 2", "f 3 4 8 7", "f 1 3 7 5", "f 2 6 8 4",
].join("\n");
const IDENTITY = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    class QuietSocket { readyState = 0; addEventListener() {} send() {} close() {} }
    (window as any).WebSocket = QuietSocket;
  });
  await page.route("**/api/pose6d/config", (route) => route.fulfill({ json: {
    default_arm: "r", arms: ["r"], default_object_id: "eu_plug_1124", object_ids: ["eu_plug_1124"], tool_name: "tcpgrip", debug_enabled: true, keep_runs: 50,
  } }));
  await page.route("**/api/pose6d/runs?**", (route) => route.fulfill({ json: { runs: [] } }));
});

function summary(overrides: Record<string, any> = {}) {
  return { object_id: "cube", label: "方块", mesh_file: "mesh.obj", mesh_scale_to_m: 0.001, configured: false, registered: true,
    mesh_present: true, job: null, draft: null, enabled: null, ...overrides };
}

test("models panel uploads, generates with progress, previews and enables", async ({ page }) => {
  let state = summary();
  let polls = 0;
  const posts: string[] = [];
  await page.route((url) => url.pathname === "/api/pose6d/models", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().url());
      return route.fulfill({ json: state });
    }
    if (state.job?.state === "running" && ++polls >= 2) {
      state = summary({ job: { state: "done", progress: 1, message: "12 个抓取通过" }, draft: { passing: 12, rejected: 30, stale: false } });
    }
    return route.fulfill({ json: { root: "/models", pose_server_models: ["eu_plug_1124"], models: [
      summary({ object_id: "eu_plug_1124", label: "欧规插头", configured: true, mesh_scale_to_m: 1, enabled: { passing: 40, rejected: 0, stale: false } }),
      state] } });
  });
  await page.route("**/api/pose6d/models/cube/generate", (route) => {
    posts.push(route.request().url());
    state = summary({ job: { state: "running", progress: 0.4, message: "寻找对侧接触点" } });
    return route.fulfill({ json: state });
  });
  await page.route("**/api/pose6d/models/cube/enable", (route) => {
    posts.push(route.request().url());
    state = { ...state, enabled: { passing: 12, rejected: 30, stale: false } };
    return route.fulfill({ json: state });
  });
  await page.route("**/api/pose6d/models/cube/mesh.obj", (route) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**", (route) => route.fulfill({ json: {
    which: "draft", mesh_scale_to_m: 1, rejected_by: { finger_overlaps_object_when_open: 30 }, meta: {},
    grasps: [{ index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 0.9, entry_depth_m: 0.01 }] } }));

  await page.goto("pose6d-models.html");
  const rows = page.locator("#models tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("欧规插头");
  await expect(rows.nth(0)).toContainText("已注册");
  await expect(rows.nth(1)).toContainText("未注册");

  await page.locator("#model-file").setInputFiles({ name: "cube.obj", mimeType: "text/plain", buffer: Buffer.from(CUBE_OBJ) });
  await page.locator("#model-id").fill("cube");
  await page.locator("#model-label").fill("方块");
  await page.locator("#model-upload button[type=submit]").click();
  await expect.poll(() => posts.some((url) => url.includes("object_id=cube") && url.includes("unit=mm"))).toBe(true);

  await rows.nth(1).getByRole("button", { name: "生成抓取表" }).click();
  await expect(rows.nth(1)).toContainText("40%");
  await expect(rows.nth(1)).toContainText("12 通过", { timeout: 5000 });

  await rows.nth(1).getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await expect(page.locator("#preview-stats")).toContainText("1 个抓取");
  await expect(page.locator("#preview-stats")).toContainText("张开的手指与物体重叠 30");

  page.once("dialog", (dialog) => dialog.accept());
  await rows.nth(1).getByRole("button", { name: "启用" }).click();
  await expect.poll(() => posts.some((url) => url.endsWith("/cube/enable"))).toBe(true);
  await expect(rows.nth(1)).toContainText("启用中 12");
});

test("models panel shows upload errors from the server", async ({ page }) => {
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) => route.request().method() === "POST"
    ? route.fulfill({ status: 400, json: { error: "OBJ 解析失败：bad" } })
    : route.fulfill({ json: { root: "/models", pose_server_models: null, models: [] } }));
  await page.goto("pose6d-models.html");
  await page.locator("#model-file").setInputFiles({ name: "x.obj", mimeType: "text/plain", buffer: Buffer.from("junk") });
  await page.locator("#model-id").fill("x");
  await page.locator("#model-upload button[type=submit]").click();
  await expect(page.locator("#model-message")).toContainText("OBJ 解析失败");
});

test("XSS in label and job state renders as escaped text, not HTML", async ({ page }) => {
  const xss = '<img src=x onerror="window.__xss=1">';
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) =>
    route.fulfill({ json: { root: "/models", pose_server_models: null, models: [
      summary({ label: xss, job: { state: xss, message: "ok" } }),
    ] } }));
  await page.goto("pose6d-models.html");
  const rows = page.locator("#models tbody tr");
  await expect(rows).toHaveCount(1);
  // The raw XSS string must appear as text content in the row
  await expect(rows.first()).toContainText(xss);
  // No img element should have been injected by the XSS payload
  await expect(page.locator("img[src=x]")).toHaveCount(0);
  // The onerror handler must never have executed
  expect(await page.evaluate(() => (window as any).__xss)).toBeUndefined();
});

test("pose6d.html links to the object models page instead of embedding it", async ({ page }) => {
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) =>
    route.fulfill({ json: { root: "/models", pose_server_models: null, models: [] } }));
  await page.goto("pose6d.html");
  await expect(page.locator("#models-panel")).toHaveCount(0);
  const link = page.locator('.topbar a[href="/pose6d-models.html"]');
  await expect(link).toHaveText("物体模型与抓取表");
  await link.click();
  await expect(page).toHaveURL(/pose6d-models\.html$/);
  await expect(page.locator("#models-panel")).toBeVisible();
  await expect(page.locator('.topbar a[href="/pose6d.html"]')).toBeVisible();
});
