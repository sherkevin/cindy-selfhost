import fs from 'node:fs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const ROOT = process.env.REAL_E2E_ROOT;
const WT = process.env.CINDY_WORKTREE;
const HOST = process.env.HOST_ORIGIN;
const PROFILE = process.env.PROFILE_DIR;
const EMAIL = process.env.ACCOUNT_EMAIL;
const MAIL = process.env.MAIL_FILE;
const CHROME = process.env.CHROME_BIN;
const PYTHON = process.env.PYTHON;
const BIN = process.env.PARTNER_LAUNCHER;
const EVIDENCE = path.join(ROOT, 'b01-evidence');
const IMPORT_DIR = process.env.IMPORT_DIR;
const SECOND_EMAIL = process.env.SECOND_EMAIL;
const ROOM = process.env.ROOM_ID;
fs.mkdirSync(EVIDENCE, { recursive: true });
const { chromium } = await import('file://' + path.join(WT, 'node_modules/playwright-core/index.mjs'));
const browser = await chromium.launch({ executablePath: CHROME, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const shot = (page, name) => page.screenshot({ path: path.join(EVIDENCE, name + '.png'), fullPage: true });
function lastCodeAfter(offset) {
  try {
    const text = fs.readFileSync(MAIL, 'utf8').slice(offset);
    return [...text.matchAll(/(\d{6})/g)].at(-1)?.[1] ?? null;
  } catch { return null; }
}
async function pairAndLogin(page, email) {
  const pair = spawnSync(PYTHON, [BIN, 'pair', '--profile', PROFILE, '--json'],
    { encoding:'utf8', env:process.env, timeout:15000 });
  assert.equal(pair.status,0,'pair link required');
  await page.goto(JSON.parse(pair.stdout).pairUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]', { timeout: 180000 });
  if (await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
  await page.waitForSelector('[data-testid=login-panel-identifier]', { timeout: 60000 });
  const offset = fs.existsSync(MAIL) ? fs.statSync(MAIL).size : 0;
  await page.fill('[data-testid=login-panel-identifier] input[type=email]', email);
  await page.click('[data-testid=login-continue-button]');
  for (let i = 0; i < 20; i += 1) {
    const agree = page.locator('button').filter({ hasText: /^\s*(同意|Agree|Accept)\s*$/ }).first();
    if (await agree.count() && await agree.isVisible()) { await agree.click(); break; }
    if (await page.locator('[data-testid=login-panel-verification]').count()) break;
    await new Promise((r) => setTimeout(r, 300));
  }
  await page.waitForSelector('[data-testid=login-panel-verification]', { timeout: 40000 });
  let code = null;
  for (let i = 0; i < 300 && !code; i += 1) { code = lastCodeAfter(offset); if (!code) await new Promise((r) => setTimeout(r, 100)); }
  if (!code) throw new Error('email code not delivered');
  await page.fill('[data-testid=login-panel-verification] input', code);
  await page.click('[data-testid=login-panel-verification] button[type=submit]');
  let user = null;
  for (let i = 0; i < 180 && !user; i += 1) {
    try { user = await page.evaluate(() => { const u = window.__cindyBoot?.auth?.user; return u ? (u.displayName ?? u.name ?? u.id) : null; }); } catch {}
    if (!user) await new Promise((r) => setTimeout(r, 500));
  }
  if (!user) throw new Error('login did not reach the renderer');
  await new Promise((r) => setTimeout(r, 1500));
  return user;
}
async function dismiss(page) {
  for (const text of ['我知道了', 'Got it']) {
    const b = page.locator('button').filter({ hasText: text }).first();
    if (await b.count() && await b.isVisible()) { await b.click().catch(() => {}); break; }
  }
  await page.keyboard.press('Escape').catch(() => {});
}
async function partnerList(page) {
  return page.evaluate(async () => await window.electronAPI.localDb.bots.list());
}
async function waitPartner(page, name, timeout = 30000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const found = (await partnerList(page)).find((bot) => bot.name === name);
    if (found) return found;
    await new Promise((r) => setTimeout(r, 250));
  }
  return null;
}
async function restartHost(){
  const stop=spawnSync(PYTHON,[BIN,'stop','--profile',PROFILE,'--json'],{encoding:'utf8',env:process.env,timeout:120000});
  const start=spawnSync(PYTHON,[BIN,'start','--profile',PROFILE,'--repo',WT,'--backend-repo',WT,
    '--room-name','B01 Project Room','--json'],{encoding:'utf8',env:process.env,timeout:900000});
  fs.writeFileSync(path.join(EVIDENCE,'restart.json'),JSON.stringify({
    stop:{status:stop.status,signal:stop.signal,stdout:stop.stdout,stderr:stop.stderr},
    start:{status:start.status,signal:start.signal,stdout:start.stdout,stderr:start.stderr}},null,2));
  if(start.status!==0) throw new Error('host restart failed: '+start.stderr+start.stdout);
  return JSON.parse(start.stdout);
}
let page = null;
const result = {};
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  page = await context.newPage();
  const user = await pairAndLogin(page, EMAIL);
  result.user = user;
  assert.equal(user, 'QA Owner');
  await dismiss(page);
  await shot(page, '01-signed-in');

  // --- create a partner through the original roster dialog -------------------------------
  const name = 'B01 Partner ' + Date.now().toString().slice(-6);
  await page.goto(HOST + '/#/bots', { waitUntil: 'domcontentloaded' });
  await new Promise((r) => setTimeout(r, 2500));
  await dismiss(page);
  const newButtons = page.locator('button[aria-label="新建"]:visible, button[aria-label="Create"]:visible');
  const newCount = await newButtons.count();
  result.newButtons = newCount;
  result.urlBeforeMenu = page.url();
  if (newCount > 1) {
    await newButtons.nth(1).click({ force: true });
    await new Promise((r) => setTimeout(r, 500));
    result.menuItems = await page.getByRole('menuitem').allInnerTexts().catch(() => []);
    const buddyItem = page.getByRole('menuitem', { name: /新建伙伴|New buddy/ }).first();
    if (await buddyItem.count()) await buddyItem.click();
    await new Promise((r) => setTimeout(r, 800));
    result.urlAfterBuddy = page.url();
    result.bodyAfterBuddy = (await page.locator('body').innerText().catch(() => '')).slice(0, 2000);
  }
  try { await page.waitForSelector('input[autofocus], input', { timeout: 30000 }); }
  catch (error) {
    result.url = page.url();
    result.body = (await page.locator('body').innerText().catch(() => '')).slice(0, 3000);
    result.buttons = await page.locator('button').allInnerTexts().catch(() => []);
    await shot(page, '02-create-missing');
    throw error;
  }
  await page.locator('input[autofocus], input').first().fill(name);
  // The operator-configured model must be chosen through the normal picker.
  const editor = page.locator('[data-testid=bot-model-chain-editor]').first();
  result.editorCount = await editor.count();
  result.modelButtons = await page.locator('button').filter({ hasText: /选择模型|Choose model/ }).allInnerTexts().catch(() => []);
  if (await editor.count()) {
    const trigger = page.getByRole('button', { name: /模型候选|Model candidate/ }).first();
    await trigger.click().catch(() => {});
    await new Promise((r) => setTimeout(r, 1200));
    result.listboxCount = await page.locator('[role=listbox]').count();
    result.listboxText = await page.locator('[role=listbox]').allInnerTexts().catch(() => []);
    await shot(page, '02-model-open');
    const option = page.locator('[role=listbox] [role=option], [role=listbox] button, [role=listbox] [role=menuitem]').first();
    if (await option.count()) await option.click().catch(() => {});
  } else {
    const choose = page.getByText('选择模型', { exact: true }).first();
    if (await choose.count()) await choose.click().catch(() => {});
  }
  try { await page.getByRole('button', { name: /生成伙伴|Create buddy/ }).first().click({ timeout: 15000 }); }
  catch (error) {
    result.url = page.url();
    result.buttons = await page.locator('button').allInnerTexts().catch(() => []);
    result.body = (await page.locator('body').innerText().catch(() => '')).slice(0, 2000);
    await shot(page, '02-create-missing');
    throw error;
  }
  const created = await waitPartner(page, name, 60000);
  if (!created) {
    result.uiError = await page.locator('[role=alert]').first().innerText().catch(() => null);
    result.url = page.url();
    result.buttons = await page.locator('button').allInnerTexts().catch(() => []);
    result.body = (await page.locator('body').innerText().catch(() => '')).slice(0, 2000);
    await shot(page, '02-create-failed');
    throw new Error('partner creation did not complete: ' + (result.uiError || 'no alert'));
  }
  result.created = { id: created.id, name: created.name, avatar: created.avatar, status: created.status };
  result.rpcFailures = await page.evaluate(() => window.__cindyRpcFailures || []).catch(()=>[]);
  result.alerts = await page.locator('[role=alert]').allInnerTexts().catch(()=>[]);
  result.rawBots = await page.evaluate(async () => { const r=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'ownedBots',args:[]})}); return await r.json(); }).catch(e=>String(e));
  assert.ok(created.id);
  assert.ok(String(created.avatar || '').startsWith('data:image/'), 'creation persisted the chosen avatar');
  await shot(page, '02-partner-created');

  // --- profile page: name and uploaded avatar -------------------------------------------
  await page.goto(HOST + '/#/bots/' + created.id + '?settings=1', { waitUntil: 'domcontentloaded' });
  await new Promise((r) => setTimeout(r, 1000));
  await page.getByText('资料', { exact: true }).first().click().catch(() => {});
  try { await page.waitForSelector('[aria-label="怎么称呼"]', { timeout: 60000 }); }
  catch (error) {
    result.profileUrl = page.url();
    result.profileBody = (await page.locator('body').innerText()).slice(0, 2000);
    result.profileButtons = await page.locator('button').allInnerTexts();
    await shot(page, '03-profile-missing');
    throw error;
  }
  await dismiss(page);
  const renamed = name + ' Renamed';
  const nameInput = page.locator('[aria-label="怎么称呼"]').first();
  await nameInput.fill(renamed);
  await nameInput.blur();
  await page.waitForFunction(async (expected) => {
    const list = await window.electronAPI.localDb.bots.list();
    return list.some((bot) => bot.id && bot.name === expected);
  }, renamed, { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(500);
  // Upload a tiny PNG via the original portrait picker and crop confirm.
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
  const uploadFile = path.join(EVIDENCE, 'upload.png'); fs.writeFileSync(uploadFile, png);
  await page.goto(HOST + '/#/bots/' + created.id + '?settings=1', { waitUntil: 'domcontentloaded' });
  await new Promise((r) => setTimeout(r, 1200));
  await page.getByText('资料', { exact: true }).first().click().catch(() => {});
  await new Promise((r) => setTimeout(r, 500));
  try { await page.locator('[aria-label="更换头像"]').first().click(); }
  catch (error) {
    result.profileBody2 = (await page.locator('body').innerText()).slice(0,3000);
    await shot(page, '03-avatar-missing');
    throw error;
  }
  const uploadButton = page.locator('[aria-label="上传图片"]').first();
  await uploadButton.waitFor({ timeout: 10000 });
  const chooser = page.waitForEvent('filechooser', { timeout: 10000 });
  await uploadButton.click();
  await (await chooser).setFiles(uploadFile);
  await page.getByRole('button', { name: '完成头像调整' }).click({ timeout: 20000 }).catch(async () => {
    await page.locator('button').filter({ hasText: '完成头像调整' }).first().click();
  });
  await page.waitForTimeout(1500);
  const profile = await page.evaluate(async (id) => await window.electronAPI.localDb.bots.get(id), created.id);
  result.profile = { id: profile.id, name: profile.name, avatar: profile.avatar };
  assert.equal(profile.name, renamed);
  assert.ok(String(profile.avatar || '').startsWith('data:image/'));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[aria-label="怎么称呼"]', { timeout: 60000 }).catch(() => {});
  await page.getByText('资料', { exact: true }).first().click().catch(() => {});
  await page.locator('[aria-label="更换头像"]').first().waitFor({ state: 'visible', timeout: 60000 });
  await new Promise((r) => setTimeout(r, 1500));
  await dismiss(page);
  const profileAfter = await page.evaluate(async (id) => await window.electronAPI.localDb.bots.get(id), created.id);
  assert.equal(profileAfter.name, renamed);
  assert.equal(profileAfter.avatar, profile.avatar);
  result.profileAfterReload = { name: profileAfter.name, avatarPrefix: String(profileAfter.avatar).slice(0, 30) };
  await shot(page, '03-profile-avatar-refresh');

  // --- directory import through the original import dialog ------------------------------
  // Archive the seeded preview partner so the roster's normal create/import dialog has no
  // active entry target; the same control is used for the archive/restore proof below.
  const seeded = (await partnerList(page)).find((bot) => bot.name === 'B01 Partner');
  assert.ok(seeded, 'seeded preview partner exists');
  result.seeded = { id: seeded.id, name: seeded.name };
  const roleChange = await page.evaluate(async ({room, actor}) => {
    const send = async (action, args) => { const r=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,args})}); return await r.json(); };
    const changed = await send('manage', [{groupId: room, operationId: crypto.randomUUID(), action: {type: 'member', actorId: actor, action: 'role', role: 'admin'}}]);
    const group = await send('group', [room]);
    return {changed, role: group?.group?.members?.find(m => m.actorId === actor)?.role};
  }, {room: ROOM, actor: seeded.id}).catch((error) => ({error: String(error)}));
  result.role = roleChange;
  assert.equal(roleChange.role, 'admin');
  const archived = await page.evaluate(async (id) => { const r=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'updatePartner',args:[{id,enabled:false}]})}); return {status:r.status,body:await r.json()}; }, seeded.id);
  result.archived = { ok: archived.body?.ok, status: archived.body?.partner?.status, sameId: archived.body?.partner?.id === seeded.id };
  await page.goto(HOST + '/#/bots', { waitUntil: 'domcontentloaded' });  await page.goto(HOST + '/#/bots', { waitUntil: 'domcontentloaded' });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-sidebar-section=teammates]', { timeout: 30000 }).catch(() => {});
  await new Promise((r) => setTimeout(r, 2000));
  result.archiveList = await partnerList(page);
  await shot(page, '05-partner-archived');
  await page.goto(HOST + '/#/bots/roster?add=1', { waitUntil: 'domcontentloaded' });
  await new Promise((r) => setTimeout(r, 1500));
  result.importDialogInputs = await page.locator('input').count();
  await page.getByRole('button', { name: /从其他 Agent 导入|Import from another agent/ }).first().click();
  await page.getByRole('button', { name: /B01 synthetic directory/ }).first().waitFor({ timeout: 20000 });
  await page.getByRole('button', { name: /B01 synthetic directory/ }).first().click();
  await page.getByRole('button', { name: /^导入$|^Import$/ }).last().click();
  await Promise.race([
    page.getByText(/导入已保存|Import saved/).first().waitFor({ timeout: 30000 }),
    page.waitForFunction(() => location.hash.includes('/bots/') && !location.hash.includes('/bots/roster'), null, { timeout: 30000 }),
  ]).catch(() => {});
  await new Promise((r) => setTimeout(r, 1200));
  await page.waitForSelector('[data-sidebar-section=teammates]', { timeout: 60000 }).catch(() => {});
  await new Promise((r) => setTimeout(r, 2000));
  const imported = (await partnerList(page)).filter((bot) => bot.name === 'B01 synthetic directory');
  assert.equal(imported.length, 1, 'one imported partner');
  result.imported = { id: imported[0].id, name: imported[0].name, avatar: imported[0].avatar,
    url: page.url(), body: (await page.locator('body').innerText()).slice(0, 1200) };
  await shot(page, '04-imported');
  // Re-import through the same normal adapter: both calls resolve to the same actor.
  const duplicate = await page.evaluate(async () => {
    const sources = await window.electronAPI.companionImport.sources();
    const preview = await window.electronAPI.companionImport.preview(sources[0].id);
    return window.electronAPI.companionImport.start({ previewId: preview.id, requestId: crypto.randomUUID(),
      name: preview.name, entryIds: preview.entries.filter((entry) => entry.selected).map((entry) => entry.id),
      takeover: true, deferSetup: true });
  });
  result.duplicateApi = { botId: duplicate?.botId, status: duplicate?.status, duplicate: duplicate?.duplicate };
  await new Promise((r) => setTimeout(r, 500));
  const importedAgain = (await partnerList(page)).filter((bot) => bot.name === 'B01 synthetic directory');
  assert.equal(importedAgain.length, 1, 'duplicate import did not create a second partner');
  assert.equal(importedAgain[0].id, imported[0].id);
  result.duplicateImport = { count: importedAgain.length, sameId: true };
  result.taskInbox = await page.evaluate(async () => {
    const rows = await window.electronAPI.localDb.sessions.list();
    return { count: rows.length, partnerSynthetic: rows.filter((row) => String(row.id).startsWith('bot-session-')).length };
  }).catch(() => ({ count: null, partnerSynthetic: null }));
  assert.equal(result.taskInbox.partnerSynthetic, 0, 'partner canonical sessions stay out of the task inbox');
  await shot(page, '05-import-duplicate');
  const restored = await page.evaluate(async (id) => { const r=await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'updatePartner',args:[{id,enabled:true}]})}); return {status:r.status,body:await r.json()}; }, seeded.id);
  result.restored = { ok: restored.body?.ok, status: restored.body?.partner?.status, sameId: restored.body?.partner?.id === seeded.id,
    name: restored.body?.partner?.name, avatarPrefix: String(restored.body?.partner?.avatar || '').slice(0, 22) };
  assert.equal(result.restored.sameId, true);
  assert.equal(result.restored.status, 'active');
  await page.goto(HOST + '/#/bots', { waitUntil: 'domcontentloaded' });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-sidebar-section=teammates]', { timeout: 30000 }).catch(() => {});
  await new Promise((r) => setTimeout(r, 2000));
  result.restoreList = await partnerList(page);
  await shot(page, '06-partner-restored');
  // A second isolated synthetic account must not read or modify the first account's partner.
  const otherContext = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  const otherPage = await otherContext.newPage();
  const otherUser = await pairAndLogin(otherPage, SECOND_EMAIL);
  result.secondUser = otherUser;
  await dismiss(otherPage);
  await otherPage.goto(HOST + '/#/bots', { waitUntil: 'domcontentloaded' });
  await new Promise((r) => setTimeout(r, 1500));
  await dismiss(otherPage);
  const denied = await otherPage.evaluate(async (id) => {
    const r = await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'updatePartner',args:[{id,name:'Hijacked'}]})});
    const listed = await (await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'ownedBots',args:[]})})).json();
    return {status:r.status, body:await r.json(), owns: (listed.bots||[]).some(b => b.actorId === id)};
  }, created.id);
  result.secondAccount = denied;
  assert.notEqual(denied.body?.ok, true, 'other account cannot modify the partner');
  await otherPage.evaluate(async (id) => await window.electronAPI.localDb.bots.get(id), created.id).catch(() => null);
  await new Promise((r) => setTimeout(r, 500));
  await dismiss(otherPage);
  result.secondDeniedPage = { url: otherPage.url(), body: (await otherPage.locator('body').innerText()).slice(0, 1200),
    notice: await otherPage.locator('[data-selfhost-partner-denied]').allInnerTexts().catch(() => []) };
  await otherPage.screenshot({ path: path.join(EVIDENCE, '07-other-account-rejected.png'), fullPage: true });
  await otherContext.close();

  const restarted = await restartHost();
  const restartOrigin = restarted.urls.root.replace(/\/$/, '');
  const restartContext = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  page = await restartContext.newPage();
  const restartUser = await pairAndLogin(page, EMAIL);
  assert.equal(restartUser, 'QA Owner');
  await page.goto(restartOrigin + '/#/bots', { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-sidebar-section=teammates]', { timeout: 60000 }).catch(() => {});
  await new Promise((r) => setTimeout(r, 1500));
  await dismiss(page);
  const ack = page.getByRole('button', { name: /我知道了|Got it/ }).first();
  if (await ack.count() && await ack.isVisible()) await ack.click().catch(() => {});
  await new Promise((r) => setTimeout(r, 800));
  const restartBots = await partnerList(page);
  result.restart = { ok: true, origin: restartOrigin, user: restartUser,
    created: restartBots.find((bot) => bot.id === created.id) && { id: created.id,
      name: restartBots.find((bot) => bot.id === created.id).name,
      avatarPrefix: String(restartBots.find((bot) => bot.id === created.id).avatar || '').slice(0, 22) },
    imported: restartBots.find((bot) => bot.id === imported[0].id)?.id || null,
    seeded: restartBots.find((bot) => bot.id === seeded.id)?.status || null };
  assert.equal(result.restart.created.id, created.id);
  assert.equal(result.restart.created.name, renamed);
  assert.ok(String(result.restart.created.avatarPrefix || '').startsWith('data:image/'));
  assert.equal(result.restart.imported, imported[0].id);
  assert.equal(result.restart.seeded, 'active');
  await shot(page, '08-after-restart');

  fs.writeFileSync(path.join(EVIDENCE, 'b01.json'), JSON.stringify({ ok: true, candidate: process.env.CANDIDATE_SHA || null,
    importDir: IMPORT_DIR, ...result }, null, 2));
  process.stdout.write(JSON.stringify({ ok: true, created: result.created.id, imported: result.imported.id,
    profileName: result.profileAfterReload.name, duplicateCount: importedAgain.length }) + '\n');
} catch (error) {
  try {
    result.failureUrl = page.url();
    result.failureBody = (await page.locator('body').innerText()).slice(0, 2000);
    result.failureButtons = await page.locator('button').allInnerTexts();
    await shot(page, 'failure');
  } catch {}
  fs.writeFileSync(path.join(EVIDENCE, 'b01.json'), JSON.stringify({ ok: false, error: String(error), ...result }, null, 2));
  process.stdout.write(JSON.stringify({ ok: false, error: String(error) }) + '\n');
  process.exitCode = 1;
} finally {
  await browser.close();
}
