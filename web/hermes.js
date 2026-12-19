/* Presentation only: local GET requests, no agent execution and no model SDK. */
(() => {
  'use strict';
  const initialHash = location.hash;
  const $ = id => document.getElementById(id);
  const roles = ['semantic_perception','ontology_evolution','decision_planning','action_execution','ontology_evolution_feedback_round'];
  const names = ['语义感知','本体演化','决策规划','行动执行','演化反馈轮次'];
  const roleName = role => names[roles.indexOf(role)] || role || '未标注角色';
  const pretty = value => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  const arr = value => Array.isArray(value) ? value : [];
    const checks = {allRolesUseRealModel:'模型角色均为真实调用',checksUseHermit:'HermiT 已参与一致性检查',proposalConsistent:'本轮本体提案通过校验',planValidated:'候选版本更新计划通过校验',published:'本轮本体已发布'};
  let caseData = null, step = 0, after = true, currentRun = null, generation = 0, loaded = false;
  function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; }
  function details(title, content) { const n = el('details'); n.append(el('summary','',title)); n.addEventListener('toggle', () => { if (n.open && n.children.length === 1) n.append(el('pre','',pretty(content) ?? '暂无产物')); }); return n; }
  function fact(label, value, unit) { const n=el('div'); const strong=el('strong','',value); strong.append(el('em','',` ${unit || ''}`)); n.append(el('small','',label),strong); return n; }
  async function get(url) { const response=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(12000)}); const result=await response.json(); if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`); return result; }
  function notice(message, error=false) { $('hx-status').textContent=message; $('hx-status').dataset.tone=error?'error':'normal'; }

  // Keep the existing two-tab controller and polling logic intact. Clicking the
  // playback tab first stops stream observation before activating this third tab.
  function openHermes(anchor) {
    $('playback-tab').click();
    ['playback','stream','hermes'].forEach(key => {
      const on=key==='hermes'; $(key+'-tab').setAttribute('aria-selected',String(on)); $(key+'-tab').tabIndex=on?0:-1; $(key+'-view').hidden=!on;
    });
    if ($('auto-button').textContent.includes('暂停')) $('auto-button').click();
    $('view-context').textContent='研究内容四 · 叙事案例 · V-017';
    $('view-footer').textContent='本体演化运行观察台 · 同一次真跑，两种看法 · 审核来源和耗时以产物为准';
    history.replaceState(null,'',anchor || '#hermes');
    if (!loaded) { loaded=true; loadRuns(); }
  }
  $('hermes-tab').addEventListener('click',()=>openHermes());
  ['playback','stream'].forEach(key=>$(key+'-tab').addEventListener('click',()=>{ $('hermes-view').hidden=true; $('hermes-tab').setAttribute('aria-selected','false'); $('hermes-tab').tabIndex=-1; }));
  document.querySelector('.view-switch').addEventListener('keydown',event=>{
    if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
    const tabs=['playback-tab','stream-tab','hermes-tab'].map($); const index=tabs.indexOf(event.target); if (index<0) return;
    event.preventDefault(); event.stopImmediatePropagation();
    const next=event.key==='Home'?0:event.key==='End'?2:(index+(event.key==='ArrowRight'?1:2))%3;
    tabs[next].click(); tabs[next].focus();
  },true);
  document.querySelectorAll('.hx-sections a').forEach(a=>a.addEventListener('click',event=>{ event.preventDefault(); const hash=a.getAttribute('href'); history.replaceState(null,'',hash); $(hash.slice(1)).scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'}); }));
  window.addEventListener('hashchange',()=>{ if (location.hash==='#hermes' || location.hash.startsWith('#hx-')) openHermes(location.hash); else if (location.hash==='#stream') $('stream-tab').click(); else if (location.hash==='#playback') $('playback-tab').click(); });
  window.addEventListener('DOMContentLoaded',()=>{ if (initialHash==='#hermes' || initialHash.startsWith('#hx-')) openHermes(initialHash); });

  async function loadRuns() {
    const token=++generation; $('hx-run-content').hidden=true; currentRun=null;notice('正在读取本地历史运行目录…');
    try { const result=await get('/api/hermes/runs');if(token!==generation)return;const runs=arr(result.runs);$('hx-run').replaceChildren(...runs.map(r=>{const o=el('option','',r.id+(r.caseSample?' · 案例/HermiT样本（无模型调用）':Object.values(r.files||{}).every(Boolean)?'':' · 产物不完整'));o.value=r.id;return o;}));
      if(!runs.length){notice('暂无产物：reports/hermes-stage3/ 下没有可回放的运行。叙事案例仍可独立查看。');return;}
        const placeholder=el('option','','请选择历史运行（默认不加载）');placeholder.value='';$('hx-run').prepend(placeholder);
        const preferred=window.sharedRunId;
        $('hx-run').value=runs.some(r=>r.id===preferred)?preferred:'';
        if($('hx-run').value)await loadRun();else notice('等待开始本轮运行，或手动选择历史记录查看。');
    }catch(error){if(token===generation)notice(`历史运行加载失败：${error.message}。点击“刷新列表”重试。`,true);}
  }
  async function loadRun() {
      const token=++generation;const id=$('hx-run').value;currentRun=null;$('hx-run-content').hidden=true;
      if(!id){notice('请选择历史运行查看。');return;}
      window.dispatchEvent(new CustomEvent('run-selected',{detail:{runId:id}}));notice(`正在读取 ${id} 的本地证据…`);
    try {const data=await get('/api/hermes/run?id='+encodeURIComponent(id));if(token!==generation)return;currentRun=data;renderRun(data);}
    catch(error){if(token===generation)notice(`无法读取此运行：${error.message}。可切换其他运行或刷新列表。`,true);}
  }
  window.addEventListener('observer-artifacts',()=>loadRuns());
  $('hx-run').addEventListener('change',loadRun);$('hx-reload').addEventListener('click',loadRuns);
  function renderRun(data) {
    const m=data.metadata||{};const trace=arr(data.collaboration?.toolTrace);const calls=trace.filter(t=>t.kind==='tool_call').length;
    const outcome=m.status==='awaiting_review'?'等待人工审核':m.success===true?'运行成功':m.success===false?'运行失败':'运行状态以当前会话为准';
    notice(`${data.runId} · ${outcome} · ${arr(data.roles).length} 个角色记录 · ${trace.length} 条工具交互（${calls} 次调用）${data.warnings?.length?'。'+data.warnings.join('；'):''}`,m.success===false);
    $('hx-run-content').hidden=false;
    $('hx-metrics').replaceChildren(fact('当前状态',m.status||'—'),fact('图谱写入耗时',m.updateLatencyMs??'—','ms'),fact('完整工作流耗时',typeof m.workflowElapsedMs==='number'?(m.workflowElapsedMs/1000).toFixed(2):'—','s'),fact('本体提案',m.proposalId||'—',m.proposalProvider||''));
    $('hx-scope').replaceChildren(...[
      `审核来源 reviewSource: ${m.reviewSource??'未记录'}`,
      `存储后端 graphBackend: ${m.graphBackend??'未记录'}；事务耗时不代表端到端更新或 Jena 持久化耗时。`,
      `latencyScope: ${m.latencyScope??'未记录，不能推断耗时范围'}`,
      `本体版本：${m.ontologyVersionUnchanged===true?'本次运行本体版本未变；不能将上方 O0→O1 叙事扩展视为本次发布结果。':m.ontologyVersionUnchanged===false?'发生变化，具体版本以产物为准。':'未记录。'}`
    ].map(t=>el('p','',t)));
    $('hx-checks').replaceChildren(...Object.entries(checks).map(([key,label])=>{const pass=m[key];const n=el('div','hx-check',`${pass===true?'✓':pass===false?'✕':'?'} ${label}`);n.dataset.pass=pass===undefined?'unknown':String(pass);n.append(el('small','',`${key}: ${pass??'未记录'}`));return n;}));
    $('hx-roles').replaceChildren(...arr(data.roles).filter(r=>r&&typeof r==='object').map((r,i)=>{
      const n=el('article','hx-role'); const sample=arr(data.samples).find(s=>s.role===r.role)||{};
      n.append(el('div','hx-eyebrow',`ROLE / ${String(i+1).padStart(2,'0')}`),el('h3','',roleName(r.role)),el('small','',r.role),el('p','',r.completed===true?'✓ 已完成':r.completed===false?'✕ 未完成':'? 完成状态未记录'),el('small','',`${r.provider??'—'} / ${r.model??'—'}`),el('small','',`sessionId: ${r.sessionId??'—'}`),el('small','',`fallbackUsed: ${pretty(r.fallbackUsed??'未记录')}`));
      n.append(details('Skill / systemPrompt',r.systemPrompt??sample.systemPrompt),details('MCP 工具白名单',sample.toolSchemas??'暂无产物'),details(`消息原文 · ${arr(r.messages).length} 条（from / value）`,r.messages??sample.conversations),details('角色结构化输出',r.output));return n;
    }));
    const old=$('hx-trace-filter').value; $('hx-trace-filter').replaceChildren(el('option','','全部角色'));$('hx-trace-filter').firstChild.value='all';
    [...new Set(trace.map(t=>t.agent).filter(Boolean))].forEach(r=>{const o=el('option','',roleName(r));o.value=r;$('hx-trace-filter').append(o);});
    if([...$('hx-trace-filter').options].some(o=>o.value===old))$('hx-trace-filter').value=old;renderTrace();
    const called=arr(m.calledTools);const required=arr(m.requiredTools);$('hx-tools').replaceChildren(el('p','hx-caption',`${required.filter(t=>called.includes(t)).length} / ${required.length} 个必需工具已调用（metadata）`),...required.map(name=>el('div','hx-tool',`${called.includes(name)?'✓':'✕'} ${name}`)));
    $('hx-raw').replaceChildren(...Object.entries(data.raw||{}).map(([name,item])=>details(`${name}${item.truncated?' · 已截断（48 KiB 原文片段）':''}`,item.text)));
  }
  function renderTrace() {
    const trace=arr(currentRun?.collaboration?.toolTrace); const filter=$('hx-trace-filter').value; const shown=trace.map((t,i)=>({...t,index:i+1})).filter(t=>filter==='all'||t.agent===filter);
    $('hx-trace-count').textContent=`共 ${trace.length} 条交互 · ${trace.filter(t=>t.kind==='tool_call').length} 次调用 · ${trace.filter(t=>t.kind==='tool_result').length} 条返回；当前显示 ${shown.length} 条。`;
    $('hx-trace').replaceChildren(...shown.map(t=>{const n=el('div','hx-trace-item');n.append(el('small','',`${String(t.index).padStart(2,'0')} / ${roleName(t.agent)} · ${t.kind==='tool_call'?'工具调用':t.kind==='tool_result'?'工具返回':t.kind||'未知类型'}`),details(t.name??'未命名工具',t.kind==='tool_call'?t.arguments:t.result??t));return n;}));
    if(!shown.length)$('hx-trace').append(el('p','hx-caption','暂无产物：此角色没有已保存的工具轨迹。'));
  }
  $('hx-trace-filter').addEventListener('change',renderTrace);
  $('hx-export').addEventListener('click',()=>{if(!currentRun)return;const url=URL.createObjectURL(new Blob([JSON.stringify(currentRun,null,2)],{type:'application/json'}));const a=el('a');a.href=url;a.download=`hermes-${currentRun.runId}-display.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
})();
