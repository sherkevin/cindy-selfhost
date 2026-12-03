// Drive the S03 controls injected into the original renderer task detail.
// Logs in with the Host pairing link, opens the ordinary room URL, and clicks
// the controls inside the original plan/task card rendered by the upstream app.

import {mkdirSync, writeFileSync} from "node:fs";

const args = Object.fromEntries(process.argv.slice(2).map((value, index, all) =>
  index % 2 === 0 ? [value.replace(/^--/, ""), all[index + 1]] : null).filter(Boolean));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const target = await (await fetch(args.cdp + "/json/new?" + encodeURIComponent(args.pair), {method: "PUT"})).json();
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
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await sleep(200);
  }
  throw new Error("timed out waiting for " + label);
}
async function screenshot(name) {
  if (!args.shots) return;
  mkdirSync(args.shots, {recursive: true});
  const shot = await send("Page.captureScreenshot", {format: "png"});
  writeFileSync(args.shots + "/" + name + ".png", Buffer.from(shot.result.data, "base64"));
}
const panelStatus = 'document.querySelector("[data-selfhost-runtime-control]")?.textContent || ""';
try {
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Page.navigate", {url: args.pair});
  await sleep(2500);
  await send("Page.navigate", {url: args.room});
  await waitFor('!!document.querySelector("[data-testid=\\"bot-group-plan\\"]")', 90000, "original plan card");
  await waitFor('!!document.querySelector("[data-selfhost-runtime-control]")', 60000, "runtime controls");
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("running")', 60000, "running task");
  await screenshot("running");
  await evaluate('document.querySelector("[data-runtime-action=\\"pause\\"]").click()');
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("(paused)")', 60000, "paused task");
  const paused = await evaluate(panelStatus);
  await screenshot("paused");
  for (let index = 0; index < 7; index++) {
    await evaluate('document.querySelector("[data-runtime-interject]").value = "seven notes interjection ' + index + '"; document.querySelector("[data-runtime-action=\\"interject\\"]").click()');
    await sleep(150);
  }
  await evaluate('document.querySelector("[data-runtime-action=\\"resume\\"]").click()');
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("completed")', 120000, "completed plan");
  const completed = await evaluate(panelStatus);
  await screenshot("completed");
  await evaluate('document.querySelector("[data-runtime-action=\\"reopen\\"]").click()');
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("running")', 120000, "reopened task");
  await evaluate('document.querySelector("[data-runtime-action=\\"pause\\"]").click()');
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("(paused)")', 60000, "second pause");
  await evaluate('document.querySelector("[data-runtime-action=\\"stop\\"]").click()');
  await waitFor('document.querySelector("[data-selfhost-runtime-control]").textContent.includes("cancelled")', 60000, "stopped task");
  const stopped = await evaluate(panelStatus);
  await screenshot("stopped");
  process.stdout.write(JSON.stringify({ok: true, paused, completed, stopped}) + "\n");
  socket.close();
} catch (error) {
  let state = "";
  try { state = await evaluate(panelStatus); } catch {}
  process.stdout.write(JSON.stringify({ok: false, error: String(error), state}) + "\n");
  process.exitCode = 1;
}
