// Browser acceptance for the original Web group attachment journey.
// Prerequisites: a running original-Web launcher with media configured and a
// storageState signed in to a member who can read GROUP_ID. The script drops a
// synthetic PNG, PDF and text into the original composer, sends them, checks the
// message attachment surface, opens the image and text previews, and writes JSON.
// Environment: HOST_ORIGIN, STORAGE_STATE, GROUP_ID, OUT, CHROME_BIN, WT.
import fs from 'node:fs';
import path from 'node:path';
const HOST=process.env.HOST_ORIGIN, STATE=process.env.STORAGE_STATE, GROUP=process.env.GROUP_ID,
  OUT=process.env.OUT, CHROME=process.env.CHROME_BIN, WT=process.env.WT;
if(!HOST||!STATE||!GROUP||!OUT||!CHROME||!WT) throw new Error('missing environment');
fs.mkdirSync(OUT,{recursive:true});
const {chromium}=await import('file://'+path.join(WT,'node_modules/playwright-core/index.mjs'));
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ctx=await browser.newContext({viewport:{width:1400,height:900},storageState:STATE}); const page=await ctx.newPage();
const evidence={startedAt:new Date().toISOString(),files:{}};
try{
  await page.goto(HOST+'/#/bots/groups/'+GROUP,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(5000);
  for(const text of ['我知道了','开始使用','Got it']){const b=page.getByRole('button',{name:text}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});}
  await page.waitForTimeout(800);
  const png='iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAK0lEQVR4nO3NQQEAAATAQATRP5QwSvC7BdjldMdn9XoHAAAAAAAAAAAAhy3SgAFYpLG4gwAAAABJRU5ErkJggg==';
  const pdf=Buffer.from('%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n','utf8').toString('base64');
  const txt=Buffer.from('S10 synthetic text attachment browser\n','utf8').toString('base64');
  const files={'s10-browser.png':png,'s10-browser.pdf':pdf,'s10-browser.txt':txt};
  await page.evaluate(async ({files})=>{
    const bytes=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
    const dt=new DataTransfer(); const types={'s10-browser.png':'image/png','s10-browser.pdf':'application/pdf','s10-browser.txt':'text/plain'};
    for(const [name,b64] of Object.entries(files)) dt.items.add(new File([bytes(b64)],name,{type:types[name]}));
    const target=document.querySelector('[data-testid=bot-group-timeline]')?.closest('main')||document.body;
    for(const type of ['dragenter','dragover','drop']) target.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer:dt}));
  },{files});
  await page.waitForTimeout(3500);
  const tray=await page.locator('body').innerText();
  evidence.files.tray=Object.keys(files).filter((name)=>tray.includes(name));
  await page.fill('textarea','S10 browser attachment journey');
  const send=page.getByRole('button',{name:/发送/}).last(); if(await send.count()) await send.click(); else await page.keyboard.press('Enter');
  await page.waitForTimeout(6500);
  evidence.sent=(await page.locator('body').innerText()).includes('S10 browser attachment journey');
  evidence.attachmentSurface=await page.locator('[data-testid=bot-group-message-attachments]').count();
  evidence.image=await page.evaluate(()=>{const img=document.querySelector('[data-testid=bot-group-message-attachments] img'); return img?{src:img.getAttribute('src'),naturalWidth:img.naturalWidth,naturalHeight:img.naturalHeight}:null;});
  if(evidence.image){await page.locator('[data-testid=bot-group-message-attachments] img').last().click(); await page.waitForTimeout(1200); evidence.imagePreview=(await page.locator('body').innerText()).includes('s10-browser.png'); await page.screenshot({path:path.join(OUT,'media-image-preview.png'),fullPage:true}); await page.keyboard.press('Escape').catch(()=>{});}
  const chip=page.getByRole('button',{name:'s10-browser.txt'}).last();
  if(await chip.count()){await chip.click(); await page.waitForTimeout(1500); evidence.textPreview=(await page.locator('body').innerText()).includes('S10 synthetic text attachment browser'); await page.screenshot({path:path.join(OUT,'media-text-preview.png'),fullPage:true});}
  evidence.screenshot=path.join(OUT,'media-message.png'); await page.screenshot({path:evidence.screenshot,fullPage:true});
  evidence.passed=Boolean(evidence.sent&&evidence.attachmentSurface&&evidence.image?.naturalWidth>0&&evidence.textPreview);
}catch(error){evidence.error=String(error); try{evidence.body=(await page.locator('body').innerText()).slice(0,2000);}catch{} evidence.passed=false;}
finally{evidence.finishedAt=new Date().toISOString(); fs.writeFileSync(path.join(OUT,'task-media-browser.json'),JSON.stringify(evidence,null,2)); console.log(JSON.stringify(evidence).slice(0,2000)); await browser.close();}
if(!evidence.passed) process.exitCode=1;
