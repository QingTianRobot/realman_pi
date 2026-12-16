// /pose6d-models.html: object meshes and their grasp tables (upload, generate, preview, annotate, delete, enable).
import "./theme.css";
import "./calibration.css";
import "./pose6d_models.css";
import { ARM_ICON_SVG } from "./arm_icon";
import { MODELS_PANEL_HTML, mountModelsPanel } from "./pose6d_models";

const app = document.querySelector<HTMLDivElement>("#app")!;
app.innerHTML = `
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${ARM_ICON_SVG}</span><div><span class="eyebrow">REALMAN / POSE6D</span><h1>物体模型与抓取表</h1><p>上传网格 · 生成抓取表 · 人工标注与删除 · 启用</p></div></div>
    <div class="top-actions"><a href="/pose6d.html" class="button ghost">返回 6DoF 识别</a><a href="/" class="button ghost">返回控制界面</a></div>
  </header>
  <main class="models-page">
    ${MODELS_PANEL_HTML}
    <section class="panel log-panel"><div class="panel-title"><div><span class="eyebrow">EVENTS</span><h2>操作记录</h2></div></div><pre id="log"></pre></section>
  </main>
`;

const logElement = document.querySelector<HTMLPreElement>("#log")!;

function writeLog(message: string) {
  const line = `${new Date().toLocaleTimeString()}  ${message}\n`;
  logElement.textContent = (line + (logElement.textContent ?? "")).slice(0, 20000);
}

mountModelsPanel(writeLog);
