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

const MANUAL_ROW = { index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 1, entry_depth_m: 0, pad_offset_m: 0, stage: "manual", excluded: false, source_id: "m-0000abcd" };
const AUTO_ROW = { index: 0, T_O_G: IDENTITY, width_m: 0.04, score: 0.9, entry_depth_m: 0, pad_offset_m: 0, stage: "antipodal", excluded: false, source_id: "" };

async function cubeWithDraft(page: any, tableRows: () => any[], edits: { annotations: () => any[]; excluded: () => any[] }) {
  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) => route.fulfill({ json: {
    root: "/models", pose_server_models: ["cube"], models: [summary({ mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false }, manual: edits.annotations().length, excluded: edits.excluded().length })] } }));
  await page.route("**/api/pose6d/models/cube/mesh.obj", (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**", (route: any) => route.fulfill({ json: {
    which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: tableRows() } }));
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual" , async (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { annotations: edits.annotations(), stale: false } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", async (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { excluded: edits.excluded() } }) : route.fallback());
}

async function clickCanvas(page: any, dx = 0, dy = 0) {
  const box = (await page.locator("#preview-canvas").boundingBox())!;
  await page.mouse.click(box.x + box.width / 2 + dx, box.y + box.height / 2 + dy);
}

test("clicking two surface points previews a manual grasp and saves it", async ({ page }) => {
  const annotations: any[] = [];
  let previewBody: any;
  let saved = false;
  await cubeWithDraft(page, () => saved ? [MANUAL_ROW, { ...AUTO_ROW, index: 1 }] : [AUTO_ROW], { annotations: () => annotations, excluded: () => [] });
  await page.route("**/api/pose6d/models/cube/manual/preview", (route) => {
    previewBody = route.request().postDataJSON();
    return route.fulfill({ json: { feasible: true, reason: "", reason_text: "",
      primary: { T_O_G: IDENTITY, width_m: 0.04, pad_offset_m: 0, feasible: true, reason: "", reason_text: "" }, neighbours: [] } });
  });
  await page.route((url) => url.pathname === "/api/pose6d/models/cube/manual", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    saved = true;
    annotations.push({ id: "m-0000abcd", created_at: "2026-12-09T00:00:00+00:00", rows: 2 });
    return route.fulfill({ json: { annotation: annotations[0], annotations, stale: false, counts: { manual: 2 } } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "人工标注" }).click();
  await expect(page.locator("#annotate-bar")).toBeVisible();
  await expect(page.locator("#annotate-step")).toContainText("第一个");
  await clickCanvas(page);
  await expect(page.locator("#annotate-step")).toContainText("第二个");
  await clickCanvas(page, 20, 12);
  await expect(page.locator("#annotate-result")).toContainText("可行");
  const { p, q, approach } = previewBody;
  const axis = p.map((v: number, i: number) => v - q[i]);
  const dot = axis.reduce((sum: number, v: number, i: number) => sum + v * approach[i], 0);
  expect(Math.abs(dot)).toBeLessThan(1e-6);
  expect(Math.hypot(...approach)).toBeCloseTo(1, 6);

  await page.locator("#annotate-angle").fill("30");
  await expect.poll(() => previewBody.approach).not.toEqual(approach);

  await page.locator("#annotate-save").click();
  await expect.poll(() => saved).toBe(true);
  await expect(page.locator("#edit-summary")).toContainText("人工标注 1");
  await expect(page.locator("#annotate-step")).toContainText("第一个");
});

test("selecting a grasp deletes it, undo restores it, and a manual row offers deleting its annotation", async ({ page }) => {
  const excluded: any[] = [];
  const deletes: string[] = [];
  let excludeBody: any;
  await cubeWithDraft(page, () => excluded.length ? [{ ...MANUAL_ROW, excluded: true }] : [MANUAL_ROW], { annotations: () => [{ id: "m-0000abcd" }], excluded: () => excluded });
  await page.route((url) => url.pathname === "/api/pose6d/models/cube/excluded", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    excludeBody = route.request().postDataJSON();
    excluded.push({ id: "x-0000abcd", stage: "manual" });
    return route.fulfill({ json: { added: ["x-0000abcd"], excluded, counts: {} } });
  });
  await page.route("**/api/pose6d/models/cube/excluded/x-0000abcd", (route) => {
    deletes.push(route.request().method());
    excluded.length = 0;
    return route.fulfill({ json: { excluded: [], counts: {} } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await clickCanvas(page);
  await expect(page.locator("#selection-info")).toContainText("#0");
  await expect(page.locator("#selection-info")).toContainText("人工");
  await expect(page.locator("#annotation-delete")).toBeVisible();
  await page.locator("#exclude-selected").click();
  await expect.poll(() => excludeBody).toEqual({ grasp_indices: [0] });
  await expect(page.locator("#edit-summary")).toContainText("已删除 1");
  await page.locator("#exclude-undo").click();
  await expect.poll(() => deletes).toEqual(["DELETE"]);
  await expect(page.locator("#edit-summary")).toContainText("已删除 0");
});

test("the enabled table preview has no editing controls", async ({ page }) => {
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route((url) => url.pathname === "/api/pose6d/models", (route) => route.fulfill({ json: {
    root: "/models", pose_server_models: null, models: [summary({ mesh_scale_to_m: 1, enabled: { passing: 1, rejected: 0, stale: false } })] } }));
  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览启用" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await expect(page.locator("#edit-bar")).toBeHidden();
  await expect(page.locator("#edit-lists")).toBeHidden();
});
