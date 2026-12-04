/*
 * 测试价值（D14-01 · 学习、搜索与可复用技能 · 重开任务调用与适用范围）
 * - 可观察结果：staging 蒸馏产物经审查扫描 + 提案校验后，用真实 applyProposal 落盘到
 *   本地 ~/.agents/skills，再被真实 listInstalledSkills 以同一名称/描述重新发现（重开任务
 *   可路由到它）；registry 记录的 provenance 固定 method=learn、personal=true、sourceKind
 *   与本次来源一致（适用范围）。再次学习同名方法会覆盖旧版本并保留可找回备份。
 * - 规则依据：PRD 判据「学习测试方法、审阅、重开任务调用并验证适用范围」；源见
 *   apps/desktop/src/main/learn-host（staging/apply/skillsIndex）。
 * - 最小失败输入：apply 落盘目录与 frontmatter name 不一致、未写 provenance、清单扫不到
 *   已装 skill、覆盖时未保留旧版备份。
 * - tier：integration（真实 staging + 真实 apply + 真实本地 Skills 根扫描；仅 electron /
 *   registry / 链接投影 / os.homedir 用受控夹具，符合 PRD「合成资料和本地技能」条件）。
 */
import fs from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const TEST_ROOT = '/tmp/xdt-learn-reopen-test';
const HOME = path.join(TEST_ROOT, 'home');
const SKILLS_DIR = path.join(HOME, '.agents', 'skills');

vi.mock('electron', () => ({
  app: { getPath: vi.fn(() => '/tmp/xdt-learn-reopen-test/userData') },
}));
vi.mock('../../appSessionState', () => ({
  ownerScopedUserDataPath: (...parts: string[]) =>
    `/tmp/xdt-learn-reopen-test/userData/owners/test-owner/${parts.join('/')}`,
}));
vi.mock('../../logger', () => ({
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
  maskPath: (p: string) => p,
}));
vi.mock('../../authManager', () => ({
  getCurrentUserId: () => 'user-1',
  getCurrentDataOwnerId: () => 'u1',
}));
vi.mock('../../skillhub/registry', () => ({
  registryService: { addInstall: vi.fn(async () => {}) },
}));
vi.mock('../../skillhub/folderHash', () => ({
  computeFolderHash: vi.fn(async () => 'hash-learned'),
}));
vi.mock('../../skillhub/installService', () => ({
  ensureSymlinkToShared: vi.fn(async () => {}),
}));
vi.mock('../../maker-host/shared-global-skills.js', () => ({
  prepareSharedGlobalSkillLinks: vi.fn(async () => ({ warnings: [] })),
  shouldProjectToClaudeSkills: vi.fn(async () => false),
}));
vi.mock('node:os', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node:os')>();
  const homedir = () => '/tmp/xdt-learn-reopen-test/home';
  return { ...actual, default: { ...actual, homedir }, homedir };
});

import { applyProposal } from '../apply';
import { validateProposal } from '../stagingValidation.pure';
import { createStagingDir, scanStaging } from '../staging';
import { listInstalledSkills } from '../skillsIndex';
import { registryService } from '../../skillhub/registry';

const provenance = {
  method: 'learn' as const,
  sourceKind: 'session' as const,
  usedSessionEvidence: true,
  personal: true,
  learnedAt: 1750000000,
  runId: 'run-1',
};

async function seedStagedSkill(runId: string, name: string, description: string): Promise<void> {
  const dir = path.join(await createStagingDir(runId), name);
  await fs.promises.mkdir(path.join(dir, 'scripts'), { recursive: true });
  await fs.promises.writeFile(
    path.join(dir, 'SKILL.md'),
    `---\nname: ${name}\ndescription: ${description}\nversion: "0.1.0"\n---\n\n# ${name}\n\n## When to Use\n- run the repository test method\n\n## Procedure\n1. pnpm test\n`,
    'utf8',
  );
  await fs.promises.writeFile(path.join(dir, 'scripts', 'run.sh'), 'echo test\n', 'utf8');
}

beforeEach(async () => {
  await fs.promises.rm(TEST_ROOT, { recursive: true, force: true });
  vi.clearAllMocks();
});
afterEach(async () => {
  await fs.promises.rm(TEST_ROOT, { recursive: true, force: true });
});

describe('D14-01: 学到的测试方法经审阅落盘后可被重开任务按范围发现', () => {
  it('staging 产物通过提案校验后落盘，并以同一名称/描述被重新发现且带 personal provenance', async () => {
    await seedStagedSkill('run-1', 'test-method', 'Run the repository unit test method');

    // 审阅:staging 扫描 + 提案校验（审查集 == 安装集）
    const scan = await scanStaging('run-1');
    expect(scan.candidates).toHaveLength(1);
    const candidate = scan.candidates[0];
    const verdict = validateProposal({
      dirName: candidate.dirName,
      files: candidate.files,
      violations: candidate.violations,
    });
    expect(verdict.ok).toBe(true);
    if (!verdict.ok) return;
    expect(verdict.skillName).toBe('test-method');
    expect(verdict.redactionWarnings).toEqual([]);

    // 应用:落盘到本地 Skills 根并写 provenance
    const result = await applyProposal({
      proposalDir: candidate.absPath,
      skillName: verdict.skillName,
      provenance,
    });
    expect(result.absolutePath).toBe(path.join(SKILLS_DIR, 'test-method'));
    expect(fs.existsSync(path.join(SKILLS_DIR, 'test-method', 'scripts', 'run.sh'))).toBe(true);

    // 重开任务调用:本地 Skills 清单能按名称与描述发现它
    const { entries } = await listInstalledSkills();
    const learned = entries.find((e) => e.name === 'test-method');
    expect(learned?.description).toContain('test method');

    // 适用范围:来源为会话证据 ⇒ personal，方法固定 learn
    expect(registryService.addInstall).toHaveBeenCalledWith(
      'test-method',
      path.join(SKILLS_DIR, 'test-method'),
      expect.objectContaining({
        origin: 'learned',
        provenance: expect.objectContaining({
          method: 'learn',
          sourceKind: 'session',
          personal: true,
        }),
      }),
    );
  });

  it('再次学习同名方法时覆盖并保留旧版备份（改进本地资产）', async () => {
    await seedStagedSkill('run-1', 'test-method', 'first method');
    const scan1 = await scanStaging('run-1');
    await applyProposal({
      proposalDir: scan1.candidates[0].absPath,
      skillName: 'test-method',
      provenance,
    });

    await seedStagedSkill('run-2', 'test-method', 'second method');
    const scan2 = await scanStaging('run-2');
    const result = await applyProposal({
      proposalDir: scan2.candidates[0].absPath,
      skillName: 'test-method',
      provenance,
    });

    expect(result.replacedBackupPath).toBeDefined();
    const backup = fs.readFileSync(path.join(result.replacedBackupPath!, 'SKILL.md'), 'utf8');
    expect(backup).toContain('first method');
    const { entries } = await listInstalledSkills();
    expect(entries.find((e) => e.name === 'test-method')?.description).toContain('second method');
  });
});
