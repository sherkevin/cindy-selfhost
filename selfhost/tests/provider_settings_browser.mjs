/** Real Chromium acceptance for D03-02 first-version BYOK provider settings. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
const here=path.dirname(new URL(import.meta.url).pathname), repo=path.resolve(here,'..','..');
const tmp=path.resolve(process.env.CINDY_TEST_TMP||path.join(repo,'..','..','..','tmp'));
const python=process.env.CINDY_MODEL_UI_PYTHON||'/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python';
const node=process.execPath, launcher=path.join(repo,'selfhost/deploy/preview-release.py');
const chrome=process.env.CINDY_CHROME||'/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/task-ui-build/dl/chrome-headless-shell-linux64/chrome-headless-shell';
const playwright=process.env.CINDY_PLAYWRIGHT||'/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/worktrees/task-ui/node_modules/playwright-core/index.mjs';
const output=process.env.CINDY_PROVIDER_OUTPUT||path.join(tmp,'provider-settings-receipt.json');
const screenshot=process.env.CINDY_PROVIDER_SCREENSHOT||path.join(tmp,'provider-settings.png');
if(!fs.existsSync(chrome)||!fs.existsSync(playwright)) throw new Error('browser dependency missing');
const home=fs.mkdtempSync(path.join(tmp,'provider-ui-'));
function port(){return new Promise((resolve,reject)=>{const s=net.createServer();s.on('error',reject);s.listen(0,'127.0.0.1',()=>{const p=s.address().port;s.close(()=>resolve(p))})})}
function run(args){const r=spawnSync(python,[launcher,...args],{cwd:repo,env:process.env,encoding:'utf8',timeout:180000,maxBuffer:8*1024*1024});if(r.status!==0)throw new Error(`preview ${args[0]} failed: ${String(r.stderr||r.stdout).slice(-1000)}`);try{return JSON.parse(r.stdout.trim())}catch{throw new Error(`preview ${args[0]} did not return JSON`)}}
const receipt={schemaVersion:1,result:'FAIL',observedDate:'2026-12-03',normalProductStart:true,steps:{}};let browser;
try{
 const p=await port(),u=await port();
 run(['init','--data-dir',home,'--name','Synthetic Provider Owner','--port',String(p),'--ui-port',String(u),'--python',python,'--node',node,'--json']);
 const started=run(['start','--data-dir',home,'--python',python,'--node',node,'--json']);
 assert.equal(started.ok,true);receipt.steps.start=true;
 const code=fs.readFileSync(started.ui.pairingCodeFile,'utf8').trim();
 const {chromium}=await import('file://'+playwright);browser=await chromium.launch({executablePath:chrome,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 const page=await browser.newPage({viewport:{width:1280,height:900}});
 await page.goto(started.ui.url+'/',{waitUntil:'domcontentloaded',timeout:30000});
 await page.locator('[data-testid=pairing-code]').fill(code);
 const login=page.waitForResponse(r=>r.url().endsWith('/api/login'));await page.locator('#loginButton').click();assert.equal((await login).status(),200);receipt.steps.login=true;
 const link=page.locator('[data-testid=providers-link]');await link.waitFor({state:'visible',timeout:30000});assert.equal(await link.getAttribute('href'),'/providers');receipt.steps.entryLink=true;
 await Promise.all([page.waitForURL('**/providers',{timeout:30000}),link.click()]);
 await page.locator('#save').waitFor({state:'visible',timeout:60000});
 const save=async(name,base,model,credential='')=>{await page.locator('[data-testid=provider-name]').fill(name);await page.locator('[data-testid=provider-base-url]').fill(base);await page.locator('[data-testid=provider-model]').fill(model);await page.locator('[data-testid=provider-key]').fill(credential);await page.locator('#save').click();await page.waitForFunction(n=>document.querySelector('#providers')?.textContent?.includes(n),name,{timeout:30000});const row=page.locator('[data-testid=provider-row]').filter({hasText:name}).first();return {id:await row.getAttribute('data-id'),row}};
 const a=await save('Synthetic DeepSeek A','http://127.0.0.1:3425','tencent-cloud/deepseek-v4.1-flash-1017[1m]');receipt.steps.saveA=true;
 await page.locator('#test').click();await page.locator('[data-testid=provider-result]').waitFor({state:'visible',timeout:120000});let result=await page.locator('[data-testid=provider-result]').innerText();assert.match(result,/tencent-cloud\/deepseek-v4\.1-flash-1017\[1m\]/);assert.match(result,/PROVIDER_OK/);receipt.a={id:a.id,result};
 const b=await save('Synthetic DeepSeek B','http://127.0.0.1:3425','tencent-cloud/deepseek-v4.1-flash-1017');receipt.steps.saveB=true;
 await page.locator('#test').click();await page.waitForFunction(()=>document.querySelector('[data-testid=provider-result]')?.textContent?.includes('tencent-cloud/deepseek-v4.1-flash-1017')&&!document.querySelector('[data-testid=provider-result]')?.textContent?.includes('[1m]'),null,{timeout:120000});result=await page.locator('[data-testid=provider-result]').innerText();receipt.b={id:b.id,result};
 await page.reload({waitUntil:'domcontentloaded'});await page.locator('[data-testid=provider-row]').first().waitFor({state:'visible',timeout:60000});assert.match(await page.locator('#active').innerText(),new RegExp(b.id));receipt.steps.reopen=true;
 // Invalid configuration (non-loopback http) must be rejected and must not be saved.
 await page.locator('[data-testid=provider-name]').fill('Synthetic Invalid Base');
 await page.locator('[data-testid=provider-base-url]').fill('http://example.invalid');
 await page.locator('[data-testid=provider-model]').fill('tencent-cloud/deepseek-v4.1-flash-1017');
 await page.locator('#save').click();
 await page.waitForFunction(()=>document.querySelector('#formError')?.textContent?.includes('BASE_URL_INVALID'),null,{timeout:20000});
 receipt.configError = await page.locator('#formError').innerText();
 assert.ok(receipt.configError.includes('BASE_URL_INVALID'));
 const envError = await page.evaluate(async () => {
   const response = await fetch('/api/providers/save', { method: 'POST', headers: { 'content-type': 'application/json' },
     body: JSON.stringify({ name: 'Invalid Credential Env', baseUrl: 'http://127.0.0.1:3425',
       model: 'tencent-cloud/deepseek-v4.1-flash-1017', credentialEnv: 'CUSTOM_PROVIDER_KEY' }) });
   const payload = await response.json(); return { status: response.status, code: payload?.error?.code };
 });
 assert.equal(envError.code, 'CREDENTIAL_ENV_INVALID'); assert.equal(envError.status, 400);
 receipt.credentialEnvError = envError;
 const bad='synthetic-provider-key-must-not-leak-031';
 const c=await save('Synthetic Bad Endpoint','http://127.0.0.1:1','tencent-cloud/deepseek-v4.1-flash-1017',bad);
 await page.locator('#test').click();await page.waitForFunction(()=>Boolean(document.querySelector('#error')?.textContent),null,{timeout:120000});const error=await page.locator('#error').innerText();assert.ok(error.length>0);assert.ok(!(await page.content()).includes(bad));receipt.steps.failure=true;receipt.failure={id:c.id,error};
 const bRow=page.locator(`[data-testid=provider-row][data-id="${b.id}"]`);await bRow.locator('[data-testid=provider-activate]').click();await page.waitForFunction(id=>document.querySelector('#active')?.textContent?.includes(id),b.id,{timeout:30000});await page.locator('#test').click();await page.locator('[data-testid=provider-result]').waitFor({state:'visible',timeout:120000});result=await page.locator('[data-testid=provider-result]').innerText();assert.match(result,/tencent-cloud\/deepseek-v4\.1-flash-1017/);assert.ok(!result.includes('[1m]'));receipt.steps.recover=true;receipt.recover={id:b.id,modelAsserted:true,result};
 await page.screenshot({path:screenshot,fullPage:true});receipt.screenshot=screenshot;
 // Real process restart, not only page reload: stop/start the normal preview and
 // re-pair a fresh page, then verify B remains active and still executes B.
 run(['stop','--data-dir',home,'--json']);
 const restarted=run(['start','--data-dir',home,'--python',python,'--node',node,'--json']);
 assert.equal(restarted.ok,true);const code2=fs.readFileSync(restarted.ui.pairingCodeFile,'utf8').trim();
 const page2=await browser.newPage({viewport:{width:1280,height:900}});
 await page2.goto(restarted.ui.url+'/',{waitUntil:'domcontentloaded',timeout:30000});await page2.locator('[data-testid=pairing-code]').fill(code2);
 const login2=page2.waitForResponse(r=>r.url().endsWith('/api/login'));await page2.locator('#loginButton').click();assert.equal((await login2).status(),200);
 const link2=page2.locator('[data-testid=providers-link]');await link2.waitFor({state:'visible',timeout:30000});await link2.click();await page2.locator('[data-testid=provider-row]').first().waitFor({state:'visible',timeout:60000});
 assert.match(await page2.locator('#active').innerText(),new RegExp(b.id));
 await page2.locator('#test').click();await page2.locator('[data-testid=provider-result]').waitFor({state:'visible',timeout:120000});const restartResult=await page2.locator('[data-testid=provider-result]').innerText();assert.match(restartResult,/tencent-cloud\/deepseek-v4\.1-flash-1017/);assert.ok(!restartResult.includes('[1m]'));
 receipt.steps.processRestart=true;receipt.restart={id:b.id,active:true,modelAsserted:true,result:restartResult,ui:restarted.ui.url};
 const restartShot=path.join(tmp,'provider-settings-restart.png');await page2.screenshot({path:restartShot,fullPage:true});receipt.restartScreenshot=restartShot;
 const files=[];for(const f of fs.readdirSync(path.join(home,'runner','provider-profiles'),{recursive:true}))if(String(f).endsWith('.json'))files.push(fs.readFileSync(path.join(home,'runner','provider-profiles',String(f)),'utf8'));
 assert.ok(!files.join('\n').includes(bad),'raw key must not be persisted');
 receipt.keyPersisted=false;receipt.result='PASS';
}catch(e){receipt.error=String(e?.message||e).slice(0,500);throw e}finally{try{await browser?.close()}catch{};try{spawnSync(python,[launcher,'stop','--data-dir',home,'--json'],{cwd:repo,env:process.env,timeout:60000})}catch{};fs.writeFileSync(output,JSON.stringify(receipt,null,2)+'\n',{mode:0o600});}
console.log(JSON.stringify({ok:receipt.result==='PASS',output,screenshot,idA:receipt.a?.id,idB:receipt.b?.id,error:receipt.failure?.error}));
