const $ = id => document.getElementById(id);
let selected = null;
async function api(url, body) {
  const response = await fetch(url, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || response.statusText);
  return value;
}
function show(record) {
  selected = record;
  $('detail').hidden = false;
  $('title').textContent = record.id;
  $('status').textContent = `${record.status} · ${record.provider} · 复审：${record.reviewStatus}`;
  for (const key of ['attempts','impact','reviews']) $(key).textContent = JSON.stringify(record[key] || [], null, 2);
  const document = record.document || record.attempts.at(-1)?.document;
  $('document').value = JSON.stringify(document, null, 2);
  $('diff').textContent = JSON.stringify(document?.operators || [], null, 2);
  documentButtons(record);
}
function documentButtons(record) {
  document.querySelectorAll('[data-review]').forEach(button => button.disabled = !['PENDING_REVIEW','NEEDS_HUMAN'].includes(record.status));
}
async function refresh() {
  const value = await api('/api/evolution');
  $('version').textContent = `已发布版本：${value.ontologyVersion}`;
  $('operators').textContent = JSON.stringify(value.operators, null, 2);
  $('queue').replaceChildren();
  if (!value.proposals.length) $('queue').textContent = '暂无提案，选择上方案例开始。';
  for (const record of value.proposals) {
    const button = document.createElement('button');
    button.textContent = `${record.id.slice(0,11)} · ${record.status}`;
    button.onclick = () => show(record);
    $('queue').append(button);
    if (selected?.id === record.id) show(record);
  }
}
async function work(task) {
  $('message').textContent = '正在处理，请等待校验完成…';
  $('generate').disabled = true;
  try { await task(); $('message').textContent = '操作完成。'; }
  catch(error) { $('message').textContent = error.message; }
  finally { $('generate').disabled = false; }
}
$('generate').onclick = () => work(async () => {
  const value = await api('/api/evolution/propose', {scenario:$('scenario').value, provider:$('provider').value,
    conflict:$('conflict').checked, deltaSemantics:JSON.parse($('delta').value)});
  show(value); await refresh();
});
$('refresh').onclick = () => work(refresh);
document.querySelectorAll('[data-review]').forEach(button => button.onclick = () => work(async () => {
  const status = button.dataset.review;
  if (status === 'approved' && JSON.stringify(JSON.parse($('document').value)) !== JSON.stringify(selected.document))
    throw new Error('候选已编辑，请先“保存修改并重验”，再确认发布。');
  const value = await api('/api/evolution/review', {id:selected.id, status, reviewer:$('reviewer').value,
    reason:$('reason').value, ...(status === 'modified' ? {document:JSON.parse($('document').value)} : {})});
  show(value); await refresh();
}));
work(refresh);
