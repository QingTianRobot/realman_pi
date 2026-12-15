import{A as $}from"./arm_icon-DOBN1WBZ.js";const f={min_samples:"有效样本数",rms_mm:"残差 RMS (mm)",condition:"姿态条件数",delta_m:"与现值差 (m)"},y=["l","m","r"],x=document.querySelector("#app");x.innerHTML=`
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${$}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${y.map(t=>`<option value="${t}">${t}</option>`).join("")}</select></label>
        <label>工具<select id="tool"></select></label>
        <div class="tc-current">当前 xyz (mm)：<strong id="current-xyz" class="mono">—</strong></div>
      </div>
      <p class="hint">尖点固定不动；每个姿态只靠关节运动改变、尖端始终贴住尖点；姿态间转角尽量 ≥ 30°，至少 4 个点，建议 6 个以上。样本只保存在 web_control 进程内，重启即丢失。</p>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SAMPLES</span><h2>采样</h2></div>
        <div class="tc-row"><button id="sample" class="button primary" type="button">采样当前位姿</button><button id="clear" class="button ghost" type="button">清空</button></div></div>
      <div class="tc-table-wrap"><table class="tc-table"><thead><tr><th>#</th><th>时间</th><th>关节角 (deg)</th><th>法兰位置 (mm)</th><th>残差 (mm)</th><th>排除</th><th></th></tr></thead><tbody id="samples"></tbody></table></div>
    </section>
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">SOLUTION</span><h2>求解结果</h2></div>
        <div class="tc-row"><button id="apply" class="button primary" type="button" disabled>应用</button><button id="reload" class="button ghost" type="button" hidden>重试生效</button></div></div>
      <dl class="tc-solution">
        <div><dt>新 xyz (mm)</dt><dd id="solution-xyz" class="mono">—</dd></div>
        <div><dt>与现值差 (mm)</dt><dd id="solution-delta" class="mono">—</dd></div>
        <div><dt>尖点 BASE (mm)</dt><dd id="solution-tip" class="mono">—</dd></div>
        <div><dt>最大残差 / 最大转角</dt><dd id="solution-spread" class="mono">—</dd></div>
      </dl>
      <ul id="checks" class="tc-checks"></ul>
      <div id="message" role="status" aria-live="polite"></div>
    </section>
  </main>
  <dialog id="confirm-dialog" class="confirm-dialog"><form method="dialog" class="tc-dialog">
    <h2>写入并生效？</h2><div id="confirm-body"></div>
    <div class="dialog-actions"><button class="button ghost" value="cancel">取消</button><button id="confirm-apply" class="button primary" value="apply">写入并生效</button></div>
  </form></dialog>`;const s=t=>document.querySelector(t),v=new URLSearchParams(location.search);let l=y.includes(v.get("arm")||"")?v.get("arm"):"l",n=null,r=!1;const d=t=>t?t.map(a=>(a*1e3).toFixed(1)).join(", "):"—",b=(t,a=2)=>t==null?"—":t.toFixed(a);function p(t){return String(t).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;")}function u(t,a){const e=s("#message");e.className=t==="ok"?"message":t==="warn"?"notice":"error",e.textContent=a.join(`
`)}async function m(t,a){const e=await fetch(t,a===void 0?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(a)}),o=await e.json().catch(()=>({error:`HTTP ${e.status}`}));if(!e.ok)throw new Error(o.error||`HTTP ${e.status}`);return o}async function c(t){if(!r){r=!0,h();try{await t()}catch(a){u("error",[String(a.message||a)])}r=!1,h()}}function h(){const t=n;s("#arm").value=l;const a=s("#tool");t&&(a.innerHTML=t.tools.map(o=>`<option value="${p(o)}">${p(o)}${o===t.default_tool?"（默认）":""}</option>`).join(""),a.value=t.tool),s("#current-xyz").textContent=t?d(t.current.xyz_m):"—",s("#sha").textContent=t?`yaml ${t.sha.slice(0,8)}`:"",s("#samples").innerHTML=((t==null?void 0:t.samples)||[]).map(o=>`
    <tr class="${o.excluded?"excluded":""}">
      <td>${o.index+1}</td><td class="mono">${p(o.time.slice(11))}</td>
      <td class="mono">${o.joints_deg.map(i=>i.toFixed(1)).join(", ")}</td>
      <td class="mono">${d(o.position_m)}</td>
      <td class="mono ${o.residual_mm!==null&&t&&o.residual_mm>t.thresholds.max_rms_mm?"bad":""}">${b(o.residual_mm)}</td>
      <td><input type="checkbox" data-exclude="${o.index}" ${o.excluded?"checked":""} ${r?"disabled":""} /></td>
      <td><button class="button ghost small" type="button" data-delete="${o.index}" ${r?"disabled":""}>删除</button></td>
    </tr>`).join("")||'<tr><td colspan="7" class="muted">还没有样本</td></tr>';const e=t==null?void 0:t.solution;s("#solution-xyz").textContent=e!=null&&e.solved?d(e.xyz_m):"—",s("#solution-delta").textContent=e!=null&&e.solved?d(e.delta_m):"—",s("#solution-tip").textContent=e!=null&&e.solved?d(e.tip_base_m):"—",s("#solution-spread").textContent=e!=null&&e.solved?`${b(e.max_mm)} mm / ${b(e.max_rotation_spread_deg,0)}°`:"—",s("#checks").innerHTML=Object.entries((e==null?void 0:e.checks)||{}).map(([o,i])=>`
    <li data-check="${p(o)}" class="${i.ok?"pass":"fail"}">${i.ok?"✓":"✗"} ${p(f[o]||o)}：
      <span class="mono">${typeof i.value=="number"?Number.isInteger(i.value)?i.value:i.value.toFixed(3):"∞"}</span>
      <span class="muted">（${o==="min_samples"?"≥":"≤"} ${i.limit}）</span></li>`).join(""),s("#apply").disabled=r||!(e!=null&&e.applicable),s("#sample").disabled=r||!t,s("#clear").disabled=r||!(t!=null&&t.samples.length)}async function g(){n=await m(`/api/tool-calib/state?arm=${l}`)}function _(){const t=n,a=t.solution;s("#confirm-body").innerHTML=`<ul class="confirm-summary">
    <li>${p(t.arm)} / ${p(t.tool)}：<span class="mono">${d(t.current.xyz_m)}</span> → <strong class="mono">${d(a.xyz_m)}</strong> mm</li>
    <li>RMS <span class="mono">${b(a.rms_mm)}</span> mm，样本 ${a.checks.min_samples.value} 个，条件数 <span class="mono">${b(a.condition,1)}</span></li>
    <li>写入前自动备份；写入后驱动立即重载该工具并回读校验。</li></ul>`,s("#confirm-dialog").showModal()}function w(t){n=t.state;const a=[`已写入 realman_coordinates.yaml：${d(t.write.before)} → ${d(t.write.after)} mm（备份 ${t.write.backup}）`],e=t.restart_needed.length?[`需要重启后才使用新值：${t.restart_needed.join("、")}`]:[];t.reload.success?(s("#reload").hidden=!0,u("ok",[...a,`控制器已生效：${t.reload.active_name||"（该工具未被选中）"}`,...e])):(s("#reload").hidden=!1,u("warn",[...a,`文件已保存，控制器未生效：${t.reload.message}（API2 ${t.reload.api2_status}）`,"停止运动后点“重试生效”，或重启驱动按文件恢复。",...e]))}s("#arm").addEventListener("change",t=>c(async()=>{l=t.target.value,history.replaceState(null,"",`?arm=${l}`),s("#reload").hidden=!0,s("#message").textContent="",await g()}));s("#tool").addEventListener("change",t=>c(async()=>{const a=t.target.value;if(n!=null&&n.samples.length&&!confirm("切换工具会清空本臂已有样本，继续？")){h();return}n=await m("/api/tool-calib/select",{arm:l,tool:a})}));s("#sample").addEventListener("click",()=>c(async()=>{n=await m("/api/tool-calib/sample",{arm:l,tool:n.tool}),u("ok",[`已采样第 ${n.samples.length} 个点`])}));s("#clear").addEventListener("click",()=>c(async()=>{confirm("清空本臂全部样本？")&&(n=await m("/api/tool-calib/delete",{arm:l}))}));s("#samples").addEventListener("change",t=>{const a=t.target;a.dataset.exclude&&c(async()=>{n=await m("/api/tool-calib/exclude",{arm:l,index:Number(a.dataset.exclude),excluded:a.checked})})});s("#samples").addEventListener("click",t=>{const a=t.target.closest("[data-delete]");a&&c(async()=>{n=await m("/api/tool-calib/delete",{arm:l,index:Number(a.dataset.delete)})})});s("#apply").addEventListener("click",_);s("#confirm-dialog").addEventListener("close",()=>{s("#confirm-dialog").returnValue==="apply"&&c(async()=>w(await m("/api/tool-calib/apply",{arm:l,tool:n.tool,expected_sha:n.sha})))});s("#reload").addEventListener("click",()=>c(async()=>{const t=await m("/api/tool-calib/reload",{arm:l,tool:n.tool});n=t.state,t.reload.success?(s("#reload").hidden=!0,u("ok",[`控制器已生效：${t.reload.active_name}`])):u("warn",[`控制器仍未生效：${t.reload.message}`])}));c(g);
