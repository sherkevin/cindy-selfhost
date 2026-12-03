/**
 * S03 runtime controls for the original renderer task detail.
 *
 * The original group page renders one plan/task card per plan. This module adds
 * the pause / interject / resume / stop / reopen controls to every card using
 * the Host self-host RPC the page already uses. Each panel is bound to its
 * card's data-plan-id and that plan's own execution; no room-wide "current"
 * plan is ever substituted. It does not replace task, media or history
 * rendering.
 */

const PANEL = 'data-selfhost-runtime-control';
const PLAN = '[data-testid="bot-group-plan"]';

function groupFromHash() {
  const match = /^#\/bots\/groups\/([0-9a-f-]{36})/i.exec(location.hash || '');
  return match ? match[1] : null;
}

function planIdOf(card) {
  const attribute = card.getAttribute('data-plan-id');
  if (attribute) return attribute;
  // shortcut: React fiber fallback for a pre-built renderer; remove when every build emits data-plan-id.
  for (const key of Object.keys(card)) {
    if (!key.startsWith('__reactFiber$')) continue;
    let fiber = card[key];
    for (let depth = 0; fiber && depth < 30; depth += 1, fiber = fiber.return) {
      const id = fiber.memoizedProps?.plan?.id;
      if (typeof id === 'string') return id;
    }
  }
  return null;
}

function planState(plan) {
  const step = plan.steps?.find((item) => item.position === plan.currentStep) || plan.steps?.[0] || null;
  const status = step?.executionStatus || (plan.status === 'done' ? 'completed'
    : plan.status === 'waiting' && step?.status === 'failed' ? 'failed' : plan.status);
  const paused = ['running', 'stopping'].includes(status) && step?.executionPaused === true;
  return { step, status, paused };
}

export function installSelfhostRuntimeControl({ call }) {
  const drafts = new Map();
  const queues = new Map();

  async function read(groupId) {
    const result = await call('group', [groupId]);
    return result?.ok ? result.group : null;
  }

  function drain(groupId, planId, queue) {
    if (queue.running) return;
    queue.running = true;
    void (async () => {
      while (queue.items.length) {
        const task = queue.items.shift();
        try {
          await task();
          queue.error = null;
        } catch (error) {
          queue.error = String(error?.message || error);
        }
      }
      queue.running = false;
      await refresh();
    })();
  }

  function enqueue(groupId, planId, task) {
    let queue = queues.get(planId);
    if (!queue) {
      queue = { items: [], running: false, error: null };
      queues.set(planId, queue);
    }
    queue.items.push(task);
    drain(groupId, planId, queue);
  }

  function act(groupId, plan, action, text) {
    if (action === 'interject') {
      return call('planComment', [{ groupId, planId: plan.id, text }]);
    }
    if (action === 'reopen') {
      const { step } = planState(plan);
      if (!step) throw new Error('计划没有可重开的步骤');
      return (async () => {
        if (['proposed', 'running', 'waiting'].includes(plan.status)) {
          await call('planAction', [{ groupId, planId: plan.id, action: 'stop' }]);
        }
        const posted = await call('send', [{
          groupId, clientId: crypto.randomUUID(), text: 'Reopen from the task detail',
          mentions: { botIds: [step.botId] }, division: true,
        }]);
        if (!posted?.ok || !posted.messageId) throw new Error('重开消息未发送');
        const created = await call('planCreate', [{
          groupId, sourceMessageId: posted.messageId, organizerId: step.botId,
          request: 'Reopen task', steps: [{ botId: step.botId, task: step.task || 'Task' }],
        }]);
        if (!created?.ok || !created.plan?.id) throw new Error('新计划未创建');
        await call('planAction', [{ groupId, planId: created.plan.id, action: 'start' }]);
      })();
    }
    const { step } = planState(plan);
    if (!step?.executionId) throw new Error('计划没有正在运行的执行');
    return call('executionControl', [{ groupId, executionId: step.executionId, action }]);
  }

  function button(panel, text, action) {
    const node = document.createElement('button');
    node.type = 'button';
    node.textContent = text;
    node.dataset.runtimeAction = action;
    node.onclick = () => {
      const plan = panel.runtimePlan;
      if (!plan) return;
      enqueue(panel.runtimeGroup, plan.id, () => act(panel.runtimeGroup, plan, action));
    };
    panel.appendChild(node);
    return node;
  }

  function panelFor(card, plan) {
    let panel = card.querySelector(`[${PANEL}]`);
    if (panel?.dataset.planId === plan.id) return panel;
    if (panel) panel.remove();
    panel = document.createElement('div');
    panel.setAttribute(PANEL, plan.id);
    panel.dataset.planId = plan.id;
    panel.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:8px;padding-top:8px;border-top:1px solid var(--border-default,#ddd)';
    const status = document.createElement('span');
    status.dataset.runtimeStatus = '1';
    status.style.cssText = 'font:12px system-ui;color:#555;min-width:90px';
    panel.appendChild(status);
    button(panel, '暂停', 'pause');
    button(panel, '恢复', 'resume');
    button(panel, '停止', 'stop');
    const input = document.createElement('input');
    input.placeholder = '插话';
    input.dataset.runtimeInterject = '1';
    input.style.cssText = 'width:140px;padding:2px 4px';
    input.oninput = () => drafts.set(panel.dataset.planId, input.value);
    panel.appendChild(input);
    const send = button(panel, '发送插话', 'interject');
    send.onclick = () => {
      const current = panel.runtimePlan;
      if (!current) return;
      const text = input.value.trim();
      if (!text) return;
      drafts.set(current.id, input.value);
      enqueue(panel.runtimeGroup, current.id, async () => {
        await act(panel.runtimeGroup, current, 'interject', text);
        if (input.value === text) {
          input.value = '';
          drafts.delete(current.id);
        }
      });
    };
    button(panel, '重开', 'reopen');
    const error = document.createElement('span');
    error.dataset.runtimeError = '1';
    error.style.cssText = 'font:12px system-ui;color:#b42318;max-width:100%';
    panel.appendChild(error);
    card.appendChild(panel);
    return panel;
  }

  function renderPanel(card, groupId, plan) {
    const panel = panelFor(card, plan);
    panel.runtimeGroup = groupId;
    panel.runtimePlan = plan;
    const { status, paused } = planState(plan);
    const queue = queues.get(plan.id) || { items: [], running: false, error: null };
    const queued = queue.items.length + (queue.running ? 1 : 0);
    const label = `${status}${paused ? ' (paused)' : ''}${queued ? ` · 排队 ${queued}` : ''}`;
    panel.querySelector('[data-runtime-status]').textContent = label;
    const error = panel.querySelector('[data-runtime-error]');
    error.textContent = queue.error || '';
    error.hidden = !queue.error;
    const show = {
      pause: status === 'running' && !paused,
      resume: paused,
      stop: status === 'running' || status === 'stopping',
      interject: plan.status === 'running',
      reopen: ['done', 'waiting', 'cancelled', 'stopped'].includes(plan.status),
    };
    for (const node of panel.children) {
      const action = node.dataset.runtimeAction;
      if (action !== undefined) node.hidden = !show[action];
    }
    const input = panel.querySelector('[data-runtime-interject]');
    input.hidden = !show.interject;
    if (!show.interject) input.value = '';
    else if (document.activeElement !== input) input.value = drafts.get(plan.id) ?? input.value;
  }

  function render(groupId, group) {
    const plans = new Map((group?.plans || []).map((plan) => [plan.id, plan]));
    for (const card of document.querySelectorAll(PLAN)) {
      const plan = plans.get(planIdOf(card));
      if (!plan) {
        card.querySelector(`[${PANEL}]`)?.remove();
        continue;
      }
      renderPanel(card, groupId, plan);
    }
  }

  let refreshing = false;
  async function refresh() {
    const groupId = groupFromHash();
    if (!groupId || refreshing) return;
    refreshing = true;
    try {
      const group = await read(groupId);
      if (group) render(groupId, group);
    } catch {
      // The page may be between logins; the next poll retries.
    } finally {
      refreshing = false;
    }
  }

  setInterval(() => void refresh(), 900);
  window.addEventListener('hashchange', () => void refresh());
  void refresh();
}
