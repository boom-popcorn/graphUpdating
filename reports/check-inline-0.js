
(() => {
 const button=document.getElementById('run-button');
 button.addEventListener('click',async()=>{
  if(!confirm('将真实调用 DeepSeek 并产生 token 费用。候选提案通过校验后等待人工审核。是否启动？'))return;
  button.disabled=true;
  try{
   const response=await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({caseId:'narrative',confirmedCost:true})});
   const value=await response.json(); if(!response.ok)throw new Error(value.error);
   document.getElementById('run-message').textContent='运行已启动：'+value.runId;
   window.dispatchEvent(new CustomEvent('run-started',{detail:value}));
  }catch(error){document.getElementById('run-message').textContent=error.message;button.disabled=false;}
 });
 window.addEventListener('business-result',e=>{
  const r=e.detail.report;
  document.getElementById('actual-business').textContent=JSON.stringify({
   runId:e.detail.runId,status:r.status,ontologyVersion:r.ontologyVersion,
   published:r.published,proposal:r.evolutionProposal,plan:r.updatePlan,
   validation:r.planValidation,execution:r.executionResult,graph:e.detail.graph
  },null,2);
 });
})();
