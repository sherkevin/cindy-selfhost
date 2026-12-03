// Drive the S03 control adapter in headless Chromium over the DevTools protocol.
// Node 24 supplies the global WebSocket; no package installation is needed.

const args = Object.fromEntries(process.argv.slice(2).map((value, index, all) =>
  index % 2 === 0 ? [value.replace(/^--/, ""), all[index + 1]] : null).filter(Boolean));
const cdp = args.cdp;
const url = args.url;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

console.error("driver: creating target");
const target = await (await fetch(cdp + "/json/new?" + encodeURIComponent(url), {method: "PUT"})).json();
console.error("driver: target " + target.id);
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.onopen = resolve;
  socket.onerror = reject;
});
console.error("driver: connected");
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
  const reply = await send("Runtime.evaluate", {
    expression, awaitPromise: true, returnByValue: true,
  });
  if (reply.result?.exceptionDetails) {
    throw new Error(JSON.stringify(reply.result.exceptionDetails));
  }
  return reply.result?.result?.value;
}
async function waitFor(expression, timeout, label) {
  console.error("driver: wait " + label);
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await sleep(150);
  }
  throw new Error("timed out waiting for " + label);
}

try {
  await send("Page.enable");
  await send("Runtime.enable");
  console.error("driver: navigate");
  await send("Page.navigate", {url});
  await waitFor('!!document.getElementById("status")', 60000, "adapter DOM");
  const status = () => evaluate('document.getElementById("status").textContent');
  await waitFor('document.getElementById("status").textContent === "running"', 60000, "first running task");
  await evaluate('document.getElementById("pause").click()');
  // Add the interjection while the paused turn is still finishing, then wait for
  // the adapter to show the paused state and resume it.
  await evaluate('document.getElementById("interject").value = "UI interjection"; document.getElementById("send").click()');
  await waitFor('document.getElementById("paused").textContent.includes("paused")', 60000, "paused state");
  const paused = await status();
  await evaluate('document.getElementById("resume").click()');
  await waitFor('document.getElementById("status").textContent === "completed"', 120000, "plan completion");
  await waitFor('document.getElementById("answer").textContent.includes("INTERJECTION_SEEN")', 60000,
                "interjection answer");
  const answer = await evaluate('document.getElementById("answer").textContent');
  await evaluate('document.getElementById("reopen").click()');
  await waitFor('document.getElementById("status").textContent === "running"', 60000, "reopened task");
  await evaluate('document.getElementById("pause").click()');
  await waitFor('document.getElementById("paused").textContent.includes("paused")', 60000, "second pause");
  await evaluate('document.getElementById("stop").click()');
  await waitFor('document.getElementById("status").textContent === "cancelled"', 60000, "stopped task");
  const stopped = await status();
  process.stdout.write(JSON.stringify({ok: true, paused, answer, stopped}) + "\n");
  socket.close();
} catch (error) {
  try {
    process.stdout.write(JSON.stringify({ok: false, error: String(error), status: await evaluate(
      'document.getElementById("status").textContent')}) + "\n");
  } catch {
    process.stdout.write(JSON.stringify({ok: false, error: String(error)}) + "\n");
  }
  process.exitCode = 1;
}
