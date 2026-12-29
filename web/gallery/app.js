const el=id=>document.getElementById(id);
const node=(t,v,c)=>{const e=document.createElement(t);e.textContent=String(v??'');if(c)e.className=c;return e;};
const descriptions={'stale-worker':'A worker loses authority. Wrong owner and obsolete token are rejected, followed by the current owner publishing and a repeated acknowledgment.', 'competing-claims':'Two actual calls overlap. One legal claim succeeds, the other fails; no winner or scheduler probability is inferred.', 'independent-jobs':'Independent jobs complete. The verified witness is one legal order of actual recorded receipts.'};
let data,active,selected=0,mode='witness';
function fact(c,key,value){const r=node('div','','fact');r.append(node('strong',key),node('span',value));c.append(r);}
function updateDigest(){el('digest').textContent='SHA-256 '+active[el('receipt').value].sha256;}
function inspect(){
 const steps=active.proof.data.explanation.steps,r=steps.find(x=>x.operation_index===selected)||steps[0],d=el('detail');d.replaceChildren();
 if(!r)return;
 for(const b of el('timeline').querySelectorAll('button'))b.setAttribute('aria-pressed',String(Number(b.dataset.index)===selected));
 el('selection').textContent='Operation '+(r.operation_index+1)+' · '+r.command.action+' · '+r.outcome;
 fact(d,'Recorded command',JSON.stringify(r.command));fact(d,'Native guard reason',r.reason||'none');
 fact(d,'Captured interval', (r.start_offset_ns/1e6).toFixed(3)+'–'+(r.end_offset_ns/1e6).toFixed(3)+' ms');
 fact(d,'Must follow recorded completions',r.must_follow.map(i=>String(i+1)).join(', ')||'none');
 el('before').textContent=JSON.stringify(r.before,null,2);el('after').textContent=JSON.stringify(r.after,null,2);
}
function render(){
 const steps=active.proof.data.explanation.steps,rows=mode==='capture'?[...steps].sort((a,b)=>a.operation_index-b.operation_index):steps;
 el('witness').setAttribute('aria-pressed',String(mode==='witness'));el('capture').setAttribute('aria-pressed',String(mode==='capture'));
 el('desc').textContent=descriptions[active.key];el('cert').textContent=active.proof.data.tlc_certified&&active.replay.data.trace_replayed?'Verified + replayed':'Unavailable';
 el('count').textContent=rows.length+' completed operations · one legal witness';
 el('final').textContent=JSON.stringify(active.history.data.final,null,2);el('plan').textContent=JSON.stringify(active.proof.data.plan_verification,null,2);
 const timeline=el('timeline');timeline.replaceChildren();const duration=Math.max(1,...steps.map(r=>r.end_offset_ns));
 for(const r of rows){
  const b=node('button','','operation '+r.outcome);b.type='button';b.dataset.index=r.operation_index;b.setAttribute('aria-pressed',String(r.operation_index===selected));
  const bar=node('span','','interval'),line=node('b','');line.style.left=(100*r.start_offset_ns/duration)+'%';line.style.width=(100*(r.end_offset_ns-r.start_offset_ns)/duration)+'%';bar.append(line);
  b.append(node('span','Op '+(r.operation_index+1)),node('span',r.command.action+' · '+r.command.job+(r.command.worker?' · '+r.command.worker:''),'name'),node('span',r.outcome+(r.reason?' / '+r.reason:''),'outcome'),bar);b.onclick=()=>{selected=r.operation_index;inspect();};timeline.append(b);
 }
 inspect();updateDigest();
}
async function start(){try{const r=await fetch('./evidence.json');if(!r.ok)throw new Error('Native evidence unavailable');data=await r.json();document.body.dataset.revision=data.revision;el('revision').textContent='Source '+data.revision.slice(0,12);
 for(const c of data.cases){const o=node('option',c.key.replaceAll('-',' '));o.value=c.key;el('scenario').append(o);}
 const choose=()=>{active=data.cases.find(c=>c.key===el('scenario').value);selected=active.proof.data.serial_order[0];render();};
 el('scenario').onchange=choose;el('witness').onclick=()=>{mode='witness';render();};el('capture').onclick=()=>{mode='capture';render();};el('receipt').onchange=updateDigest;
 el('download').onclick=()=>{const key=el('receipt').value,u=URL.createObjectURL(new Blob([active[key].raw],{type:'application/json'}));const a=node('a','');a.href=u;a.download=active.key+'-'+key+'.json';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000);};
 choose();
 }catch(e){el('cert').textContent='Unavailable';el('cert').classList.add('error');el('desc').textContent=e.message;}}
start();
