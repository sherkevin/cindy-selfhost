// Original Web acceptance for D07-01 project directory, naming, tags and sidebar.
// Prerequisites: running original-Web Host, signed-in storage state, two synthetic
// projects with tasks, and an attached task tag. Environment:
// HOST_ORIGIN, STORAGE_STATE, OUT, CHROME_BIN, WT, PROJECT_A, PROJECT_B, TAG_NAME.
import fs from 'node:fs';
import path from 'node:path';
const HOST = process.env.HOST_ORIGIN, STATE = process.env.STORAGE_STATE, OUT = process.env.OUT,
  CHROME = process.env.CHROME_BIN, WT = process.env.WT, A = process.env.PROJECT_A,
  B = process.env.PROJECT_B, TAG = process.env.TAG_NAME;
if (!HOST || !STATE || !OUT || !CHROME || !WT || !A || !B) throw new Error('missing environment');
fs.mkdirSync(OUT, { recursive: true });
const { chromium } = await import('file://' + path.join(WT, 'node_modules/playwright-core/index.mjs'));
const browser = await chromium.launch({ executablePath: CHROME, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 }, storageState: STATE });
const page = await ctx.newPage();
const evidence = { startedAt: new Date().toISOString() };
try {
  await page.goto(HOST, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(6000);
  for (const text of ['我知道了', '开始使用']) {
    const button = page.getByRole('button', { name: text }).first();
    if (await button.count() && await button.isVisible()) await button.click().catch(() => {});
  }
  await page.waitForTimeout(700);
  evidence.snapshot = await page.evaluate(async () => await window.electronAPI.localDb.projectAliases.snapshot());
  evidence.rows = (await page.evaluate(async ({ a, b }) =>
    (await window.electronAPI.localDb.sessions.list())
      .filter(row => row.projectName === a || row.projectName === b)
      .map(row => ({ title: row.title, projectName: row.projectName, workingDir: row.workingDir, tags: row.tags })),
  { a: A, b: B }));
  evidence.headers = {
    a: await page.locator('[data-project-header="true"]').filter({ hasText: A }).count(),
    b: await page.locator('[data-project-header="true"]').filter({ hasText: B }).count(),
  };
  await page.getByRole('button', { name: '搜索', exact: true }).first().click();
  await page.waitForTimeout(500);
  const input = page.locator('input[placeholder="搜索标题或内容…"]');
  await input.fill('D07');
  await page.waitForTimeout(2500);
  evidence.search = (await page.locator('body').innerText()).slice(0, 2500);
  evidence.searchHasA = evidence.search.includes(process.env.PROJECT_A);
  evidence.searchHasB = evidence.search.includes(process.env.PROJECT_B);
  if (TAG) {
    const tags = await page.evaluate(async () => await window.electronAPI.localDb.taskTags.execute({ action: 'list' }));
    evidence.tag = tags.tags.find(row => row.name === TAG) || null;
    const attached = await page.evaluate(async ({ a }) => await window.electronAPI.localDb.taskTags.execute({
      action: 'get', sessionIds: (await window.electronAPI.localDb.sessions.list())
        .filter(row => row.projectName === a).map(row => row.id),
    }), { a: A });
    evidence.tagAttached = attached.sessions.some(row => row.tags.some(tag => tag.name === TAG));
  }
  evidence.directories = Object.values(evidence.snapshot?.directories ?? {}).map(rows => rows[0]?.path).filter(Boolean);
  evidence.passed = Boolean(evidence.headers.a && evidence.headers.b
    && evidence.rows.some(row => row.projectName === A) && evidence.rows.some(row => row.projectName === B)
    && evidence.searchHasA && evidence.searchHasB && (!TAG || evidence.tagAttached));
  await page.screenshot({ path: path.join(OUT, 'd07-projects.png'), fullPage: true });
} catch (error) {
  evidence.error = String(error);
  evidence.passed = false;
} finally {
  evidence.finishedAt = new Date().toISOString();
  fs.writeFileSync(path.join(OUT, 'd07-browser.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence).slice(0, 2500));
  await browser.close();
}
if (!evidence.passed) process.exitCode = 1;
