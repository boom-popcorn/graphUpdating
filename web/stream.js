(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const tabs = [$('playback-tab'), $('stream-tab')];
  let active = false, paused = false, busy = false, lastVerdict = null, runId = null;
  let messageKey = '', windowKey = '', chartKey = '', dictionaryKey = '';
  let seenMessages = new Set();
  const number = value => typeof value === 'number' && Number.isFinite(value);
  const count = value => number(value) ? value.toLocaleString('zh-CN') : '—';
  const seconds = value => number(value) ? (value / 1000).toFixed(2) : '—';
  const time = value => {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? '—' : date.toLocaleTimeString('zh-CN', {hour12:false});
  };
  function text(id, value) { if ($(id).textContent !== String(value)) $(id).textContent = value; }
  function el(tag, className, content) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  function empty(container, value) { container.replaceChildren(el('p', 'stream-empty', value)); }
  function selectTab(stream) {
    active = stream;
    tabs.forEach((tab, index) => { const selected = index === Number(stream); tab.setAttribute('aria-selected', String(selected)); tab.tabIndex = selected ? 0 : -1; });
    $('playback-view').hidden = stream; $('stream-view').hidden = !stream;
    text('view-context', stream ? '流式运行观测' : '案例轮次 R-001');
    text('view-footer', stream ? '实时流式 · 只读展示实际运行记录 · 模拟消息与真实 Redis 链路以报告来源为准' : '业务回放 · 固定案例解释研判闭环 · 运行及校验结果来自本地演示服务');
    if (stream) {
      // Stop visual playback before moving away; the underlying run is unaffected.
      if ($('auto-button').textContent.includes('暂停')) $('auto-button').click();
      refresh();
    }
    history.replaceState(null, '', stream ? '#stream' : '#playback');
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectTab(index === 1));
    tab.addEventListener('keydown', event => {
      if (['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) {
        event.preventDefault();
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? 1 : 1 - index;
        selectTab(next === 1); tabs[next].focus();
      }
    });
  });
  $('stream-pause').addEventListener('click', () => {
    paused = !paused; text('stream-pause', paused ? '继续刷新' : '暂停刷新');
    if (!paused) refresh();
    else { text('stream-connection', '显示已暂停 · 后台继续运行'); $('stream-connection').dataset.status = 'paused'; }
  });
  $('stream-refresh').addEventListener('click', () => refresh(true));
  document.querySelectorAll('[data-stream-focus]').forEach(button => button.addEventListener('click', () => {
    const target = $(button.dataset.streamFocus);
    target.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block:'center'});
    target.classList.remove('stream-highlight'); void target.offsetWidth; target.classList.add('stream-highlight');
  }));

  function renderMessages(messages, session) {
    const key = JSON.stringify(messages);
    if (messageKey === key) return;
    messageKey = key;
    const container = $('stream-message-belt');
    if (!messages.length) {
      empty(container, session.historical ? '此历史报告未保存入口消息明细；可查看下方真实窗口指标。' : '等待消息。请在终端启动流式任务；页面本身不会生成数据。');
      return;
    }
    const fragment = document.createDocumentFragment();
    messages.slice(-16).reverse().forEach(message => {
      const node = el('article', 'message-card'); node.dataset.source = message.source;
      if (!session.historical && !seenMessages.has(message.id)) node.classList.add('new');
      const top = el('div', 'message-top');
      top.append(el('span','', {AIS:'AIS',Radar:'雷达',Text:'文本'}[message.source] || message.source), el('time','',time(message.timestamp)));
      node.append(top, el('strong','',message.subject), el('small','',message.id));
      node.title = `${message.id}\n事件时间 ${message.timestamp}\n到达时间 ${message.receivedAt}`;
      fragment.append(node);
    });
    seenMessages = new Set(messages.map(m => m.id));
    container.replaceChildren(fragment);
  }
  function renderWindows(activeWindows, recent) {
    const committed = recent.map(w => ({...w, status: w.status === 'COMMITTED' ? 'committed' : 'failed'}));
    const chosenActive = activeWindows.slice(-4);
    const windows = [...chosenActive, ...committed.slice(-(5 - chosenActive.length))].slice(0,5);
    const key = JSON.stringify(windows.map(w => ({...w, idleRemainingSeconds: undefined})));
    if (windowKey === key) return;
    windowKey = key;
    const container = $('stream-window-belt');
    if (!windows.length) { empty(container, '尚无窗口记录。第一批消息到达后将开始分箱。'); return; }
    const fragment = document.createDocumentFragment();
    windows.forEach(w => {
      const card = el('article','window-box'); card.dataset.state = w.status;
      const status = {collecting:'收集中',queued:'已封窗 · 排队',processing:'处理中',committed:'✓ 已提交',failed:'提交失败'}[w.status] || w.status;
      card.append(el('strong','',w.subject), el('span','window-state',status),
        el('div','window-time', `${time(w.start)} — ${time(w.end)}`), el('small','',`${count(w.messageCount)} 条消息`));
      if (w.watermark) card.append(el('small','',`水位线 ${time(w.watermark)}`));
      if (w.metricsMs) card.append(el('small','',`每窗最大 ${seconds(w.metricsMs.arrivalToCommitMax)} 秒`));
      fragment.append(card);
    });
    container.replaceChildren(fragment);
  }
  function renderChart(recent) {
    const key = JSON.stringify(recent.map(w => [w.roundId,w.metricsMs?.arrivalToCommitMax]));
    if (chartKey === key) return;
    chartKey = key;
    const samples = recent.filter(w => number(w.metricsMs?.arrivalToCommitMax));
    if (!samples.length) { empty($('stream-chart'), '窗口提交后绘制实测延迟。'); return; }
    const ns = 'http://www.w3.org/2000/svg';
    function svgNode(tag, attrs, content) {
      const node = document.createElementNS(ns,tag);
      Object.entries(attrs).forEach(([k,v]) => node.setAttribute(k,String(v)));
      if (content !== undefined) node.textContent = content;
      return node;
    }
    const svg = svgNode('svg',{viewBox:'0 0 680 190',role:'img','aria-label':'每窗最大提交延迟折线，红虚线为10秒参考线'});
    const max = Math.max(12, ...samples.map(w => w.metricsMs.arrivalToCommitMax / 1000)) * 1.08;
    const x = i => 44 + i * 610 / Math.max(1,samples.length - 1);
    const y = s => 158 - s / max * 135;
    [0,5,10].forEach(s => {
      svg.append(svgNode('line',{x1:44,y1:y(s),x2:654,y2:y(s),stroke:s===10?'#b3514a':'#e4ebe7','stroke-dasharray':s===10?'5 4':'none'}),
        svgNode('text',{x:34,y:y(s)+4,'text-anchor':'end',fill:s===10?'#a64b48':'#74807a','font-size':11},`${s}s`));
    });
    svg.append(svgNode('polyline',{points:samples.map((w,i) => `${x(i)},${y(w.metricsMs.arrivalToCommitMax/1000)}`).join(' '),fill:'none',stroke:'#23785a','stroke-width':2.2}));
    samples.forEach((w,i) => {
      const value = w.metricsMs.arrivalToCommitMax / 1000;
      const dot = svgNode('circle',{cx:x(i),cy:y(value),r:3.5,fill:value>10?'#ae594b':'#23785a'});
      dot.append(svgNode('title',{},`${w.subject} · ${time(w.end)} · 最大 ${value.toFixed(2)} 秒`)); svg.append(dot);
    });
    svg.append(svgNode('text',{x:44,y:180,fill:'#74807a','font-size':10},time(samples[0].end)),
      svgNode('text',{x:654,y:180,'text-anchor':'end',fill:'#74807a','font-size':10},time(samples.at(-1).end)));
    $('stream-chart').replaceChildren(svg);
  }
  function renderDictionary(dictionary, summary) {
    const key = JSON.stringify([dictionary,summary.deferredWindows,summary.backfilledWindows]);
    if (dictionaryKey === key) return;
    dictionaryKey = key;
    text('stream-ontology-version', dictionary.version ? `版本 ${dictionary.version}` : '版本未记录');
    text('stream-ontology-state', dictionary.busy ? '新概念正在后台校验 · 主流程使用已发布版本' : '后台空闲 · 主流程使用已发布版本');
    const history = dictionary.history || [];
    const box = $('stream-ontology-history'); box.replaceChildren();
    if (!history.length) box.append(el('p','',dictionary.busy ? '当前任务完成后显示真实耗时。' : '暂无后台演化任务记录；固定文本模式已预声明。'));
    history.slice(-5).reverse().forEach(task => {
      const row = el('div','dictionary-task');
      row.append(el('span','', `${{published:'已发布',failed:'失败',rejected:'已拒绝'}[task.status] || task.status}${task.validation?.ontologyVersion ? ' · '+task.validation.ontologyVersion : ''}`),el('span','',`${seconds(task.durationMs)} 秒`));
      box.append(row);
    });
    text('stream-ontology-proof', `已完成回补 ${count(summary.backfilledWindows)} 轮 · 待回补 ${count(summary.deferredWindows)} 轮。后台耗时单独记录；首次入图与派生完成分别计量。`);
  }
  function render(data) {
    const s = data.summary || {}, session = data.session || {}, status = session.status;
    if (session.runId && runId !== session.runId) {
      runId = session.runId; seenMessages = new Set(); messageKey = windowKey = chartKey = dictionaryKey = ''; lastVerdict = null;
    }
    const labels = {running:'正在运行 · 每秒刷新',stale:'状态中断 · 数据已停止更新',completed:'已完成 · 历史结果',archived:'历史报告 · 非实时',stopped:'已停止 · 存在未完成消息',failed:'任务失败',empty:'尚无流式数据'};
    text('stream-connection', paused ? '显示已暂停 · 后台继续运行' : labels[status] || status);
    $('stream-connection').dataset.status = paused ? 'paused' : status;
    let verdict = '等待数据', tone = 'pending', detail = '运行结束并排空后形成结论';
    if (status === 'running') { verdict = '运行中'; detail = '当前 P95 仅为暂时统计'; }
    else if (status === 'stale') { verdict = '状态待核实'; detail = '不能据此判定最终达标'; }
    else if (Object.keys(s).length) {
      const pass = s.targetMet === true && number(s.p95ArrivalToCommitMs) && s.p95ArrivalToCommitMs <= 10000;
      verdict = pass ? '✓ 达标' : '未达标'; tone = pass ? 'pass' : 'fail';
      detail = pass ? '完整汇总 · 首次提交 P95 ≤ 10 秒' : '检查延迟、失败、拒绝与在途消息';
      if (status === 'failed' || status === 'stopped') { verdict = status === 'failed' ? '任务失败' : '尚未排空'; tone = 'fail'; }
    }
    text('stream-verdict',verdict); text('stream-verdict-note',detail); $('stream-acceptance').dataset.verdict = tone;
    if (lastVerdict !== null && lastVerdict !== verdict) { $('stream-acceptance').classList.remove('flash'); void $('stream-acceptance').offsetWidth; $('stream-acceptance').classList.add('flash'); }
    lastVerdict = verdict;
    text('stream-received',count(s.received)); text('stream-committed',count(s.committedWindows));
    text('stream-rejected',`拒绝 ${count(s.rejected)} · 失败 ${count(s.failedWindows)}`);
    text('stream-pending',`在途消息 ${count(s.pendingMessages)}`);
    text('stream-p95',number(s.p95ArrivalToCommitMs) ? `${seconds(s.p95ArrivalToCommitMs)} 秒` : '—');
    text('stream-p95-large',seconds(s.p95ArrivalToCommitMs));
    text('stream-derivations',s.semanticDerivationComplete === true ? '已完成' : s.semanticDerivationComplete === false ? '待完成' : '未记录');
    text('stream-backfills',`待回补 ${count(s.deferredWindows)} · 失败 ${count(s.failedBackfills)}`);
    const cfg = data.configuration || {};
    text('stream-window-config', number(cfg.windowSeconds) ? `${cfg.windowSeconds} 秒窗口${number(cfg.slideSeconds) ? ' · '+cfg.slideSeconds+' 秒步长' : ''}${number(cfg.latenessSeconds) ? ' · '+cfg.latenessSeconds+' 秒宽限' : ''}` : status === 'empty' ? '等待窗口配置' : '历史报告未提供实时窗口配置');
    text('stream-message-count',`${session.historical ? '历史到达记录' : '入口最近记录'} · 最近 ${Math.min(16,(data.recentMessages || []).length)} 条`);
    let note = status === 'empty' ? '尚未找到流式报告。请按操作指南配置 MARITIME_STREAM_OUTPUT，并在另一终端启动流式任务。'
      : session.historical ? '当前展示已落盘的历史结果，消息和窗口不会继续增长。启动新任务并绑定其输出目录后，可观察实时变化。'
      : status === 'stale' ? '运行状态超过 5 秒未更新。请检查流式终端；图中保留最近一次真实数据。'
      : '正在观察真实流式入口与图谱提交。页面不启动任务，消息和指标来自当前绑定目录。';
    const transport = {'paced-in-process':'实时模拟消息（非真实船舶设备）','redis-streams':'Redis Streams 消费链路'}[s.transport];
    if (transport) note += ` 数据来源：${transport}。`;
    if (session.warnings?.length) note += ' ' + session.warnings.join('；');
    text('stream-notice',note); $('stream-notice').dataset.tone = ['empty','stale','failed','stopped'].includes(status) ? 'warning' : 'neutral';
    text('stream-source-path', `报告目录：${session.outputDir || '—'}；状态更新：${session.updatedAt ? new Date(session.updatedAt).toLocaleString('zh-CN') : '旧报告未记录'}`);
    if (s.note) text('stream-metric-note',s.note);
    renderMessages(data.recentMessages || [],session);
    renderWindows(data.activeWindows || [],data.recentWindows || []);
    renderChart(data.recentWindows || []);
    renderDictionary(data.ontology || {},s);
  }
  async function refresh(manual = false) {
    if (!active || busy || paused && !manual) return;
    busy = true;
    try {
      const response = await fetch('/api/stream-metrics',{cache:'no-store',signal:AbortSignal.timeout(5000)});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      render(await response.json());
    } catch (error) {
      text('stream-connection','连接失败 · 保留上次数据'); $('stream-connection').dataset.status = 'error';
      text('stream-notice',`无法刷新流式状态：${error.message}。检查本地演示服务是否运行。`);
      $('stream-notice').dataset.tone = 'warning';
    } finally { busy = false; }
  }
  window.setInterval(() => { if (!document.hidden) refresh(); },1000);
  selectTab(location.hash === '#stream');
})();
