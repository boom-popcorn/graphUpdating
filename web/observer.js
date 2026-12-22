/* Shared execution session: polling never starts a model conversation. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const stages = ['semantic_perception','ontology_evolution','decision_planning','action_execution','human_review','ontology_evolution_feedback_round'];
  const labels = ['语义感知','本体演化','决策规划','动作执行','人工审核','演化反馈'];
  const eventNames={no_schema_gap:'常规更新：复用现有本体',schema_reused:'复用现有本体版本'};
  const statusNames = {queued:'排队中',running:'运行中',awaiting_review:'等待本体提案人工审核',review_recovery:'管理进程需恢复 · 决定已封存',completed:'已完成',failed:'失败',historical:'历史运行',idle:'暂无运行'};
  let lanes = {enabled:false};
  let ruleFormKey = '';
  const ruleChoices=document.createElement('fieldset');
  $('observer-review-zh').after(ruleChoices);
  function renderRuleChoices() {
    const key=selected+':'+lanes.proposalId+':'+!!lanes.decision;
    if(key===ruleFormKey)return;
    ruleFormKey=key;ruleChoices.replaceChildren(el('legend','','规则激活（可选，默认不激活）'));
    ruleChoices.append(el('p','','仅执行受支持的合取条件与类型推导，不执行外部动作；未选择规则继续作为草稿。'));
    for(const rule of lanes.ruleOptions||[]){
      const label=el('label'),input=el('input');input.type='checkbox';input.value=rule.id;
      input.disabled=rule.builtin||!rule.supported||!!lanes.decision;
      input.checked=rule.builtin||(lanes.decision?.activateRules||[]).includes(rule.id);
      label.append(input,el('span','',rule.id+(rule.builtin?' · 初始本体内置，默认生效':rule.supported?'':' · 不支持激活：'+rule.error)),el('pre','',rule.swrl||''));
      ruleChoices.append(label);
    }
  }
  let session = {}, selected = null, events = [], cursor = 0, follow = true, busy = false, loadedBusiness = null, posting = false, selectionToken = 0;
  // 轮询每 500ms 触发一次；只有数据真正变化时才重建 DOM，避免抹掉用户展开状态与滚动位置。
  const renderCache = new Map();
  const openCards = new Set();   // 已展开的统计卡片（按 key）
  const openEvents = new Set();  // 已展开的事件（按 seq）
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  const pretty=v=>typeof v==='string'?v:JSON.stringify(v,null,2);

  // ===== 本轮变更中文解读（供人工审核） =====
  // 术语词典：把英文标识拆成词根逐段翻译，未命中的词根保留英文，避免编造。
  const GLOSSARY = {
    // 类 / 实体
    FishingVessel:'渔船', Vessel:'船舶', Plat:'平台', Device:'设备', Env:'环境', Image:'图像', Video:'视频',
    Event:'事件', TemporalEntity:'时间实体', Instant:'时点', State:'状态', Observation:'观测', Evidence:'证据',
    FishingEvent:'捕鱼事件', AISObservation:'AIS观测', RadarObservation:'雷达观测', TrajectoryObservation:'轨迹观测',
    TextObservation:'文本观测', VhfCallEvent:'VHF呼叫事件', CommunicationActivity:'通信活动',
    LoiteringState:'游荡状态', CirclingState:'盘旋状态', UnderWayState:'航行中状态', SensitiveArea:'敏感海域',
    CirclingObservation:'盘旋观测', CirclingEvent:'盘旋事件', CirclingPatternObservation:'盘旋模式观测',
    SuspiciousCirclingEvent:'可疑盘旋事件', SuspiciousVessel:'可疑船舶', SuspiciousLoiteringVessel:'可疑游荡船舶',
    ReportedSuspiciousVessel:'被举报可疑船舶', SuspectedIllegalFishingVessel:'涉嫌非法捕捞船舶',
    SuspectedIllegalFishingReport:'涉嫌非法捕捞报告', PublicReportEvent:'公开报告事件', SensitiveAreaLoiteringVessel:'敏感海域游荡船舶',
    GearDeclarationConflict:'渔具申报冲突', GearDeclarationMismatch:'渔具申报不一致', DirectionalAntenna:'定向天线',
    ForeignEncryptedCommunication:'境外加密通信', UnansweredVhfCall:'未应答VHF呼叫', TextEvidence:'文本证据',
    TextFact:'文本事实', EvidenceRecord:'证据记录', ReviewRequiredVessel:'需复核船舶', VesselUnderReview:'复核中船舶',
    LoiteringCandidateState:'游荡候选状态', CirclingLoiteringCandidate:'盘旋游荡候选',
    PossibleNonCooperativeBehaviorIndicator:'可能不合作行为指标', StateDiscrepancy:'状态不一致',
    StateSupersessionConflict:'状态覆盖冲突', TrajectoryPatternObservation:'轨迹模式观测',
    // 对象属性
    hasState:'具有状态', hasDevice:'具有设备', hasImage:'具有图像', hasVideo:'具有视频', hasInstant:'具有时点',
    hasObject:'具有对象', hasSubject:'具有主体', hasObservation:'具有观测', hasEvidence:'具有证据',
    hasTrajectoryObservation:'具有轨迹观测', hasTextFact:'具有文本事实', dependsOn:'依赖于', locatedIn:'位于',
    supportedByEvidence:'由证据支持', isEmitterOf:'发射方为', isReceiverOf:'接收方为',
    validFromInstant:'起始有效时点', validToInstant:'终止有效时点',
    // 数据属性
    speed:'航速', durationSeconds:'持续秒数', travelDistance:'航行距离', trajectoryPattern:'轨迹模式',
    observedTrajectoryPattern:'观测轨迹模式', coordinate:'坐标', timestamp:'时间戳', callSign:'呼号',
    vesselType:'船舶类型', declaredVesselType:'申报船舶类型', declaredGearType:'申报渔具类型',
    deviceNumber:'设备编号', encryptedMessageCount:'加密报文数', encryptedFrequency:'加密频段',
    antenna:'天线', hasDirectionalAntenna:'是否有定向天线', areaSensitive:'区域敏感性', confidence:'置信度',
    evidenceConfidence:'证据置信度', trajectoryConfidence:'轨迹置信度', evidenceSource:'证据来源',
    evidenceType:'证据类型', extractor:'提取器', modality:'模态', source:'来源', quote:'引文', rawText:'原文',
    vesselName:'船名', identity:'身份标识', publicReport:'公开报告', reportedSuspicion:'举报怀疑内容',
    reviewRequired:'需复核', responseStatus:'应答状态', vhfResponse:'VHF应答', callAttempts:'呼叫次数',
    weather:'天气', foreignAddress:'境外地址', encryptedTraffic:'加密通信量', hasFishingGear:'是否有渔具',
    speedRangeKn:'航速区间(节)', validFrom:'有效起始', validTo:'有效终止',
    // 词根（兜底，用于拼接未整体命中的长名字）
    Circling:'盘旋', Loitering:'游荡', Suspicious:'可疑', Sensitive:'敏感', Candidate:'候选',
    Review:'复核', Report:'报告', Observation:'观测', Pattern:'模式', Trajectory:'轨迹',
    Vessel:'船舶', Fishing:'捕捞', Gear:'渔具', Declaration:'申报', Conflict:'冲突', Mismatch:'不一致',
    Encrypted:'加密', Communication:'通信', Antenna:'天线', Directional:'定向', Foreign:'境外',
    UnderWay:'航行中', Supersession:'覆盖', Discrepancy:'不一致', Indicator:'指标',
    Text:'文本', Evidence:'证据', State:'状态', Event:'事件', Time:'时间', Valid:'有效',
    has:'具有', is:'是', From:'起始', To:'终止', Count:'数量', Type:'类型', Name:'名称',
    R1:'内置规则R1·低速游荡判定', R2:'规则R2·盘旋状态判定', R3:'规则R3', R4:'规则R4', R5:'规则R5'
  };
  const KIND_ZH = {addClass:'新增类', addObjectProperty:'新增对象属性', addDataProperty:'新增数据属性', rule:'新增规则', action:'新增动作绑定'};
  // 把单个标识翻译成中文（整体命中优先，否则按驼峰/下划线拆词根）。
  function zhName(name){
    if(!name) return '';
    if(GLOSSARY[name]) return GLOSSARY[name];
    const parts = String(name).replace(/([a-z0-9])([A-Z])/g,'$1 $2').split(/[\s_]+/).filter(Boolean);
    const translated = parts.map(p=>GLOSSARY[p]||GLOSSARY[p[0]?.toUpperCase()+p.slice(1)]||p);
    return translated.join('·');
  }
  // 把 SWRL 规则改写成中文白话（保留符号与英文原名，只翻译谓词与比较符）。
  function swrlToZh(swrl){
    if(!swrl) return '';
    const cmp = {lessThan:'小于', lessThanOrEqual:'不大于', greaterThan:'大于', greaterThanOrEqual:'不小于', equal:'等于', notEqual:'不等于'};
    const atoms = String(swrl).split('->').map(s=>s.trim());
    const renderSide = side => side.split('^').map(a=>{
      a=a.trim(); if(!a) return '';
      const m=a.match(/^([\w:]+)\((.*)\)$/s); if(!m) return a;
      const pred=m[1], args=m[2];
      if(pred.startsWith('swrlb:')){
        const op=cmp[pred.slice(6)]||pred.slice(6);
        const parts=args.split(',').map(x=>x.trim().replace(/^\?/,'变量'));
        return parts.length>=2?`${parts[0]} ${op} ${parts.slice(1).join('、')}`:`${parts.join(' ')} ${op}`;
      }
      const argsZh = args.split(',').map(x=>{
        const t=x.trim(); return t.startsWith('"')?t:t.replace(/\?/g,'变量');
      }).join('、');
      return `${zhName(pred)}(${argsZh})`;
    }).filter(Boolean).join('，并且 ');
    if(atoms.length===2) return `若 ${renderSide(atoms[0])}，则 ${renderSide(atoms[1])}`;
    return atoms.map(renderSide).join(' → ');
  }
  // 从 lanes 生成"本轮变更中文解读"的结构化数据。
  function buildChangeExplanation(lanes){
    const ops = lanes.operators||[];
    const items = ops.map(op=>{
      const kind = KIND_ZH[op.operation]||op.kind||'变更';
      const name = op.id||'';
      let detail=[], why='';
      if(op.operation==='addClass'){ detail.push(`父类：${zhName(op.parent)||'（顶层类）'}（${op.parent||'—'}）`); why='语义感知发现现有本体缺少能表达本轮观测的类型，新增此类以承载新出现的实体/状态，供后续规则与图谱引用。'; }
      else if(op.operation==='addObjectProperty'){ detail.push(`定义域：${zhName(op.domain)}（${op.domain||'—'}）`,`值域：${zhName(op.range)}（${op.range||'—'}）`); why='观测中出现两类实体之间的新关系，现有本体无对应谓词，新增此对象属性以在图谱中表达该关系。'; }
      else if(op.operation==='addDataProperty'){ detail.push(`定义域：${zhName(op.domain)}（${op.domain||'—'}）`,`数据类型：${op.datatype||'—'}`,op.unit?`单位：${op.unit}`:null); why='观测中出现现有本体无法记录的量化/定性特征，新增此数据属性以把该特征写入图谱并供规则判断使用。'; }
      else if(op.kind==='rule'||op.swrl){ detail.push(`SWRL：${op.swrl||'—'}`); why='为把新类型的判定条件固化为可复用推理，新增此规则；命中后自动为符合条件的实体推断类型或关系。'; }
      else if(op.kind==='action'){ detail.push(`动作：${op.action||'—'}`,`绑定规则：${op.rule||'—'}`); why='规则命中后需要留痕或记录候选，新增此动作绑定，使推理结果可追溯。'; }
      detail = detail.filter(Boolean);
      return {kind, name, nameZh:zhName(name), detail, why, swrlZh:op.swrl?swrlToZh(op.swrl):''};
    });
    const impact = lanes.impact||{};
    const rationale = lanes.rationale||'';
    return {items, impact, rationale, counts:lanes.counts||{}};
  }
  function escapeHtml(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
  // 生成可下载的完整中文审核说明（自包含 HTML，离线可看）。
  function buildReviewNoteHtml(lanes){
    const ex = buildChangeExplanation(lanes);
    const runId = selected||'';
    const rows = ex.items.map((it,i)=>`<tr><td>${i+1}</td><td>${escapeHtml(it.kind)}</td><td>${escapeHtml(it.name)}</td><td>${escapeHtml(it.nameZh)}</td><td>${it.detail.map(escapeHtml).join('<br>')}${it.swrlZh?`<br><span class="zh">白话：${escapeHtml(it.swrlZh)}</span>`:''}</td><td>${escapeHtml(it.why)}</td></tr>`).join('');
    const counts = ex.counts;
    const countRows = Object.entries(counts).map(([k,v])=>`<tr><td>${({classes:'类',objectProperties:'对象属性',dataProperties:'数据属性',rules:'规则'})[k]||k}</td><td>${v.base} → ${v.candidate}</td><td>${escapeHtml((v.added||[]).map(n=>n+'（'+zhName(n)+'）').join('、')||'无')}</td><td>${escapeHtml((v.removed||[]).join('、')||'无')}</td></tr>`).join('');
    const ruleRows = (lanes.ruleOptions||[]).map(r=>`<tr><td>${escapeHtml(r.id)}</td><td>${escapeHtml(zhName(r.id))}</td><td>${r.builtin?'内置·默认生效':r.supported?'可勾选激活':'不支持激活'}</td><td><code>${escapeHtml(r.swrl||'')}</code></td><td>${escapeHtml(swrlToZh(r.swrl))}</td></tr>`).join('');
    const validation = lanes.validation||{};
    return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>本体变更审核说明 · ${escapeHtml(runId)}</title>
<style>body{font:15px/1.7 system-ui,'Microsoft YaHei',sans-serif;color:#1f2d27;max-width:1080px;margin:32px auto;padding:0 20px}h1,h2,h3{color:#174f47}h2{margin-top:34px;border-bottom:2px solid #d8e7df;padding-bottom:6px}table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13px}th,td{border:1px solid #d8e7df;padding:8px 10px;text-align:left;vertical-align:top}th{background:#eef6f1}.zh{color:#176b54}.note{background:#fff8e8;border:1px solid #e3c68f;padding:14px 18px;border-radius:4px}code{background:#f1f5f3;padding:1px 4px;word-break:break-all}.small{font-size:12px;color:#5c6b62}</style></head><body>
<h1>本体变更审核说明（中文）</h1>
<p class="small">运行 ${escapeHtml(runId)} · 提案 ${escapeHtml(lanes.proposalId||'')} · 版本 ${escapeHtml(lanes.baseVersion||'')} → ${escapeHtml(lanes.candidateVersion||'')}</p>
<div class="note">本说明为人工审核辅助，由审核界面依据本轮提案的算子与校验结果自动生成，未再次调用大模型。中文译名为逐词翻译，英文原名与 SWRL 原文为准；"为什么改"是依据算子类型给出的通用解释，具体理由见下方"模型原始理由"。</div>
<h2>一、先看结论：本轮改了什么</h2>
<table><tr><th>类别</th><th>数量变化</th><th>新增（中文名）</th><th>移除</th></tr>${countRows}</table>
<h2>二、逐项解读：每一项改了什么、为什么改</h2>
<table><tr><th>#</th><th>变更类型</th><th>英文原名</th><th>中文译名</th><th>改了什么</th><th>为什么改</th></tr>${rows}</table>
<h2>三、规则清单与白话解读</h2>
<table><tr><th>规则</th><th>中文名</th><th>激活状态</th><th>SWRL 原文</th><th>白话解读</th></tr>${ruleRows||'<tr><td colspan="5">本轮无规则</td></tr>'}</table>
<h2>四、模型原始理由（英文原文）</h2>
<p>${escapeHtml(ex.rationale||'（无）')}</p>
<h2>五、HermiT 校验与影响范围</h2>
<pre>${escapeHtml(pretty({validation, impact:ex.impact}))}</pre>
<p class="small">影响范围摘要：受影响节点 ${escapeHtml((ex.impact.affectedNodeIds||[]).join('、')||'—')}；涉及领域 ${escapeHtml((ex.impact.domains||[]).map(zhName).join('、')||'—')}。</p>
</body></html>`;
  }
  // 审核区内嵌的中文速览（默认展开），数据未变则不重建，避免轮询抹掉状态。
  let reviewBriefKey='';
  function renderReviewBrief(){
    const key = `${selected}:${lanes.proposalId}:${JSON.stringify(lanes.counts||{})}:${JSON.stringify(lanes.operators||{})}`;
    if(key===reviewBriefKey) return;
    reviewBriefKey=key;
    const body=$('observer-review-zh-body');
    if(!lanes.enabled){body.replaceChildren(el('p','hx-caption','暂无本轮变更数据。'));return;}
    const ex=buildChangeExplanation(lanes);
    const nodes=[];
    nodes.push(el('p','hx-caption','以下为本轮候选本体相对基版本的变更；英文为正式标识，括号为中文译名。完整说明可点下方按钮下载。'));
    const table=el('table','review-zh-table');
    const thead=el('thead');const htr=el('tr');['变更','英文原名','中文译名','改了什么'].forEach(t=>htr.append(el('th','',t)));thead.append(htr);table.append(thead);
    const tbody=el('tbody');
    ex.items.forEach(it=>{
      const tr=el('tr');
      tr.append(el('td','',it.kind),el('td','',it.name),el('td','',it.nameZh));
      tr.append(el('td','',it.detail.join('；')+(it.swrlZh?'；白话：'+it.swrlZh:'')));
      tbody.append(tr);
    });
    table.append(tbody);nodes.push(table);
    body.replaceChildren(...nodes);
  }
  $('observer-review-note-dl').addEventListener('click',()=>{
    if(!lanes.enabled){$('observer-review-status').textContent='暂无可导出的变更数据。';return;}
    const blob=new Blob([buildReviewNoteHtml(lanes)],{type:'text/html;charset=utf-8'});
    const url=URL.createObjectURL(blob);const a=el('a');a.href=url;a.download=`本体变更审核说明_${selected||'run'}.html`;document.body.append(a);a.click();a.remove();URL.revokeObjectURL(url);
  });
  async function get(url, body) {
    const response=await fetch(url,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined,cache:'no-store',signal:AbortSignal.timeout(15000)});
    const value=await response.json();if(!response.ok)throw new Error(value.error||`HTTP ${response.status}`);return value;
  }
  function choose(id) { if(!id||id===selected)return;selected=id;window.sharedRunId=id;events=[];cursor=0;lanes={enabled:false};follow=true;loadedBusiness=null;selectionToken++;renderCache.clear();openCards.clear();openEvents.clear();$('observer-cursor').value=0;window.dispatchEvent(new CustomEvent('playback-events',{detail:{runId:id,events:[]}})); render(); }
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
    renderRuleChoices();
    renderReviewBrief();
    const published=lanes.publishedVersion===lanes.candidateVersion;
    $('dual-version').textContent=published?`${lanes.baseVersion} → ${lanes.publishedVersion} 已发布`:`${lanes.publishedVersion} → 候选 ${lanes.candidateVersion}`;
    $('observer-staging-status').textContent=`暂存写入计划 ${lanes.itemCount} 条 · 图谱当前 ${lanes.graphNodeCount} 个节点${published?' · 候选版本已发布':''}`;
    $('observer-proposal-status').textContent=`${lanes.proposalId} · ${lanes.proposalStatus}`;
    const names={WAITING_REVIEW:'等待本体审核',RELEASED:'本体已发布，暂存计划复核 / 提交中',COMMITTED:'已写入',DISCARDED:'已丢弃'};
    $('dual-pending').textContent=`${lanes.pendingCount} 条更新等待提交 · ${names[lanes.status]||lanes.status} · 本批 ${lanes.itemCount} 个计划`;
    $('dual-message').textContent=lanes.status==='WAITING_REVIEW'?(lanes.timedOut?'审核已等待较长时间；提案和计划继续保持暂存，必须由人作出决定。':'依赖候选本体的写入计划已暂存，等待人工决定。'):lanes.status==='DISCARDED'?'提案已驳回。暂存计划已丢弃，原始证据和 00 保留。':lanes.status==='COMMITTED'?'01 发布完成；暂存计划已按实际当前版本复核并提交。':'发布后的计划正在复核和提交；失败时保留暂存，等待恢复。';
    const labels={classes:'类',objectProperties:'对象属性',dataProperties:'数据属性',rules:'规则'};
    // 统计卡片：仅当 counts 内容变化才重建；展开状态记录在 openCards，重建后恢复。
    const countsSig=JSON.stringify(lanes.counts||{});
    if(renderCache.get('dual-counts')!==countsSig){
      $('dual-counts').replaceChildren(...Object.entries(lanes.counts||{}).map(([key,value])=>{
        const card=el('div','count-card');card.dataset.key=key;
        const wasOpen=openCards.has(key);
        if(wasOpen)card.classList.add('open');
        const toggle=el('button','count-toggle',`${labels[key]||key} ${value.base} → ${value.candidate}`);
        toggle.type='button';
        const detail=el('div','count-detail');detail.hidden=!wasOpen;
        const added=value.added||[], removed=value.removed||[], all=value.all||[];
        detail.append(el('div','',`本轮新增 ${added.length} · 移除 ${removed.length} · 候选共 ${all.length}`));
        if(added.length){
          const ul=el('ul');added.forEach(n=>ul.append(el('li','added','+ '+n)));detail.append(ul);
        } else {
          detail.append(el('p','empty','本轮无新增'));
        }
        if(removed.length){const ul=el('ul');removed.forEach(n=>ul.append(el('li','muted','− '+n)));detail.append(ul);}
        const allList=el('details');allList.append(el('summary','','查看候选全部 '+all.length+' 项'));
        const ul2=el('ul');all.forEach(n=>ul2.append(el('li','',n)));allList.append(ul2);detail.append(allList);
        toggle.addEventListener('click',()=>{const open=card.classList.toggle('open');detail.hidden=!open;if(open)openCards.add(key);else openCards.delete(key);});
        card.append(toggle,detail);return card;
      }));
      renderCache.set('dual-counts',countsSig);
    } else {
      // 数据未变：同步已有卡片的展开态，避免任何状态漂移。
      $('dual-counts').querySelectorAll('.count-card').forEach(card=>{
        const open=openCards.has(card.dataset.key);card.classList.toggle('open',open);
        const detail=card.querySelector('.count-detail');if(detail)detail.hidden=!open;
      });
    }
    // 提案变更 / HermiT 报告 / 影响范围：仅当内容变化才重建，并保留 <pre> 的滚动位置。
    const proposalSig=JSON.stringify({validation:lanes.validation,rationale:lanes.rationale,operators:lanes.operators,modelOutput:lanes.modelOutput,impact:lanes.impact,decision:lanes.decision});
    if(renderCache.get('dual-proposal')!==proposalSig){
      const proposalNode=$('dual-proposal');
      const prevPre=proposalNode.querySelector('pre');
      const scrollTop=prevPre?prevPre.scrollTop:0, scrollLeft=prevPre?prevPre.scrollLeft:0;
      proposalNode.replaceChildren(el('p','',`HermiT 一致性：${lanes.validation.consistent?'通过':'未通过'} · 使用推理器结果：${lanes.validation.hermitResultUsed?'是':'否'}`),el('pre','',pretty({rationale:lanes.rationale,operators:lanes.operators,modelOutput:lanes.modelOutput,impact:lanes.impact,validation:lanes.validation,decision:lanes.decision})));
      const nextPre=proposalNode.querySelector('pre');
      if(nextPre){nextPre.scrollTop=scrollTop;nextPre.scrollLeft=scrollLeft;}
      renderCache.set('dual-proposal',proposalSig);
    }
    // 暂存计划：同样只在内容变化时重建并保留滚动位置。
    const itemsSig=JSON.stringify(lanes.items);
    if(renderCache.get('dual-items')!==itemsSig){
      const itemsNode=$('dual-items');
      const scrollTop=itemsNode.scrollTop, scrollLeft=itemsNode.scrollLeft;
      itemsNode.textContent=pretty(lanes.items);
      itemsNode.scrollTop=scrollTop;itemsNode.scrollLeft=scrollLeft;
      renderCache.set('dual-items',itemsSig);
    }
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
    // 事件列表：仅当可见事件集合变化才重建；展开状态按 seq 记录并恢复。
    const eventsSig=`${at}|${events.length}|${stream.map(e=>e.seq).join(',')}`;
    if(renderCache.get('observer-events')!==eventsSig){
      $('observer-events').replaceChildren(...stream.map(e=>{
        const n=el('details','observer-event');n.dataset.seq=String(e.seq);
        n.append(el('summary','',`#${e.seq} · ${labels[stages.indexOf(e.stage)]||e.stage||'运行'} · ${eventNames[e.kind]||e.kind} ${e.name||''}${e.truncated?' · 已截断':''}`));
        if(openEvents.has(String(e.seq))){n.open=true;n.append(el('pre','',pretty(e.payload)));}
        n.addEventListener('toggle',()=>{
          if(n.open){openEvents.add(String(e.seq));if(n.children.length===1)n.append(el('pre','',pretty(e.payload)));}
          else openEvents.delete(String(e.seq));
        });
        return n;
      }));
      if(!stream.length)$('observer-events').append(el('p','hx-caption','暂无事件；新运行通过 Hermes callbacks 实时追加事件，历史轨迹不伪造成实时事件。'));
      renderCache.set('observer-events',eventsSig);
    }
    const fastExecution=[...visible].reverse().find(e=>e.kind==='fast_committed');
    const execution=[...visible].reverse().find(e=>e.kind==='tool_result'&&e.name?.endsWith('__executePlan'));
    const call=[...visible].reverse().find(e=>e.kind==='tool_call'&&e.name?.endsWith('__executePlan'));
    const result=decode(execution?.payload?.result);const body=fastExecution?.payload?.execution||result.execution;const plan=fastExecution?.payload?.plan||call?.payload?.arguments?.plan;
    const diffSig=JSON.stringify({body,plan:plan?{created:plan.createIndividuals,relations:plan.assertRelations,closed:plan.closeStates}:null});
    if(renderCache.get('observer-diff')!==diffSig){
      const diffNode=$('observer-diff');
      const wasOpen=!!diffNode.querySelector('details')?.open;
      const prevPre=diffNode.querySelector('pre');
      const scrollTop=prevPre?prevPre.scrollTop:0;
      diffNode.replaceChildren();
      if(body){
        diffNode.append(el('p','',`事务 ${body.commitId??'—'} · ${body.success===true?'提交成功':'未成功'} · 新节点 ${body.createdNodes??'—'} · 新关系 ${body.createdRelations??'—'} · 证据 ${body.registeredEvidence??'—'}`));
        if(plan){const d=el('details');if(wasOpen)d.open=true;d.append(el('summary','','查看实际计划节点、关系及状态关闭'),el('pre','',pretty({created:plan.createIndividuals,relations:plan.assertRelations,closed:plan.closeStates})));diffNode.append(d);const pre=d.querySelector('pre');if(pre)pre.scrollTop=scrollTop;}
      }else diffNode.append(el('p','hx-caption','游标位置尚无 executePlan 返回；缺失值显示 —。历史结果可在业务回放查看。'));
      renderCache.set('observer-diff',diffSig);
    }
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
    const activateRules=lanes.decision?.activateRules||(status==='approved'?[...ruleChoices.querySelectorAll('input:checked:not(:disabled)')].map(n=>n.value):[]);
    if(status==='approved'&&!activateRules.length&&reason.includes('激活')){$('observer-review-status').textContent='意见提到激活，但未选择新增规则。请勾选规则，或修改为仅批准发布。';return;}
    posting=true;$('observer-confirm').disabled=$('observer-reject').disabled=true;
    try{await get(`/api/runs/${encodeURIComponent(selected)}/review`,{status,reviewer,reason,activateRules,proposalId:lanes.proposalId});$('observer-review-status').textContent='决定已封存；本轮运行进程正在处理发布、图谱计划与反馈。';await refresh();}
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
