// D07-03 original Web acceptance: thread unread/read state, pinyin member search,
// reactions, and a same-loopback clickable link. Environment: START_JSON,
// OWNER_STATE, SECOND_STATE, OUT, ROOM_ID, LINK_URL, CINDY_WORKTREE, CHROME_BIN.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const WT=process.env.CINDY_WORKTREE, CHROME=process.env.CHROME_BIN;
if(!WT||!CHROME) throw new Error('CINDY_WORKTREE and CHROME_BIN required');
const start=JSON.parse(fs.readFileSync(process.env.START_JSON,'utf8'));
const room=process.env.ROOM_ID||start.room.roomId;
const rootText=process.env.TOPIC_ROOT_TEXT||'Topic alpha root';
const linkHost=new URL(process.env.LINK_URL).host;
const out={startedAt:new Date().toISOString(),room};
const {chromium}=await import(pathToFileURL(path.join(WT,'node_modules/playwright-core/index.mjs')).href);
const browser=await chromium.launch({executablePath:CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
const ready=async page=>{await page.goto(start.urls.room,{waitUntil:'domcontentloaded'}); await page.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=page.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await page.waitForTimeout(500);};
const group=page=>page.evaluate(async room=>await window.electronAPI.maker.getBotGroup(room),room).then(r=>r.group);
const openThreadPanel=async page=>{if(await page.getByTestId('bot-group-thread-list-panel').count()===0) await page.getByTestId('bot-group-threads-button').click(); await page.waitForTimeout(700);};
const openThread=async(page,text)=>{await openThreadPanel(page); const panel=page.getByTestId('bot-group-thread-list-panel'); await panel.getByText(text,{exact:true}).first().click(); await page.waitForTimeout(1500);};
const sendReply=async(page,text,reply)=>{await openThread(page,text); const ta=page.getByRole('textbox',{name:/回复这条消息/}); if(!await ta.count()) throw new Error('reply composer missing'); await ta.fill(reply); await page.getByRole('button',{name:'发送回复'}).click(); await page.waitForTimeout(1600);};
const threadsOf=async page=>{const g=await group(page); return g?.threads||[];};
try{
  const ownerCtx=await browser.newContext({storageState:process.env.OWNER_STATE,viewport:{width:1400,height:900}}); const owner=await ownerCtx.newPage(); await ready(owner);
  const secondCtx=await browser.newContext({storageState:process.env.SECOND_STATE,viewport:{width:1400,height:900}}); const second=await secondCtx.newPage(); await ready(second);
  const isMember=await second.evaluate(async room=>(await window.electronAPI.maker.getBotGroup(room)).ok,room); if(!isMember) throw new Error('second account is not a member');
  const base=await group(owner); const alpha=(await threadsOf(owner)).find(t=>t.rootText===rootText) || (await threadsOf(owner))[0]; if(!alpha) throw new Error('no topic fixture');
  out.rootText=rootText; out.topicRootId=alpha.rootId;
  // Ensure the owner follows the topic so unread replies are actionable, then another
  // account uses the visible thread composer to produce a real unread reply.
  await owner.evaluate(async ({room,rootId})=>await window.electronAPI.maker.chatServer.followThread({groupId:room,rootId,following:true}),{room,rootId:alpha.rootId});
  await sendReply(second,rootText,'D07-03 reply from second');
  await owner.reload({waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(600);
  await openThreadPanel(owner); const panel=owner.getByTestId('bot-group-thread-list-panel'); out.unreadBefore=await panel.locator('[data-thread-index-unread]').evaluateAll(ns=>ns.map(n=>n.innerText)); out.threadsBefore=await threadsOf(owner); await owner.screenshot({path:path.join(process.env.OUT,'topics-unread.png'),fullPage:true});
  if(!out.unreadBefore.length) throw new Error('unread section missing');
  // Opening the row must advance this account's read position. A later reply must be
  // the only new unread item, and a second owner window must agree.
  await panel.getByText(rootText,{exact:true}).first().click(); await owner.waitForTimeout(1800);
  out.threadDivider=await owner.getByTestId('bot-group-thread-new-replies').count();
  out.threadNewText=await owner.getByTestId('bot-group-thread-new-replies').innerText().catch(()=> '');
  out.threadFollowControl=await owner.getByRole('button',{name:/关注|已关注/}).count();
  await owner.screenshot({path:path.join(process.env.OUT,'thread-new-divider.png'),fullPage:true});
  out.threadsAfterRead=await threadsOf(owner); await owner.waitForTimeout(2500);
  const afterRead=(await threadsOf(owner)).find(t=>t.rootId===alpha.rootId); if(afterRead.unread.count!==0) throw new Error('read did not clear topic');
  {const back=owner.getByRole('button',{name:'返回话题列表'}); if(await back.count()){await back.first().click(); await owner.waitForTimeout(700);} const list=owner.getByTestId('bot-group-thread-list-panel'); const close=list.getByRole('button',{name:'关闭'}); if(await close.count()){await close.first().click(); await owner.waitForTimeout(700);}}
  await owner.goto(start.urls.room,{waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(500);
  await sendReply(second,rootText,'D07-03 reply after read');
  await owner.goto(start.urls.room,{waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(600); out.threadsAfterSecond=await threadsOf(owner); out.newUnread=(await threadsOf(owner)).find(t=>t.rootId===alpha.rootId)?.unread; await owner.screenshot({path:path.join(process.env.OUT,'topic-new-unread.png'),fullPage:true});
  const owner2Ctx=await browser.newContext({storageState:process.env.OWNER_STATE,viewport:{width:1400,height:900}}); const owner2=await owner2Ctx.newPage(); await ready(owner2); out.secondWindowUnread=(await threadsOf(owner2)).find(t=>t.rootId===alpha.rootId)?.unread; await owner2.screenshot({path:path.join(process.env.OUT,'topic-second-window.png'),fullPage:true});
  // Account isolation: the second account has its own read positions and sees no
  // unread from the replies it authored itself.
  out.secondThreads=await threadsOf(second); const secondAlpha=out.secondThreads.find(t=>t.rootId===alpha.rootId); out.secondUnread=secondAlpha?.unread;
  // Pinyin member search in the normal group settings members tab.
  await owner.reload({waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(500);
  await owner.getByRole('button',{name:'群设置'}).click(); await owner.waitForTimeout(700); await owner.getByRole('tab',{name:/成员/}).click(); await owner.waitForTimeout(500);
  const search=owner.getByRole('textbox',{name:'搜索成员'}); await search.fill('yu'); await owner.waitForTimeout(700); out.memberSearch=await owner.getByTestId('chat-group-members').innerText(); out.memberRows=await owner.getByTestId('chat-group-members').locator('[class*=SETTINGS], div').count().catch(()=>0); await owner.screenshot({path:path.join(process.env.OUT,'pinyin-member.png'),fullPage:true});
  if(!out.memberSearch.includes('俞明')||out.memberSearch.includes('D07-02 Reviewer Owner')) throw new Error('pinyin search selected wrong member');
  await owner.keyboard.press('Escape'); await owner.waitForTimeout(500);
  // Reaction: add, reload, then toggle off; the server row is the source of truth.
  const bubble=owner.getByTestId('bot-group-bubble').filter({hasText:'D07-03 reply after read'}).first(); const target=await bubble.count()?bubble:owner.getByTestId('bot-group-bubble').last(); const article=target.locator('xpath=ancestor::article'); await article.hover(); await owner.waitForTimeout(300); await article.getByRole('button',{name:'添加表情回应'}).click(); await owner.waitForTimeout(400); await owner.getByRole('button',{name:'👍'}).first().click(); await owner.waitForTimeout(1000); out.reactionAdded=await (async()=>{const g=await group(owner); return g.messages.find(m=>m.content==='D07-03 reply after read')?.reactions||[];})(); await owner.screenshot({path:path.join(process.env.OUT,'reaction-added.png'),fullPage:true});
  await owner.reload({waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(500); out.reactionAfterReload=await (async()=>{const g=await group(owner); return g.messages.find(m=>m.content==='D07-03 reply after read')?.reactions||[];})();
  const reacted=owner.getByTestId('bot-group-bubble').filter({hasText:'D07-03 reply after read'}).first(); const reactedArticle=reacted.locator('xpath=ancestor::article'); if(await reactedArticle.locator('button[aria-pressed=true]').count()){await reactedArticle.locator('button[aria-pressed=true]').first().click(); await owner.waitForTimeout(900);} out.reactionAfterToggle=await (async()=>{const g=await group(owner); return g.messages.find(m=>m.content==='D07-03 reply after read')?.reactions||[];})();
  // Normal link: one message URL, a real click, and a loopback page assertion.
  const linkMessage=await owner.evaluate(async({room,url})=>await window.electronAPI.maker.sendBotGroupMessage({groupId:room,text:'D07-03 link '+url,clientId:crypto.randomUUID(),mentions:{botIds:[]}}),{room,url:process.env.LINK_URL}); out.linkMessage=linkMessage; await owner.reload({waitUntil:'domcontentloaded'}); await owner.waitForTimeout(5500); for(const t of ['我知道了','开始使用']){const b=owner.getByRole('button',{name:t}).first(); if(await b.count()&&await b.isVisible()) await b.click().catch(()=>{});} await owner.waitForTimeout(500);
  const link=owner.getByRole('link',{name:new RegExp(linkHost.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'|D07-03 link')}).first(); out.linkHref=await link.getAttribute('href'); const popupWait=owner.waitForEvent('popup',{timeout:10000}).catch(()=>null); await link.click(); const popup=await popupWait; if(popup){await popup.waitForLoadState('domcontentloaded').catch(()=>{}); out.linkTargetUrl=popup.url(); out.linkTargetBody=(await popup.locator('body').innerText()).slice(0,500); await popup.screenshot({path:path.join(process.env.OUT,'link-target.png'),fullPage:true});} await owner.screenshot({path:path.join(process.env.OUT,'link-message.png'),fullPage:true});
  out.passed=Boolean(out.unreadBefore.length&&out.threadDivider>0&&out.threadNewText&&out.threadFollowControl>0&&out.threadsAfterRead.find(t=>t.rootId===alpha.rootId)?.unread.count===0&&out.newUnread?.count>0&&out.secondWindowUnread?.count>0&&out.memberSearch.includes('俞明')&&!out.memberSearch.includes('D07-02 Reviewer Owner')&&out.reactionAdded.some(r=>r.emoji==='👍'&&r.me)&&out.reactionAfterReload.some(r=>r.emoji==='👍'&&r.me)&&out.reactionAfterToggle.length===0&&out.linkTargetUrl?.startsWith(process.env.LINK_URL)&&out.linkTargetBody.includes('D07-03 loopback link target reached')&&out.secondUnread?.count===0);
}catch(e){out.error=String(e); out.passed=false;}
fs.writeFileSync(path.join(process.env.OUT,'topics-members-reactions-links.json'),JSON.stringify(out,null,2)); console.log(JSON.stringify(out).slice(0,5000)); await browser.close(); if(!out.passed) process.exitCode=1;
