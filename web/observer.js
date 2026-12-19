/* Shared execution session: polling never starts a model conversation. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const stages = ['semantic_perception','ontology_evolution','decision_planning','action_execution','human_review','ontology_evolution_feedback_round'];
  const labels = ['语义感知','本体演化','决策规划','动作执行','人工审核','演化反馈'];
  const statusNames = {queued:'排队中',running:'运行中',awaiting_review:'等待本体提案人工审核',review_recovery:'管理进程需恢复 · 决定已封存',completed:'已完成',failed:'失败',historical:'历史运行',idle:'暂无运行'};
  let lanes = {enabled:false};
  let session = {}, selected = null, events = [], cursor = 0, follow = true, busy = false, loadedBusiness = null, posting = false, selectionToken = 0;
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  const pretty=v=>typeof v==='string'?v:JSON.stringify(v,null,2);
  async function get(url, body) {
    const response=await fetch(url,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined,cache:'no-store',signal:AbortSignal.timeout(15000)});
    const value=await response.json();if(!response.ok)throw new Error(value.error||`HTTP ${response.status}`);return value;
  }
  function choose(id) { if(!id||id===selected)return;selected=id;window.sharedRunId=id;events=[];cursor=0;lanes={enabled:false};follow=true;loadedBusiness=null;selectionToken++;$('observer-cursor').value=0;window.dispatchEvent(new CustomEvent('playback-events',{detail:{runId:id,events:[]}})); render(); }
  function decode(value) {
    if(value&&typeof value==='object'&&Array.isArray(value.content)){const text=value.content.find(i=>i.type==='text');return decode(text?.text);}
    if(typeof value==='string'){
      const start=value.indexOf('{');const end=value.lastIndexOf('}');try {const parsed=JSON.parse(value.slice(start,end+1));return typeof parsed.result==='string'?decode(parsed.result):parsed;}catch{return {};}
    } return value&&typeof value==='object'?value:{};
  }
  async function refresh() {
    if(busy)return;busy=true;
    try {
      session=await get('/api/runs/current');
      const active=['queued','running','awaiting_review','review_recovery'].includes(session.status);
      const shared=selected||active?`叙事案例 · V-017 · runId ${session.runId||'—'} · ${statusNames[session.status]||session.status}`:'暂无本轮运行 · 点击开始运行，或手动选择历史记录';
      $('shared-run-status').textContent=shared+(session.status==='awaiting_review'?' · 请到本体演化轨迹完成审核':'');
      $('run-button').disabled=['queued','running','awaiting_review','review_recovery'].includes(session.status);
      $('observer-session').textContent=selected?`查看 ${selected} · 共享当前会话 ${session.runId||'—'} · ${statusNames[session.status]||session.status}${session.error?' · '+session.error:''}`:active?`后台任务 ${session.runId} · ${statusNames[session.status]}。请从历史运行列表选择该任务继续查看或审核。`:'等待开始本轮运行；历史记录可手动选择。';
      if(selected){
        const token=selectionToken;
        lanes=await get(`/api/runs/${encodeURIComponent(selected)}/lanes`);
        if(token!==selectionToken)return;
        renderLanes();
        let page=await get(`/api/runs/${encodeURIComponent(selected)}/events?after=${cursor}&limit=200`);
        if(token!==selectionToken)return;
        if(page.events.length){events.push(...page.events);cursor=page.cursor;render();window.dispatchEvent(new CustomEvent('playback-events',{detail:{runId:selected,events}}));}
        if(page.hasMore)return; // next 500 ms poll continues from this cursor
        const done=selected!==session.runId||['completed','failed','historical'].includes(session.status);
        const waiting=lanes.enabled&&lanes.ready&&lanes.status==='WAITING_REVIEW'&&!lanes.decision;
        const recovery=lanes.enabled&&lanes.decision&&!lanes.workflowComplete;
        $('observer-review').hidden=!(waiting||recovery);
        $('observer-confirm').hidden=$('observer-reject').hidden=!waiting;
        $('observer-retry').hidden=!recovery;
        $('observer-reviewer').disabled=$('observer-reason').disabled=!!lanes.decision;
        if(lanes.enabled){$('observer-review-target').textContent=`运行 ${selected} · 本体提案 ${lanes.proposalId}`;if(lanes.decision){$('observer-reviewer').value=lanes.decision.reviewer;$('observer-reason').value=lanes.decision.reason;}}
        const businessKey=`${selected}:${lanes.enabled?lanes.status:waiting?'waiting':'done'}:${lanes.workflowComplete?'complete':'in-progress'}`;
        if((done||waiting||lanes.enabled||events.length>0)&&loadedBusiness!==businessKey){
          try { const business=await get(`/api/runs/${encodeURIComponent(selected)}/business`);if(token!==selectionToken)return;
            business.awaitingReview=lanes.enabled&&lanes.status==='WAITING_REVIEW'&&!lanes.decision;
            window.dispatchEvent(new CustomEvent('business-result',{detail:business}));
            loadedBusiness=businessKey;
            if(done&&selected===session.runId)window.dispatchEvent(new Event('observer-artifacts'));
          }catch(error){if(done)$('observer-diff').textContent=`业务快照暂无产物：${error.message}`;}
        }
      }
    } catch(error) { $('observer-session').textContent=`无法刷新运行状态：${error.message}。保留已读取事件。`; }
    finally{busy=false;}
  }
  function renderLanes() {
    $('observer-review-gate').hidden=!lanes.enabled;
    if(!lanes.enabled)return;
    const published=lanes.publishedVersion===lanes.candidateVersion;
    $('dual-version').textContent=published?`${lanes.baseVersion} → ${lanes.publishedVersion} 已发布`:`${lanes.publishedVersion} → 候选 ${lanes.candidateVersion}`;
    $('observer-staging-status').textContent=`暂存写入计划 ${lanes.itemCount} 条 · 图谱当前 ${lanes.graphNodeCount} 个节点${published?' · 候选版本已发布':''}`;
    $('observer-proposal-status').textContent=`${lanes.proposalId} · ${lanes.proposalStatus}`;
    const names={WAITING_REVIEW:'等待本体审核',RELEASED:'本体已发布，暂存计划复核 / 提交中',COMMITTED:'已写入',DISCARDED:'已丢弃'};
    $('dual-pending').textContent=`${lanes.pendingCount} 条更新等待提交 · ${names[lanes.status]||lanes.status} · 本批 ${lanes.itemCount} 个计划`;
    $('dual-message').textContent=lanes.status==='WAITING_REVIEW'?(lanes.timedOut?'审核已等待较长时间；提案和计划继续保持暂存，必须由人作出决定。':'依赖候选本体的写入计划已暂存，等待人工决定。'):lanes.status==='DISCARDED'?'提案已驳回。暂存计划已丢弃，原始证据和 00 保留。':lanes.status==='COMMITTED'?'01 发布完成；暂存计划已按实际当前版本复核并提交。':'发布后的计划正在复核和提交；失败时保留暂存，等待恢复。';
    const labels={classes:'类',objectProperties:'对象属性',dataProperties:'数据属性',rules:'规则'};
    $('dual-counts').replaceChildren(...Object.entries(lanes.counts).map(([key,value])=>el('span','',`${labels[key]} ${value.base} → ${value.candidate}`)));
    $('dual-proposal').replaceChildren(el('p','',`HermiT 一致性：${lanes.validation.consistent?'通过':'未通过'} · 使用推理器结果：${lanes.validation.hermitResultUsed?'是':'否'}`),el('pre','',pretty({rationale:lanes.rationale,operators:lanes.operators,modelOutput:lanes.modelOutput,impact:lanes.impact,validation:lanes.validation,decision:lanes.decision})));
    $('dual-items').textContent=pretty(lanes.items);
    const ms=v=>`${(v/1000).toFixed(2)} s`;
    $('observer-latency').replaceChildren(...[
      `人工等待 reviewWaitMs: ${ms(lanes.reviewWaitMs)} · 系统处理 activeElapsedMs: ${ms(lanes.activeElapsedMs)} · 总历时 workflowElapsedMs: ${ms(lanes.workflowElapsedMs)}`,
      `当前发布版本 ${lanes.publishedVersion} · graphBackend: in-memory + 运行目录原子快照；不代表 Jena 持久化性能。`,
      '同一模型提案经 MCP / HermiT 校验后进入人工审核；批准后才发布本体并执行候选版本计划。'
    ].map(t=>el('p','',t)));
    if(lanes.decision)$('observer-review-status').textContent=`决定已封存：${lanes.decision.status} · ${lanes.decision.reviewer} · ${lanes.decision.decidedAt}。相同决定可重试，不能改判。`;
  }
  function render() {
    const range=$('observer-cursor');range.max=String(cursor);if(follow)range.value=String(cursor);
    const at=Number(range.value);const visible=events.filter(e=>e.seq<=at);
    const last=visible.at(-1);$('observer-cursor-label').textContent=last?`#${at} · ${last.ts} · ${(last.elapsedMs/1000).toFixed(2)} s`:'此历史运行没有 events.jsonl；下方原始轨迹仍可查看';
    $('observer-stages').replaceChildren(...stages.map((key,i)=>{
      const began=visible.some(e=>e.kind==='stage_start'&&e.stage===key||key==='human_review'&&e.kind==='review_request');
      const ended=[...visible].reverse().find(e=>e.kind==='stage_end'&&e.stage===key||key==='human_review'&&e.kind==='review_decision');
      const failed=visible.some(e=>e.kind==='run_error')&&began&&!ended;
      const n=el('div','observer-stage');n.dataset.state=failed?'failed':ended?'done':began?'active':'pending';n.append(el('small','',String(i+1).padStart(2,'0')),el('strong','',labels[i]),el('span','',failed?'失败':ended?(ended.payload.completed===false?'未完成':'完成'):began?(key==='human_review'?'等待决定':'进行中'):'未开始'));return n;
    }));
    const stream=visible.filter(e=>['tool_call','tool_result','model_message','check_result','change_sensed','semantic_facts_constructed','rule_inference','run_error','review_request','review_decision','ontology_published','writes_staged','writes_released','writes_discarded','graph_updated','evolution_feedback'].includes(e.kind)).slice(-180);
    $('observer-events').replaceChildren(...stream.map(e=>{
      const n=el('details','observer-event');n.append(el('summary','',`#${e.seq} · ${labels[stages.indexOf(e.stage)]||e.stage||'运行'} · ${e.kind} ${e.name||''}${e.truncated?' · 已截断':''}`));
      n.addEventListener('toggle',()=>{if(n.open&&n.children.length===1)n.append(el('pre','',pretty(e.payload)));});return n;
    }));
    if(!stream.length)$('observer-events').append(el('p','hx-caption','暂无事件；新运行通过 Hermes callbacks 实时追加事件，历史轨迹不伪造成实时事件。'));
    const fastExecution=[...visible].reverse().find(e=>e.kind==='fast_committed');
    const execution=[...visible].reverse().find(e=>e.kind==='tool_result'&&e.name?.endsWith('__executePlan'));
    const call=[...visible].reverse().find(e=>e.kind==='tool_call'&&e.name?.endsWith('__executePlan'));
    const result=decode(execution?.payload?.result);const body=fastExecution?.payload?.execution||result.execution;const plan=fastExecution?.payload?.plan||call?.payload?.arguments?.plan;
    $('observer-diff').replaceChildren();
    if(body){
      $('observer-diff').append(el('p','',`事务 ${body.commitId??'—'} · ${body.success===true?'提交成功':'未成功'} · 新节点 ${body.createdNodes??'—'} · 新关系 ${body.createdRelations??'—'} · 证据 ${body.registeredEvidence??'—'}`));
      if(plan){const d=el('details');d.append(el('summary','','查看实际计划节点、关系及状态关闭'),el('pre','',pretty({created:plan.createIndividuals,relations:plan.assertRelations,closed:plan.closeStates})));$('observer-diff').append(d);}
    }else $('observer-diff').append(el('p','hx-caption','游标位置尚无 executePlan 返回；缺失值显示 —。历史结果可在业务回放查看。'));
    const decision=visible.find(e=>e.kind==='review_decision');const request=visible.find(e=>e.kind==='review_request');
    const waitMs=decision&&request?decision.elapsedMs-request.elapsedMs:null;
    const end=visible.find(e=>e.kind==='run_end');const workflow=end?.elapsedMs;
    const source=visible.find(e=>e.kind==='run_start')?.payload?.reviewSource;
    const ms=v=>typeof v==='number'?`${v.toFixed(2)} ms`:'—';
    $('observer-latency').replaceChildren(...[
      `reviewSource: ${source??'见历史 metadata'} · graphBackend: run-local snapshot`,
      `updateLatencyMs: ${ms(body?.durationMs)} · activeElapsedMs: ${ms(workflow!=null&&waitMs!=null?workflow-waitMs:null)} · workflowElapsedMs: ${ms(workflow)}`,
      'latencyScope: executePlan in-memory transaction only; excludes model inference and Jena persistence',
      '候选提案不等于发布。工作流含人工等待；active 耗时扣除等待。'
    ].map(t=>el('p','',t)));
    renderLanes();
  }
  async function review(status) {
    if(posting)return;
    const reviewer=$('observer-reviewer').value.trim(),reason=$('observer-reason').value.trim();
    if(!reviewer||!reason){$('observer-review-status').textContent='请填写复核人和复核意见。';return;}
    posting=true;$('observer-confirm').disabled=$('observer-reject').disabled=true;
    try{await get(`/api/runs/${encodeURIComponent(selected)}/review`,{status,reviewer,reason,proposalId:lanes.proposalId});$('observer-review-status').textContent='决定已封存；本轮运行进程正在处理发布、图谱计划与反馈。';await refresh();}
    catch(error){$('observer-review-status').textContent=error.message;}
    finally{posting=false;$('observer-confirm').disabled=$('observer-reject').disabled=false;}
  }
  $('observer-confirm').addEventListener('click',()=>review('approved'));$('observer-reject').addEventListener('click',()=>review('rejected'));
  $('observer-retry').addEventListener('click',()=>review(lanes.decision?.status));
  $('observer-cursor').addEventListener('input',()=>{follow=false;render();});$('observer-live').addEventListener('click',()=>{follow=true;render();});
  $('observer-go-playback').addEventListener('click',()=>{$('playback-tab').click();$('run-button').scrollIntoView({block:'center'});});
  window.addEventListener('run-started',e=>{choose(e.detail.runId);session=e.detail;$('hermes-tab').click();refresh();});
  window.addEventListener('run-selected',e=>{choose(e.detail.runId);refresh();});
  window.setInterval(()=>{if(!document.hidden)refresh();},500);refresh();
})();
