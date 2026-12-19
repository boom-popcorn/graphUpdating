const {readFileSync}=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes={},listeners={};
class Element {
  constructor(){this.children=[];this.handlers={};this.attributes={};this.value='0';this.textContent='';}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  setAttribute(k,v){this.attributes[k]=v;}
  addEventListener(k,f){this.handlers[k]=f;}
  click(){this.handlers.click?.();}
}
const node=id=>nodes[id]??=new Element();
vm.runInNewContext(readFileSync('web/playback.js','utf8'),{document:{getElementById:node,createElement:()=>new Element(),createElementNS:()=>new Element(),addEventListener(){}},window:{addEventListener:(name,fn)=>listeners[name]=fn},setInterval:()=>1,clearInterval(){}});
const send=(kind,detail)=>listeners[kind]({detail});
assert.equal(node('pb-steps').children.length,0);
const directory='reports/hermes-stage3/20261219-190002/';
const events=readFileSync(directory+'events.jsonl','utf8').trim().split(String.fromCharCode(10)).map(JSON.parse);
const normalized=JSON.parse(readFileSync(directory+'normalized_input.json','utf8'));
send('playback-events',{runId:'actual-run',events});
assert(node('pb-steps').children.length>10);
send('business-result',{runId:'actual-run',report:{status:'COMMITTED',published:true,deltaSemantics:normalized,executionResult:{success:true}},graph:{}});
assert.equal(node('pb-title').textContent,'本轮业务快照');
assert.equal(node('pb-evidence').children.length,normalized.evidence.length);
assert.equal(node('pb-map').children[0].attributes.role,'img');
assert.equal(node('pb-agents').children.length,6);
node('pb-filter-trajectory').click();assert.equal(node('pb-evidence').children.length,6);
node('pb-filter-text').click();assert.equal(node('pb-evidence').children.length,5);
node('pb-filter-all').click();
node('pb-steps').children[0].click();
assert.equal(node('pb-title').textContent,'开始运行');
assert.equal(node('pb-evidence-count').textContent,'0 条');
assert.equal(node('pb-version').textContent,'—');
assert.equal(node('pb-metrics').children[0].children[1].textContent,'—');
assert(node('pb-detail').children.length>=2);
node('pb-next').click();assert.equal(node('pb-cursor').value,'1');
node('auto-button').click();assert.equal(node('auto-button').textContent,'暂停播放');
node('auto-button').click();assert.equal(node('auto-button').textContent,'自动播放');
send('playback-events',{runId:'different-run',events:[]});
assert.equal(node('pb-steps').children.length,0);assert.equal(node('pb-evidence').children.length,0);
assert.equal(node('actual-business').textContent,'等待本轮运行产物');
send('business-result',{runId:'different-run',report:{deltaSemantics:{evidence:[{id:'new-evidence',subject:'other-vessel',timestamp:'2026-12-20'}]}}});
assert.equal(node('pb-evidence').children.length,1);assert.equal(node('pb-evidence').children[0].children[1].children[0].textContent,'new-evidence');
console.log('PASS: real-event playback, dynamic evidence, controls, and run isolation');
