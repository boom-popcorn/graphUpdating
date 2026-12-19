/* Business playback uses only the selected run's events and saved artifacts. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  const labels={run_start:'开始运行',change_sensed:'接收观测证据',stage_start:'开始处理',stage_end:'阶段返回',semantic_facts_constructed:'构建语义事实',check_result:'校验返回',review_request:'等待人工审核',review_decision:'人工审核决定',ontology_published:'发布本体',writes_staged:'暂存写入计划',writes_released:'放行写入',writes_discarded:'丢弃暂存计划',graph_updated:'更新图谱',evolution_feedback:'演化反馈',run_error:'运行错误',run_end:'运行结束',fast_committed:'提交图谱',rule_inference:'规则推理'};
  const stages={semantic_perception:'语义感知',ontology_evolution:'本体演化',decision_planning:'决策规划',action_execution:'动作执行',human_review:'人工审核',ontology_evolution_feedback_round:'演化反馈'};
  let runId=null,events=[],business=null,index=0,following=true,timer=null,evidenceFilter='all';
  const el=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  const pretty=v=>JSON.stringify(v,null,2);
  function reset(id){if(runId===id)return;stop();runId=id;events=[];business=null;index=0;following=true;$('actual-business').textContent='等待本轮运行产物';}
  function steps(){const result=events.filter(e=>labels[e.kind]||e.kind==='tool_result').map(e=>({title:(stages[e.stage]?stages[e.stage]+' · ':'')+(labels[e.kind]||'工具返回 '+(e.name||'')),event:e}));if(business)result.push({title:'本轮业务快照',snapshot:true});return result;}
  function stop(){if(timer!==null)clearInterval(timer);timer=null;$('auto-button').textContent='自动播放';}
  function showRaw(container,title,value){const d=el('details');d.append(el('summary',title),el('pre',pretty(value)));container.append(d);}
  function evidence(){return business?.report?.deltaSemantics?.evidence||[];}
  const isTrajectory=e=>/ais|radar|trajectory|轨迹|雷达/i.test(e.source||e.type||'')&&!/static|text/i.test(e.source||e.type||'');
  function context(){
    const current=steps()[index],visible=current?.snapshot?events:events.filter(e=>e.seq<=(current?.event?.seq||0));
    const last=kind=>[...visible].reverse().find(e=>e.kind===kind)?.payload;
    return {current,visible,last,report:business?.report||{},input:business?.report?.deltaSemantics||{},snapshot:!!current?.snapshot};
  }
  function row(label,value){const n=el('div'),a=el('span',label),b=el('span',value);n.className='change-row';a.className='change-kind';b.className='change-value';n.append(a,b);return n;}
  function dashboard(){
    const {visible,last,report,input,snapshot}=context(),observed=!!last('change_sensed')||snapshot;
    const times=(observed?evidence():[]).map(e=>e.timestamp).filter(Boolean).sort(),state=(input.states||[]).at(-1)||{};
    $('pb-headline').textContent=input.vesselId?`${input.vesselId} · 本体驱动知识更新`:'本体驱动知识图谱更新';
    $('pb-subject').textContent=[input.vesselId,input.areaId].filter(Boolean).join(' / ')||'等待观测';
    $('pb-time').textContent=times.length?`${String(times[0]).slice(11,19)}–${String(times.at(-1)).slice(11,19)}`:'—';
    $('pb-speed').textContent=observed&&state.speed!=null?`${state.speed} ${state.unit||''}`:'—';
    $('pb-distance').textContent=observed&&state.travelDistance!=null?`${state.travelDistance} ${state.distanceUnit||''}`:'—';
    $('pb-evidence-count').textContent=`${observed?evidence().length:0} 条`;
    const published=last('ontology_published'),request=last('review_request'),decision=last('review_decision');
    const proposal=request||(snapshot?report.evolutionProposal:null);
    const base=published?.baseVersion||request?.baseVersion||(snapshot?report.dualLane?.baseVersion:null);
    const candidate=published?.ontologyVersion||(snapshot?report.candidateVersion:null)||request?.validation?.ontologyVersion;
    $('pb-version').textContent=published?.ontologyVersion||(snapshot?report.ontologyVersion:null)||base||'—';
    $('pb-version-tree').replaceChildren();
    if(base||candidate){const a=el('div',base||'—'),link=el('div'),b=el('div',candidate||'—'),caption=el('span',published||(snapshot&&report.published)?'已发布':'候选 / 待审核');a.className='version-node';link.className='version-link';b.className='version-node'+(published||(snapshot&&report.published)?' current':'');caption.className='version-caption';$('pb-version-tree').append(a,link,b,caption);}else $('pb-version-tree').append(el('span','等待本轮提案'));
    const operators=proposal?.operators||[];
    const operationNames={addClass:'新增类',addObjectProperty:'对象属性',addDataProperty:'数据属性',rule:'规则草案',action:'动作草案'};
    $('pb-changes').replaceChildren(...operators.map(o=>row(operationNames[o.operation||o.kind]||o.operation||o.kind||'变更',o.id||o.name||'见提案')));
    if(!operators.length)$('pb-changes').append(el('span','当前步骤尚无提案变更'));
    $('pb-checks').replaceChildren();
    const check=(label,pass,note)=>{const n=el('div'),icon=el('span',pass===true?'✓':pass===false?'×':'·'),caption=el('span',note||(pass===true?'通过':pass===false?'未通过':'待检查'));n.className='check-row';icon.className='check-icon'+(pass===false?' fail':pass===true?'':' pending');caption.className='check-note';n.append(icon,el('span',label),caption);$('pb-checks').append(n);};
    check('本体一致性检查',(request?.validation||(snapshot?report.ontologyValidation:null))?.consistent);
    const checks=snapshot?report.planValidation?.checks:null;
    const names={typeCheck:'对象类型',domainRangeCheck:'关系范围',mutualExclusionCheck:'互斥约束',temporalCheck:'时间顺序',provenanceCheck:'证据来源',ruleReferenceCheck:'规则引用',impactSubgraphCheck:'影响子图',threatEvidenceCheck:'事件证据'};
    if(checks)Object.entries(checks).forEach(([key,value])=>check(names[key]||key,value));else check('当前阶段校验',last('check_result')?.passed);
    check('人工审核',decision?decision.status==='approved':undefined,decision?`${decision.reviewer} · ${decision.status==='approved'?'批准':'驳回'}`:'待审核');
    const execution=last('graph_updated')?.execution||last('fast_committed')?.execution||(snapshot?report.executionResult:null);
    const end=last('run_end'),error=visible.at(-1)?.kind==='run_error';
    $('pb-state').textContent=error?'本步发生错误':end?(end.success?'流程已完成':'流程未成功'):request&&!decision?'等待人工审核':execution?.success?'图谱已提交':runId?'运行过程回放':'等待开始';
    $('pb-state-icon').textContent=error?'!':end?.success?'✓':request&&!decision?'…':'○';
    $('pb-progress').textContent=steps().length?`${index+1} / ${steps().length}`:'尚未运行';
    $('pb-agents').replaceChildren(...Object.entries(stages).map(([key,label],i)=>{
      const stageEvents=visible.filter(e=>e.stage===key||(key==='human_review'&&['review_request','review_decision'].includes(e.kind))),latest=stageEvents.at(-1);
      const done=stageEvents.some(e=>e.kind==='stage_end'&&e.payload?.completed===true||e.kind==='review_decision');
      const failed=latest?.kind==='run_error'||latest?.kind==='stage_end'&&latest.payload?.completed===false;
      const n=el('div'),number=el('div',String(i+1)),body=el('div'),name=el('div',label),summary=el('div',latest?explain(latest).join(' '):'等待本轮实际事件'),status=el('div',failed?'未完成':done?'已返回':latest?'处理中':'待开始');
      n.className='agent'+(failed?' error':done?' done':latest?' active':'');number.className='agent-index';name.className='agent-name';summary.className='agent-summary';status.className='agent-status';body.append(name,summary);n.append(number,body,status);return n;
    }));
    $('pb-results').replaceChildren();
    if(execution){const n=el('div');n.className='pb-result-card';n.append(el('strong',execution.success?'图谱提交成功':execution.success===false?'图谱提交失败':'提交状态未记录'),el('p',`提交 ${execution.commitId||'—'} · 本体版本 ${$('pb-version').textContent}`));$('pb-results').append(n);}
    (snapshot?report.updatePlan?.createIndividuals||[]:[]).forEach(node=>{const n=el('div');n.className='pb-result-card';n.append(el('strong',`${node.id} · ${node.type}`),el('p',execution?.success?'实际提交计划中的对象':'计划对象，尚无成功提交记录'));showRaw(n,'属性与证据',node);$('pb-results').append(n);});
    if(!$('pb-results').children.length)$('pb-results').append(el('p',decision?.status==='rejected'?'提案已驳回，暂存计划不提交。':'当前步骤尚无成功提交记录；结果将在实际执行后展示。'));
    const metrics=[['新增节点',execution?.createdNodes],['新增关系',execution?.createdRelations],['登记证据',execution?.registeredEvidence],['图谱执行耗时',typeof execution?.durationMs==='number'?`${execution.durationMs.toFixed(2)} ms`:null]];
    $('pb-metrics').replaceChildren(...metrics.map(([label,value])=>{const n=el('div'),a=el('div',label),b=el('span',value??'—');n.className='metric';a.className='metric-label';b.className='metric-value';n.append(a,b);return n;}));
  }
  function explain(e){
    const p=e.payload||{},out=[];
    if(e.kind==='change_sensed')out.push(`对象 ${p.vesselId||'未记录'}，接收 ${(p.evidenceIds||[]).length} 条证据；数据类型：${(p.modalities||[]).join('、')||'未记录'}。`);
    if(e.kind==='stage_start')out.push(`调用 ${p.provider||'未记录服务'} / ${p.model||'未记录模型'}，第 ${p.attempt||1} 次尝试。`);
    if(e.kind==='stage_end')out.push(p.completed===true?'该阶段已返回完成。':p.completed===false?'该阶段未完成，请查看返回中的原因。':'阶段已返回，完成状态未记录。');
    if(e.kind==='semantic_facts_constructed')out.push(`构建 ${(p.textFacts||[]).length} 条文本事实，发现 ${(p.unknownSemantics||[]).length} 项待映射语义。`);
    if(e.kind==='check_result')out.push(`本次校验${p.passed===true?'通过':p.passed===false?'未通过':'状态未记录'}。${(p.problems||[]).join('；')}`);
    if(e.kind==='review_request')out.push(`提案 ${p.proposalId||'未记录'} 等待真人审核，包含 ${(p.operators||[]).length} 项变更。HermiT 一致性：${p.validation?.consistent===true?'通过':'见报告'}。此时尚未批准发布。`);
    if(e.kind==='review_decision')out.push(`审核人：${p.reviewer||'未记录'}；决定：${p.status==='approved'?'批准':p.status==='rejected'?'驳回':p.status||'未记录'}；意见：${p.reason||'未记录'}。`);
    if(e.kind==='ontology_published')out.push(`已发布本体：${p.baseVersion||'未记录'} → ${p.ontologyVersion||'未记录'}。`);
    if(e.kind==='graph_updated'||e.kind==='fast_committed'){const x=p.execution||{};out.push(`图谱提交${x.success===true?'成功':x.success===false?'失败':'状态未记录'}；新增节点 ${x.createdNodes??'未记录'}，新增关系 ${x.createdRelations??'未记录'}，关闭状态 ${x.closedStates??'未记录'}；提交编号 ${x.commitId||'未记录'}。`);}
    if(['writes_staged','writes_released','writes_discarded'].includes(e.kind))out.push(`${labels[e.kind]}：${p.count??'未记录'} 项；计划 ${p.planId||'见原始返回'}。`);
    if(e.kind==='rule_inference')out.push(`本次规则命中 ${(p.ruleHits||[]).length} 条，计划校验${p.planPassed===true?'通过':p.planPassed===false?'未通过':'未记录'}。`);
    if(e.kind==='evolution_feedback')out.push(`将审核决定送入演化反馈；来源提案 ${p.sourceProposalId||'未记录'}。反馈提案需另行审核。`);
    if(e.kind==='run_error')out.push(p.error||'本步记录了运行错误，后续恢复情况以之后事件为准。');
    if(e.kind==='run_end')out.push(`本次流程${p.success===true?'成功结束':p.success===false?'失败结束':'结束'}；状态 ${p.status||'未记录'}。`);
    return out.length?out:['已记录本步实际交互，可展开查看完整输入与返回。'];
  }
  function drawMap(){
    const ctx=context();
    const items=(ctx.last('change_sensed')||ctx.snapshot?evidence():[]).map((e,i)=>({...e,order:i})).sort((a,b)=>String(a.timestamp||'').localeCompare(String(b.timestamp||''))||a.order-b.order);
    const target=$('pb-map');target.replaceChildren();$('pb-evidence').replaceChildren();
    $('pb-map-nodes').replaceChildren();
    if(!items.length){target.append(el('p',runId?'本轮输入证据尚未就绪；不生成虚构轨迹。':'开始运行或选择历史记录后，根据本轮输入绘制。'));return;}
    const trajectory=items.filter(isTrajectory);
    const subjects=[...new Set(trajectory.map(e=>e.subject||'未标注对象'))];
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox',`0 0 420 ${Math.max(250,subjects.length*170+60)}`);svg.setAttribute('role','img');svg.setAttribute('aria-label','本轮海上态势与观测轨迹示意');
    const shape=(tag,attrs,text)=>{const n=document.createElementNS('http://www.w3.org/2000/svg',tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));if(text)n.textContent=text;svg.append(n);return n;};
    const current=steps()[index];const payload=pretty(current?.event?.payload||{});
    const height=Math.max(250,subjects.length*170+60);
    shape('rect',{x:0,y:0,width:420,height,fill:'#f0f6f3'});
    for(let y=15;y<height;y+=20)for(let x=0;x<420;x+=30)shape('path',{d:`M${x} ${y} q7 -5 15 0 t15 0`,fill:'none',stroke:'#d8e7e1','stroke-width':1});
    if(ctx.input.areaId){shape('path',{d:`M110 30 C190 0 325 28 365 80 C400 130 360 ${height-35} 275 ${height-25} C170 ${height} 75 ${height-75} 85 95 Z`,fill:ctx.input.areaSensitive?'#e2eee5':'#e7f0ee',stroke:'#7ca08e','stroke-dasharray':'5 3'});shape('text',{x:210,y:28,'text-anchor':'middle',fill:'#487765','font-size':11},`${ctx.input.areaSensitive?'敏感海域':'观测区域'} ${ctx.input.areaId}`);}
    subjects.forEach((subject,row)=>{
      const groups=new Map();trajectory.filter(e=>(e.subject||'未标注对象')===subject).forEach(e=>{const key=e.timestamp?String(e.timestamp).slice(0,16):e.id;if(!groups.has(key))groups.set(key,[]);groups.get(key).push(e);});
      const points=[...groups.values()],coords=points.map((_,i)=>({x:100+(points.length===1?100:i*220/(points.length-1)),y:85+row*170+Math.sin(i*1.8)*35+i%2*15}));
      shape('text',{x:18,y:55+row*170,fill:'#203b3b','font-size':12},subject);
      if(coords.length>1)shape('path',{d:coords.map((p,i)=>`${i?'L':'M'}${p.x} ${p.y}`).join(' '),fill:'none',stroke:'#307fa1','stroke-width':3,'stroke-dasharray':'7 5','stroke-linejoin':'round'});
      points.forEach((group,i)=>{const {x,y}=coords[i],active=group.some(e=>payload.includes(e.id));const c=shape('circle',{cx:x,cy:y,r:active?8:6,fill:'#fff',stroke:active?'#ad6226':'#28799b','stroke-width':3});c.append(el('title',group.map(e=>`${e.id} · ${e.timestamp||'时间未记录'}`).join(' / ')));shape('text',{x,y:y+25,'text-anchor':'middle','font-size':10,fill:'#33515b'},String(group[0].timestamp||'').slice(11,16)||String(i+1));});
      const end=coords.at(-1);if(end)shape('path',{d:`M${end.x+10} ${end.y-12} l18 8 -18 8 4 -8 Z`,fill:'#365b74'});
    });
    target.append(svg);
    if(!trajectory.length)shape('text',{x:210,y:130,'text-anchor':'middle',fill:'#687576','font-size':12},'本轮没有可用轨迹证据');
    const old=Object.entries(business?.initialGraph?.nodes||{}).filter(([,n])=>(n.types||[]).some(t=>/State$/.test(t)));
    old.forEach(([id,n])=>{const card=el('div',`保留历史 · ${id} · ${(n.types||[]).join(' / ')}`);card.className='pb-node';$('pb-map-nodes').append(card);});
    if(ctx.snapshot)(ctx.report.updatePlan?.createIndividuals||[]).forEach(n=>{const card=el('div',`${ctx.report.executionResult?.success?'已提交':'计划'} · ${n.id} · ${n.type}`);card.className='pb-node new';$('pb-map-nodes').append(card);});
    items.filter(e=>evidenceFilter==='all'||(evidenceFilter==='trajectory'?isTrajectory(e):!isTrajectory(e))).forEach(e=>{
      const n=el('div'),kind=el('span',e.source||e.type||'—'),body=el('div'),id=el('div',e.id||'未编号'),stamp=el('div',e.timestamp||'时间未记录'),confidence=el('span',e.confidence??'—');n.className='evidence'+(payload.includes(e.id)?' current':'');kind.className='evidence-kind';id.className='evidence-id';stamp.className='evidence-time';confidence.className='confidence';body.append(id,stamp);if(e.text||e.quote){const quote=el('div',e.text||e.quote);quote.className='evidence-quote';body.append(quote);}n.append(kind,body,confidence);$('pb-evidence').append(n);
    });
  }
  function render(){
    const list=steps();index=Math.max(0,Math.min(index,list.length-1));
    $('pb-run').textContent=runId?'运行 '+runId:'尚未选择运行';$('pb-count').textContent=list.length?`${index+1} / ${list.length} 步`:'等待本轮事件';
    $('pb-cursor').max=String(Math.max(0,list.length-1));$('pb-cursor').value=String(index);
    $('pb-prev').disabled=!list.length||index===0;$('pb-next').disabled=!list.length||index===list.length-1;$('auto-button').disabled=!list.length;
    $('pb-steps').replaceChildren(...list.map((s,i)=>{const b=el('button',`${i+1}. ${s.title}`);b.type='button';b.setAttribute('aria-current',String(i===index));b.addEventListener('click',()=>seek(i));return b;}));
    $('pb-detail').replaceChildren();const current=list[index];$('pb-title').textContent=current?.title||'等待开始';
    if(current?.snapshot){
      const r=business.report||{};const execution=r.executionResult||{};
      $('pb-description').textContent=`实际状态：${r.status||'未记录'}；本体版本：${r.ontologyVersion||'未记录'}；发布：${r.published?'已发布':'未发布'}；图谱提交：${execution.success===true?'成功':execution.success===false?'失败':'尚无成功提交记录'}。这是已读取的最新快照。`;
      [['本体提案与变更',r.evolutionProposal],['更新计划',r.updatePlan],['计划校验',r.planValidation],['实际执行结果',execution],['图谱快照',business.graph]].forEach(([title,v])=>showRaw($('pb-detail'),title,v));
    }else if(current){
      const e=current.event;$('pb-description').textContent=`${e.ts||'时间未记录'} · 事件 #${e.seq} · ${e.name||e.kind}。以下为该步实际记录；步骤返回不自动代表业务成功。`;
      explain(e).forEach(text=>$('pb-detail').append(el('p',text)));
      showRaw($('pb-detail'),'查看本步原始记录',e.payload||{});
    }else $('pb-description').textContent='本轮事件到达后，可逐步查看实际动作与返回。';
    dashboard();drawMap();
  }
  function seek(i){following=false;stop();index=i;render();}
  $('pb-prev').addEventListener('click',()=>seek(index-1));$('pb-next').addEventListener('click',()=>seek(index+1));$('pb-cursor').addEventListener('input',()=>seek(Number($('pb-cursor').value)));
  $('pb-latest').addEventListener('click',()=>{stop();following=true;index=steps().length-1;render();});
  $('auto-button').addEventListener('click',()=>{if(timer!==null){stop();return;}following=false;if(index>=steps().length-1)index=0;render();$('auto-button').textContent='暂停播放';timer=setInterval(()=>{if(index>=steps().length-1){stop();return;}index++;render();},1400);});
  window.addEventListener('playback-events',e=>{reset(e.detail.runId);events=e.detail.events;if(following)index=steps().length-1;render();});
  window.addEventListener('business-result',e=>{reset(e.detail.runId);business=e.detail;if(following)index=steps().length-1;render();});
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop();});
  ['all','trajectory','text'].forEach(filter=>$('pb-filter-'+filter).addEventListener('click',()=>{evidenceFilter=filter;['all','trajectory','text'].forEach(key=>$('pb-filter-'+key).setAttribute('aria-pressed',String(key===filter)));drawMap();}));
  render();
})();
