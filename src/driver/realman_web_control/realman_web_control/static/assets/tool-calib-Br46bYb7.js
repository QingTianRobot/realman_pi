import{t as e}from"./arm_icon-D080nVGN.js";var t={min_samples:`有效样本数`,rms_mm:`残差 RMS (mm)`,condition:`姿态条件数`,delta_m:`与现值差 (m)`},n=[`l`,`m`,`r`],r=document.querySelector(`#app`);r.innerHTML=`
  <header class="topbar">
    <div class="brand"><span class="brand-mark">${e}</span><div><span class="eyebrow">REALMAN / TOOL TCP</span><h1>工具坐标系标定</h1><p>多点碰尖 · 最小二乘 · 写入配置并立即生效</p></div></div>
    <div class="top-actions"><a href="/" class="button ghost">运动控制</a><a href="/calibration.html" class="button ghost">相机标定</a><a href="/params.html" class="button ghost">参数调试</a></div>
  </header>
  <main class="tc-main">
    <section class="panel">
      <div class="panel-title"><div><span class="eyebrow">TARGET</span><h2>选择臂与工具</h2></div><span id="sha" class="muted mono"></span></div>
      <div class="tc-row">
        <label>臂<select id="arm">${n.map(e=>`<option value="${e}">${e}</option>`).join(``)}</select></label>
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
  </form></dialog>`;var i=e=>document.querySelector(e),a=new URLSearchParams(location.search),o=n.includes(a.get(`arm`)||``)?a.get(`arm`):`l`,s=null,c=!1,l=e=>e?e.map(e=>(e*1e3).toFixed(1)).join(`, `):`—`,u=(e,t=2)=>e==null?`—`:e.toFixed(t);function d(e){return String(e).replace(/&/g,`&amp;`).replace(/</g,`&lt;`).replace(/>/g,`&gt;`).replace(/"/g,`&quot;`).replace(/'/g,`&#39;`)}function f(e,t){let n=i(`#message`);n.className=e===`ok`?`message`:e===`warn`?`notice`:`error`,n.textContent=t.join(`
`)}async function p(e,t){let n=await fetch(e,t===void 0?{cache:`no-store`}:{method:`POST`,headers:{"Content-Type":`application/json`},body:JSON.stringify(t)}),r=await n.json().catch(()=>({error:`HTTP ${n.status}`}));if(!n.ok)throw Error(r.error||`HTTP ${n.status}`);return r}async function m(e){if(!c){c=!0,h();try{await e()}catch(e){f(`error`,[String(e.message||e)])}c=!1,h()}}function h(){let e=s;i(`#arm`).value=o;let n=i(`#tool`);e&&(n.innerHTML=e.tools.map(t=>`<option value="${d(t)}">${d(t)}${t===e.default_tool?`（默认）`:``}</option>`).join(``),n.value=e.tool),i(`#current-xyz`).textContent=e?l(e.current.xyz_m):`—`,i(`#sha`).textContent=e?`yaml ${e.sha.slice(0,8)}`:``,i(`#samples`).innerHTML=(e?.samples||[]).map(t=>`
    <tr class="${t.excluded?`excluded`:``}">
      <td>${t.index+1}</td><td class="mono">${d(t.time.slice(11))}</td>
      <td class="mono">${t.joints_deg.map(e=>e.toFixed(1)).join(`, `)}</td>
      <td class="mono">${l(t.position_m)}</td>
      <td class="mono ${t.residual_mm!==null&&e&&t.residual_mm>e.thresholds.max_rms_mm?`bad`:``}">${u(t.residual_mm)}</td>
      <td><input type="checkbox" data-exclude="${t.index}" ${t.excluded?`checked`:``} ${c?`disabled`:``} /></td>
      <td><button class="button ghost small" type="button" data-delete="${t.index}" ${c?`disabled`:``}>删除</button></td>
    </tr>`).join(``)||`<tr><td colspan="7" class="muted">还没有样本</td></tr>`;let r=e?.solution;i(`#solution-xyz`).textContent=r?.solved?l(r.xyz_m):`—`,i(`#solution-delta`).textContent=r?.solved?l(r.delta_m):`—`,i(`#solution-tip`).textContent=r?.solved?l(r.tip_base_m):`—`,i(`#solution-spread`).textContent=r?.solved?`${u(r.max_mm)} mm / ${u(r.max_rotation_spread_deg,0)}°`:`—`,i(`#checks`).innerHTML=Object.entries(r?.checks||{}).map(([e,n])=>`
    <li data-check="${d(e)}" class="${n.ok?`pass`:`fail`}">${n.ok?`✓`:`✗`} ${d(t[e]||e)}：
      <span class="mono">${typeof n.value==`number`?Number.isInteger(n.value)?n.value:n.value.toFixed(3):`∞`}</span>
      <span class="muted">（${e===`min_samples`?`≥`:`≤`} ${n.limit}）</span></li>`).join(``),i(`#apply`).disabled=c||!r?.applicable,i(`#sample`).disabled=c||!e,i(`#clear`).disabled=c||!e?.samples.length}async function g(){s=await p(`/api/tool-calib/state?arm=${o}`)}function _(){let e=s,t=e.solution;i(`#confirm-body`).innerHTML=`<ul class="confirm-summary">
    <li>${d(e.arm)} / ${d(e.tool)}：<span class="mono">${l(e.current.xyz_m)}</span> → <strong class="mono">${l(t.xyz_m)}</strong> mm</li>
    <li>RMS <span class="mono">${u(t.rms_mm)}</span> mm，样本 ${t.checks.min_samples.value} 个，条件数 <span class="mono">${u(t.condition,1)}</span></li>
    <li>写入前自动备份；写入后驱动立即重载该工具并回读校验。</li></ul>`,i(`#confirm-dialog`).showModal()}function v(e){s=e.state;let t=[`已写入 realman_coordinates.yaml：${l(e.write.before)} → ${l(e.write.after)} mm（备份 ${e.write.backup}）`],n=e.restart_needed.length?[`需要重启后才使用新值：${e.restart_needed.join(`、`)}`]:[];e.reload.success?(i(`#reload`).hidden=!0,f(`ok`,[...t,`控制器已生效：${e.reload.active_name||`（该工具未被选中）`}`,...n])):(i(`#reload`).hidden=!1,f(`warn`,[...t,`文件已保存，控制器未生效：${e.reload.message}（API2 ${e.reload.api2_status}）`,`停止运动后点“重试生效”，或重启驱动按文件恢复。`,...n]))}i(`#arm`).addEventListener(`change`,e=>m(async()=>{o=e.target.value,history.replaceState(null,``,`?arm=${o}`),i(`#reload`).hidden=!0,i(`#message`).textContent=``,await g()})),i(`#tool`).addEventListener(`change`,e=>m(async()=>{let t=e.target.value;s?.samples.length&&!confirm(`切换工具会清空本臂已有样本，继续？`)?h():s=await p(`/api/tool-calib/select`,{arm:o,tool:t})})),i(`#sample`).addEventListener(`click`,()=>m(async()=>{s=await p(`/api/tool-calib/sample`,{arm:o,tool:s.tool}),f(`ok`,[`已采样第 ${s.samples.length} 个点`])})),i(`#clear`).addEventListener(`click`,()=>m(async()=>{confirm(`清空本臂全部样本？`)&&(s=await p(`/api/tool-calib/delete`,{arm:o}))})),i(`#samples`).addEventListener(`change`,e=>{let t=e.target;t.dataset.exclude&&m(async()=>{s=await p(`/api/tool-calib/exclude`,{arm:o,index:Number(t.dataset.exclude),excluded:t.checked})})}),i(`#samples`).addEventListener(`click`,e=>{let t=e.target.closest(`[data-delete]`);t&&m(async()=>{s=await p(`/api/tool-calib/delete`,{arm:o,index:Number(t.dataset.delete)})})}),i(`#apply`).addEventListener(`click`,_),i(`#confirm-dialog`).addEventListener(`close`,()=>{i(`#confirm-dialog`).returnValue===`apply`&&m(async()=>v(await p(`/api/tool-calib/apply`,{arm:o,tool:s.tool,expected_sha:s.sha})))}),i(`#reload`).addEventListener(`click`,()=>m(async()=>{let e=await p(`/api/tool-calib/reload`,{arm:o,tool:s.tool});s=e.state,e.reload.success?(i(`#reload`).hidden=!0,f(`ok`,[`控制器已生效：${e.reload.active_name}`])):f(`warn`,[`控制器仍未生效：${e.reload.message}`])})),m(g);