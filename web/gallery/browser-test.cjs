const fs=require('node:fs/promises'),assert=require('node:assert/strict'),http=require('node:http'),path=require('node:path'),crypto=require('node:crypto');
const {chromium}=require('playwright');
async function main(){
 let base=process.argv[2],server;const revision=process.argv[3];
 if(!base.startsWith('https://')){
  const root=path.resolve(base),types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.json':'application/json'},files={'/':'index.html','/index.html':'index.html','/app.js':'app.js','/style.css':'style.css','/evidence.json':'evidence.json'};
  server=http.createServer(async(req,res)=>{const name=files[new URL(req.url,'http://localhost').pathname];if(!name){res.writeHead(404).end();return;}try{const b=await fs.readFile(path.join(root,name));res.writeHead(200,{'content-type':types[path.extname(name)]});res.end(b);}catch{res.writeHead(404).end();}});
  await new Promise(r=>server.listen(0,'127.0.0.1',r));base='http://127.0.0.1:'+server.address().port+'/';
 }
 const browser=await chromium.launch({headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1280,height:720},acceptDownloads:true}),errors=[],requests=[];
  page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>requests.push(r.url()));
  await page.goto(base);await page.waitForFunction(v=>document.body.dataset.revision===v,revision,{timeout:45000});
  const get=id=>page.locator('#'+id);
  await page.waitForFunction(()=>document.getElementById('cert').innerText==='Verified + replayed');
  assert.equal(await get('timeline').locator('button').count(),8);
  await page.locator('[data-index="3"]').click();assert.match(await get('detail').innerText(),/Native guard reason[\s\S]*owner/);assert.equal(await get('before').innerText(),await get('after').innerText());
  await page.locator('[data-index="4"]').click();assert.match(await get('detail').innerText(),/Native guard reason[\s\S]*token/);
  await page.locator('[data-index="7"]').click();assert.match(await get('selection').innerText(),/applied-no-change/);assert.equal(await get('before').innerText(),await get('after').innerText());
  await get('capture').click();assert.equal(await get('capture').getAttribute('aria-pressed'),'true');await get('witness').click();
  await get('receipt').selectOption('trace');const value=await get('digest').innerText(),event=page.waitForEvent('download');await get('download').click();const bytes=await fs.readFile(await (await event).path());assert.equal(value,'SHA-256 '+crypto.createHash('sha256').update(bytes).digest('hex'));
  await get('scenario').selectOption('competing-claims');assert.equal(await get('timeline').locator('.rejected').count(),1);
  await get('scenario').selectOption('independent-jobs');assert.equal(await get('timeline').locator('.rejected').count(),0);
  await page.setViewportSize({width:390,height:844});await page.waitForFunction(()=>document.documentElement.scrollWidth<=innerWidth);
  assert.deepEqual(errors,[]);assert.ok(requests.every(url=>url.startsWith(base)||url.startsWith('blob:')));
  console.log('Actual bounded TLC-certified/replayed fixtures: stale wrong-owner/token, no-change retry, competing and independent jobs, exact trace hash, mobile verified.');
 }finally{await browser.close();if(server)await new Promise(r=>server.close(r));}
}
main().catch(e=>{console.error(e);process.exit(1);});
