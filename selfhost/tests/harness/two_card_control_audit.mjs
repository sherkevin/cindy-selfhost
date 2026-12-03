import fs from 'node:fs';
import assert from 'node:assert/strict';

// Deterministic DOM-level audit of the original-renderer panel adapter. Two
// plan cards (A completed, B running) must each bind to their own plan and
// execution; fast interjection clicks must queue, not drop the second note.
class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.attrs = {};
    this.style = {};
    this.hidden = false;
    this.textContent = '';
    this.value = '';
  }
  setAttribute(key, value) { this.attrs[key] = value; }
  getAttribute(key) { return this.attrs[key] ?? null; }
  appendChild(node) { this.children.push(node); return node; }
  remove() { this.removed = true; }
  querySelector(selector) {
    const match = /^\[data-([a-z-]+)\]$/.exec(selector);
    if (!match) return null;
    const key = match[1].replace(/-([a-z])/g, (_, char) => char.toUpperCase());
    return this.children.find((node) => node.dataset[key] !== undefined || node.attrs[`data-${match[1]}`] !== undefined) ?? null;
  }
}
const card = (planId) => {
  const node = new Element('card');
  node.attrs['data-plan-id'] = planId;
  return node;
};
const cards = [card('plan-A'), card('plan-B')];
globalThis.location = { hash: '#/bots/groups/11111111-1111-4111-8111-111111111111' };
globalThis.document = {
  activeElement: null,
  querySelectorAll: () => cards,
  createElement: (tag) => new Element(tag),
};
globalThis.window = { addEventListener() {} };
let poll;
globalThis.setInterval = (fn) => { poll = fn; return 1; };

const calls = [];
let release;
const gate = new Promise((resolve) => { release = resolve; });
const plan = (id, status, executionStatus) => ({
  id, status, revision: 1, currentStep: 0,
  steps: [{ position: 0, botId: 'bot-' + id, task: 'task-' + id, executionId: 'exec-' + id, executionStatus }],
});
const plans = [plan('plan-A', 'done', 'completed'), plan('plan-B', 'running', 'running')];
const src = fs.readFileSync(new URL('../../../apps/web/selfhost-runtime-control.js', import.meta.url), 'utf8');
const { installSelfhostRuntimeControl } = await import('data:text/javascript;base64,' + Buffer.from(src).toString('base64'));
installSelfhostRuntimeControl({ call: async (action, args) => {
  if (action === 'group') return { ok: true, group: { plans } };
  calls.push({ action, input: args[0] });
  if (action === 'planComment') await gate;
  return { ok: true, messageId: 'msg-' + action, plan: { id: 'new-plan' } };
} });
const tick = () => new Promise((resolve) => setImmediate(resolve));
await tick();
await tick();

const panel = (cardNode) => cardNode.children.find((node) => node.attrs['data-selfhost-runtime-control'] !== undefined);
const buttonOf = (panelNode, action) =>
  panelNode.children.find((node) => node.dataset.runtimeAction === action);
for (const [index, id] of ['plan-A', 'plan-B'].entries()) {
  assert.equal(panel(cards[index]).attrs['data-selfhost-runtime-control'], id);
}
assert.match(panel(cards[0]).querySelector('[data-runtime-status]').textContent, /completed/);
assert.equal(buttonOf(panel(cards[0]), 'pause').hidden, true);
assert.match(panel(cards[1]).querySelector('[data-runtime-status]').textContent, /running/);
assert.equal(buttonOf(panel(cards[1]), 'pause').hidden, false);

buttonOf(panel(cards[1]), 'pause').onclick();
await tick();
await tick();
assert.deepEqual(calls.filter((call) => call.action === 'executionControl'),
  [{ action: 'executionControl', input: { groupId: '11111111-1111-4111-8111-111111111111', executionId: 'exec-plan-B', action: 'pause' } }]);
assert.equal(panel(cards[0]).querySelector('[data-runtime-status]').textContent, 'completed');

const input = panel(cards[1]).querySelector('[data-runtime-interject]');
input.value = 'note-1';
input.oninput();
buttonOf(panel(cards[1]), 'interject').onclick();
input.value = 'note-2';
input.oninput();
buttonOf(panel(cards[1]), 'interject').onclick();
assert.equal(input.value, 'note-2', 'second draft is kept while the first send is in flight');
release();
for (let i = 0; i < 20 && calls.filter((call) => call.action === 'planComment').length < 2; i += 1) await tick();
const notes = calls.filter((call) => call.action === 'planComment');
assert.deepEqual(notes.map((call) => call.input.text), ['note-1', 'note-2'], 'both fast notes delivered in order');
assert.ok(notes.every((call) => call.input.planId === 'plan-B'), 'notes bind to card B plan');

buttonOf(panel(cards[0]), 'reopen').onclick();
for (let i = 0; i < 20 && calls.filter((call) => call.action === 'planAction').length < 1; i += 1) await tick();
const sent = calls.find((call) => call.action === 'send');
assert.equal(sent.input.mentions.botIds[0], 'bot-plan-A', 'reopen A uses A bot');
assert.equal(calls.filter((call) => call.action === 'executionControl').length, 1, 'B-only control');
process.stdout.write(JSON.stringify({ ok: true, panels: cards.map((node) => panel(node).attrs['data-selfhost-runtime-control']),
  notes: notes.map((call) => call.input.text), reopenBot: sent.input.mentions.botIds[0] }) + '\n');
