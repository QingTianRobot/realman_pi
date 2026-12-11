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
    which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, draft_version: "v1", grasps: tableRows() } }));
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
  await expect.poll(() => excludeBody).toEqual({ grasp_indices: [0], draft_version: "v1" });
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

test("the width filter asks the server for one width and lists every width with its count", async ({ page }) => {
  const queries: string[] = [];
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route("**/api/pose6d/models/cube/table?**", (route) => {
    const url = new URL(route.request().url());
    queries.push(url.searchParams.get("width_mm") ?? "");
    route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, draft_version: "v1",
      width_counts: { "40": 688, "14": 346 }, grasps: [AUTO_ROW] } });
  });
  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  const select = page.locator("#preview-width");
  await expect(select.locator("option")).toHaveText(["全部（1034）", "14 mm（346）", "40 mm（688）"]);
  await select.selectOption("14");
  await expect(page.locator("#preview-stats")).toContainText("14 mm 宽的抓取");
  expect(queries).toEqual(["", "14"]);
  await expect(page.locator("#preview-top")).toHaveAttribute("max", "2000");
});

// ---- Round-1 review findings -------------------------------------------------------------------

test("a canvas drag sends no pick and no request", async ({ page }) => {
  const requests: string[] = [];
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => {
    // Only track non-GET requests; GET is called by loadEdits() on every preview refresh
    if (route.request().method() !== "GET") requests.push(route.request().method());
    return route.fallback();
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();

  // Drag > 20 px in select mode — no selection change, no POST
  const box = (await page.locator("#preview-canvas").boundingBox())!;
  const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await page.mouse.move(cx + 25, cy);
  await page.mouse.up();
  await expect(page.locator("#selection-info")).toContainText("点击夹爪线框");
  expect(requests).toHaveLength(0);

  // Drag > 20 px in annotate mode — step stays at first point
  await page.locator("#annotate-start").click();
  await expect(page.locator("#annotate-step")).toContainText("第一个");
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await page.mouse.move(cx + 25, cy);
  await page.mouse.up();
  await expect(page.locator("#annotate-step")).toContainText("第一个");
});

test("a single click in annotate mode sets the first point exactly once", async ({ page }) => {
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "人工标注" }).click();
  await expect(page.locator("#annotate-step")).toContainText("第一个");

  // One click sets p; a double-fire would immediately also set q and advance to "调整"
  await clickCanvas(page);
  await expect(page.locator("#annotate-step")).toContainText("第二个");
  await expect(page.locator("#annotate-step")).not.toContainText("调整");
});

// Grasp 1 is shifted +4 cm in world X.  At the default camera (pos ≈ [0.139, 0.111, 0.166],
// vFOV 40°) the wireframe centre projects ≈ +92 px right and +35 px down from the canvas
// centre in BOTH the 1440 px-wide desktop and 412 px-wide mobile viewports.
const T_RIGHT: number[][] = [[1, 0, 0, 0.04], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];
const AUTO_ROW_RIGHT = { index: 1, T_O_G: T_RIGHT, width_m: 0.04, score: 0.8, entry_depth_m: 0, pad_offset_m: 0, stage: "antipodal", excluded: false, source_id: "" };

test("shift multi-select selects two grasps and 删除所选 posts both indices", async ({ page }) => {
  let postBody: any;
  await cubeWithDraft(page, () => [AUTO_ROW, AUTO_ROW_RIGHT], { annotations: () => [], excluded: () => [] });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => {
    if (route.request().method() !== "POST") return route.fallback();
    postBody = route.request().postDataJSON();
    return route.fulfill({ json: { added: ["x-0", "x-1"], excluded: [], counts: {} } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();

  // Click centre to select grasp 0 (at world origin)
  await clickCanvas(page);
  await expect(page.locator("#selection-info")).toContainText("#0");

  // Shift-click at the projected screen position of grasp 1.
  // The +92 px / +35 px offset depends on the viewer's camera framing: 40° vFOV, eye placed at
  // radius × 4 along (1, 0.8, 1.2) (see pose6d_models_viewer.ts), and the 480 px canvas height.
  const box = (await page.locator("#preview-canvas").boundingBox())!;
  const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
  await page.keyboard.down("Shift");
  await page.mouse.click(cx + 92, cy + 35);
  await page.keyboard.up("Shift");
  await expect(page.locator("#selection-info")).toContainText("已选 2");

  await page.locator("#exclude-selected").click();
  await expect.poll(() => postBody).not.toBeUndefined();
  expect(new Set(postBody.grasp_indices)).toEqual(new Set([0, 1]));
});

test("删除整条标注 sends DELETE to /manual/{id} and restore-list sends DELETE to /excluded/{id}", async ({ page }) => {
  const manualDeletes: string[] = [];
  const restoreDeletes: string[] = [];
  // Mutable array: the GET /excluded route (from cubeWithDraft) calls excluded() on each
  // request, so clearing it here makes subsequent loadEdits() calls return an empty list.
  const excludedItems: Array<{ id: string; stage: string; created_at: string }> = [
    { id: "x-prev", stage: "antipodal", created_at: "2026-12-09T00:00:00+00:00" },
  ];
  await cubeWithDraft(
    page,
    () => [MANUAL_ROW],
    { annotations: () => [{ id: "m-0000abcd", created_at: "2026-12-09T00:00:00+00:00", rows: 1 }], excluded: () => excludedItems },
  );
  await page.route("**/api/pose6d/models/cube/manual/m-0000abcd", (route) => {
    manualDeletes.push(route.request().method());
    return route.fulfill({ json: { annotations: [], stale: false, counts: { manual: 0 } } });
  });
  await page.route("**/api/pose6d/models/cube/excluded/x-prev", (route) => {
    restoreDeletes.push(route.request().method());
    excludedItems.length = 0; // next loadEdits() GET returns []
    return route.fulfill({ json: { excluded: [], counts: {} } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();

  // Open the edit lists to see the restore button
  await page.locator("#edit-lists").click();
  await expect(page.locator("#excluded-list button[data-exclusion='x-prev']")).toBeVisible();
  await page.locator("#excluded-list button[data-exclusion='x-prev']").click();
  await expect.poll(() => restoreDeletes).toEqual(["DELETE"]);
  // Wait for afterEdit() → loadEdits() to finish: edit-summary reflects the new zero count.
  // This prevents the click below from landing before showPreview() clears the selection.
  await expect(page.locator("#edit-summary")).toContainText("已删除 0");

  // Click on the canvas to select the manual grasp so #annotation-delete becomes visible
  await clickCanvas(page);
  await expect(page.locator("#annotation-delete")).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator("#annotation-delete").click();
  await expect.poll(() => manualDeletes).toEqual(["DELETE"]);
});

test("the save request body contains p, q and an approach orthogonal to the closing axis", async ({ page }) => {
  let saveBody: any;
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route("**/api/pose6d/models/cube/manual/preview", (route) =>
    route.fulfill({ json: { feasible: true, reason: "", reason_text: "",
      primary: { T_O_G: IDENTITY, width_m: 0.04, pad_offset_m: 0, feasible: true, reason: "", reason_text: "" }, neighbours: [] } }),
  );
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual", (route: any) => {
    if (route.request().method() !== "POST") return route.fallback();
    saveBody = route.request().postDataJSON();
    return route.fulfill({ json: { annotation: { id: "m-new" }, annotations: [{ id: "m-new" }], stale: false, counts: { manual: 1 } } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "人工标注" }).click();
  await expect(page.locator("#annotate-bar")).toBeVisible(); // wait for async showPreview()
  await clickCanvas(page);           // first surface point
  await clickCanvas(page, 20, 12);   // second surface point
  await expect(page.locator("#annotate-result")).toContainText("可行");
  await page.locator("#annotate-save").click();
  await expect.poll(() => saveBody).not.toBeUndefined();

  const { p, q, approach } = saveBody as { p: number[]; q: number[]; approach: number[] };
  expect(p).toHaveLength(3);
  expect(q).toHaveLength(3);
  expect(approach).toHaveLength(3);
  expect(Math.hypot(...(approach as [number, number, number]))).toBeCloseTo(1, 5);
  const axis = p.map((v, i) => v - q[i]);
  const dot = axis.reduce((s, v, i) => s + v * approach[i], 0);
  expect(Math.abs(dot)).toBeLessThan(1e-5);
});

test("a stale preview response for a previous model does not replace the current model", async ({ page }) => {
  // Set up two models: cube and cube2
  let releaseCubeTable: (() => void) | undefined;
  const cubeTableReady = new Promise<void>((resolve) => { releaseCubeTable = resolve; });

  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) =>
    route.fulfill({ json: { root: "/models", pose_server_models: ["cube", "cube2"], models: [
      summary({ object_id: "cube",  label: "方块",   mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false } }),
      summary({ object_id: "cube2", label: "方块2",  mesh_scale_to_m: 1, draft: { passing: 2, rejected: 0, stale: false } }),
    ] } }),
  );
  await page.route("**/api/pose6d/models/cube/mesh.obj",  (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube2/mesh.obj", (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));

  // cube table is delayed until we release it
  await page.route("**/api/pose6d/models/cube/table?**", async (route: any) => {
    await cubeTableReady;
    return route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: [AUTO_ROW] } });
  });
  // cube2's grasp has index 5 (not 0) so the test can tell whose indices were sent in the POST body
  await page.route("**/api/pose6d/models/cube2/table?**", (route: any) =>
    route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: [{ ...AUTO_ROW, index: 5, score: 0.5 }] } }),
  );
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual",  (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { annotations: [], stale: false } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube2/manual", (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { annotations: [], stale: false } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded",  (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { excluded: [] } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube2/excluded", (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { excluded: [] } }) : route.fallback());

  await page.goto("pose6d-models.html");
  const rows = page.locator("#models tbody tr");

  // Start loading cube (table is blocked)
  await rows.first().getByRole("button", { name: "预览草稿" }).click();

  // Before cube resolves, switch to cube2
  await rows.nth(1).getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#preview-title")).toContainText("cube2");

  // Now release the blocked cube table response
  releaseCubeTable!();

  // Give any stale response a chance to land
  await page.waitForTimeout(300);

  // The preview must still show cube2, not be replaced by cube
  await expect(page.locator("#preview-title")).toContainText("cube2");
  await expect(page.locator("#preview-title")).not.toContainText("cube ·");

  // An exclude POST must target cube2 (not cube) and carry cube2's grasp index (5, not 0)
  let postUrl: string | undefined;
  let postBody: any;
  await page.route((url: URL) => url.pathname.startsWith("/api/pose6d/models/cube"), (route: any) => {
    if (route.request().method() === "POST") {
      postUrl = route.request().url();
      postBody = route.request().postDataJSON();
    }
    return route.fallback();
  });
  await clickCanvas(page);
  await expect(page.locator("#exclude-selected")).toBeEnabled({ timeout: 3000 });
  await page.locator("#exclude-selected").click();
  await expect.poll(() => postUrl).toMatch(/\/cube2\/excluded$/);
  expect(postBody?.grasp_indices).toEqual([5]);
});

// ---- Round-2 review findings -------------------------------------------------------------------

test("switching models disables 删除所选 immediately and sends no stale POST to /excluded", async ({ page }) => {
  let releaseCube2Table: (() => void) | undefined;
  const cube2TableReady = new Promise<void>((resolve) => { releaseCube2Table = resolve; });
  const posts: string[] = [];

  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) =>
    route.fulfill({ json: { root: "/models", pose_server_models: ["cube", "cube2"], models: [
      summary({ object_id: "cube",  label: "方块",  mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false } }),
      summary({ object_id: "cube2", label: "方块2", mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false } }),
    ] } }),
  );
  await page.route("**/api/pose6d/models/cube/mesh.obj",  (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube2/mesh.obj", (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**",  (route: any) =>
    route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: [AUTO_ROW] } }));
  // cube2's table is blocked until we release it
  await page.route("**/api/pose6d/models/cube2/table?**", async (route: any) => {
    await cube2TableReady;
    return route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, grasps: [AUTO_ROW] } });
  });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual",  (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { annotations: [], stale: false } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube2/manual", (route: any) =>
    route.request().method() === "GET" ? route.fulfill({ json: { annotations: [], stale: false } }) : route.fallback());
  // Track POST requests to /excluded for both models
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => {
    if (route.request().method() === "POST") posts.push("cube");
    return route.request().method() === "GET" ? route.fulfill({ json: { excluded: [] } }) : route.fallback();
  });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube2/excluded", (route: any) => {
    if (route.request().method() === "POST") posts.push("cube2");
    return route.request().method() === "GET" ? route.fulfill({ json: { excluded: [] } }) : route.fallback();
  });

  await page.goto("pose6d-models.html");
  const rows = page.locator("#models tbody tr");

  // Preview cube and select a grasp
  await rows.first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await clickCanvas(page);
  await expect(page.locator("#exclude-selected")).toBeEnabled();

  // Switch to cube2 — its table is blocked; selection must clear immediately
  await rows.nth(1).getByRole("button", { name: "预览草稿" }).click();

  // 删除所选 must be disabled before cube2's table loads, and no POST must have fired
  await expect(page.locator("#exclude-selected")).toBeDisabled();
  expect(posts).toHaveLength(0);

  // Release cube2's table so the page finishes loading
  releaseCube2Table!();
  await expect(page.locator("#preview-title")).toContainText("cube2");

  // Still no /excluded POST should have been sent for either model
  expect(posts).toHaveLength(0);
});

test("a job finishing while its draft is open reloads the preview and sends the new draft_version", async ({ page }) => {
  let polls = 0;
  let tableLoads = 0;
  let excludeBody: any;
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) => route.fulfill({ json: {
    root: "/models", pose_server_models: ["cube"], models: [summary({ mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false },
      job: ++polls < 3 ? { state: "running", progress: 0.5, message: "生成中" } : { state: "done", progress: 1, message: "ok" } })] } }));
  await page.route("**/api/pose6d/models/cube/table?**", (route: any) => {
    tableLoads += 1;
    return route.fulfill({ json: { which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {},
      draft_version: polls < 3 ? "before" : "after", grasps: [AUTO_ROW] } });
  });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => {
    if (route.request().method() !== "POST") return route.fallback();
    excludeBody = route.request().postDataJSON();
    return route.fulfill({ json: { added: ["x-0000abcd"], excluded: [], counts: {} } });
  });

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  await expect(page.locator("#models tbody tr").first()).toContainText("完成", { timeout: 5000 });
  await expect.poll(() => tableLoads).toBeGreaterThanOrEqual(2);
  await clickCanvas(page);
  await expect(page.locator("#selection-info")).toContainText("#0");
  await page.locator("#exclude-selected").click();
  await expect.poll(() => excludeBody).toEqual({ grasp_indices: [0], draft_version: "after" });
});

test("save button is disabled when manual list reports stale:true", async ({ page }) => {
  let previewBody: any;
  await page.route((url: URL) => url.pathname === "/api/pose6d/models", (route: any) => route.fulfill({ json: {
    root: "/models", pose_server_models: ["cube"], models: [summary({ mesh_scale_to_m: 1, draft: { passing: 1, rejected: 0, stale: false } })] } }));
  await page.route("**/api/pose6d/models/cube/mesh.obj", (route: any) => route.fulfill({ body: CUBE_OBJ, contentType: "text/plain" }));
  await page.route("**/api/pose6d/models/cube/table?**", (route: any) => route.fulfill({ json: {
    which: "draft", mesh_scale_to_m: 1, rejected_by: {}, meta: {}, draft_version: "v1", grasps: [AUTO_ROW] } }));
  // manual list reports stale — mesh was replaced
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual", (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { annotations: [{ id: "m-old" }], stale: true } }) : route.fallback());
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/manual/preview", (route: any) => {
    previewBody = route.request().postDataJSON();
    return route.fulfill({ json: { feasible: true, reason: "", reason_text: "",
      primary: { T_O_G: IDENTITY, width_m: 0.04, pad_offset_m: 0, feasible: true, reason: "", reason_text: "" }, neighbours: [] } });
  });
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => route.fulfill({ json: { excluded: [], stale: false } }));

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "人工标注" }).click();
  await expect(page.locator("#annotate-bar")).toBeVisible();
  // Click two surface points so the preview fires and the feasible result arrives
  await clickCanvas(page);
  await clickCanvas(page, 20, 12);
  // Wait for the preview server call to arrive (feasible=true), but save must still be disabled
  await expect.poll(() => previewBody).not.toBeNull();
  await expect(page.locator("#annotate-save")).toBeDisabled();
  // The stale hint should be visible in the edit summary
  await expect(page.locator("#edit-summary")).toContainText("网格已变更");
});

test("删除所选 is disabled when excluded list reports stale:true", async ({ page }) => {
  await cubeWithDraft(page, () => [AUTO_ROW], { annotations: () => [], excluded: () => [] });
  // Override the excluded route to report stale
  await page.route((url: URL) => url.pathname === "/api/pose6d/models/cube/excluded", (route: any) => route.request().method() === "GET"
    ? route.fulfill({ json: { excluded: [{ id: "x-old" }], stale: true } }) : route.fallback());

  await page.goto("pose6d-models.html");
  await page.locator("#models tbody tr").first().getByRole("button", { name: "预览草稿" }).click();
  await expect(page.locator("#model-preview")).toBeVisible();
  // Select a grasp
  await clickCanvas(page);
  await expect(page.locator("#selection-info")).not.toContainText("选择");
  // 删除所选 must be disabled despite a grasp being selected
  await expect(page.locator("#exclude-selected")).toBeDisabled();
  // The stale hint should be visible
  await expect(page.locator("#edit-summary")).toContainText("网格已变更");
});
