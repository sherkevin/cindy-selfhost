import {mkdirSync, writeFileSync} from "node:fs";

// Drive the S03 controls through the normal preview Web task list.
// Logs in with the pairing code, opens the visible group, then clicks the task
// controls in the task list. No runtime-control URL is used.

const args = Object.fromEntries(process.argv.slice(2).map((value, index, all) =>
  index % 2 === 0 ? [value.replace(/^--/, ""), all[index + 1]] : null).filter(Boolean));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
console.error("preview-driver: create target");
const target = await (await fetch(args.cdp + "/json/new?" + encodeURIComponent(args.url), {method: "PUT"})).json();
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
let sequence = 0;
const pending = new Map();
socket.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    pending.get(message.id)(message);
    pending.delete(message.id);
  }
};
function send(method, params = {}) {
  return new Promise(resolve => {
    const id = ++sequence;
    pending.set(id, resolve);
    socket.send(JSON.stringify({id, method, params}));
  });
}
async function evaluate(expression) {
  const reply = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (reply.result?.exceptionDetails) throw new Error(JSON.stringify(reply.result.exceptionDetails));
  return reply.result?.result?.value;
}
async function waitFor(expression, timeout, label) {
  console.error("preview-driver: wait " + label);
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await sleep(150);
  }
  throw new Error("timed out waiting for " + label);
}
const taskState = 'document.querySelector("[data-task-state]")?.textContent || ""';
async function screenshot(name) {
  if (!args.shots) return;
  mkdirSync(args.shots, {recursive: true});
  const shot = await send("Page.captureScreenshot", {format: "png"});
  writeFileSync(args.shots + "/" + name + ".png", Buffer.from(shot.result.data, "base64"));
}
try {
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Page.navigate", {url: args.url});
  await waitFor('!!document.getElementById("code")', 30000, "normal login page");
  await evaluate(`document.getElementById("code").value = ${JSON.stringify(args.code)}; document.getElementById("loginButton").click()`);
  await waitFor('!!document.querySelector("[data-group=\\"' + args.room + '\\"]")', 60000, "visible group row");
  await evaluate('document.querySelector("[data-group=\\"' + args.room + '\\"]").click()');
  await waitFor('!!document.querySelector("[data-pause]")', 60000, "task row controls");
  await evaluate('document.querySelector("[data-pause]").click()');
  await waitFor('document.querySelector("[data-task-state]").textContent.includes("(paused)")', 60000, "paused task");
  const paused = await evaluate(taskState);
  await screenshot("paused");
  for (let index = 0; index < 7; index++) {
    await evaluate(`document.querySelector("[data-interject-input]").value = "seven notes interjection ${index}"; document.querySelector("[data-interject]").click()`);
    await sleep(120);
  }
  await evaluate('document.querySelector("[data-resume]").click()');
  await waitFor('document.querySelector("[data-task-state]").textContent.startsWith("completed")', 120000, "completed task");
  await waitFor('document.getElementById("messages").textContent.includes("INTERJECTION_SEEN")', 60000, "interjection answer");
  const answerSeen = await evaluate('document.getElementById("messages").textContent');
  await screenshot("completed");
  await evaluate('document.querySelector("[data-reopen]").click()');
  await waitFor('!!document.querySelector("[data-pause]")', 60000, "reopened task controls");
  await waitFor('document.querySelector("[data-task-state]").textContent.includes("running")', 60000, "reopened running task");
  await evaluate('document.querySelector("[data-pause]").click()');
  await waitFor('document.querySelector("[data-task-state]").textContent.includes("(paused)")', 60000, "second pause");
  await evaluate('document.querySelector("[data-stop]").click()');
  await waitFor('document.querySelector("[data-task-state]").textContent.includes("cancelled")', 60000, "stopped task");
  const stopped = await evaluate(taskState);
  await screenshot("stopped");
  process.stdout.write(JSON.stringify({ok: true, paused, stopped,
    interjectionSeen: answerSeen.includes("INTERJECTION_SEEN")}) + "\n");
  socket.close();
} catch (error) {
  let state = "";
  try { state = await evaluate(taskState); } catch {}
  process.stdout.write(JSON.stringify({ok: false, error: String(error), state}) + "\n");
  process.exitCode = 1;
}
