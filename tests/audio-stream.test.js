const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../web/live.js"), "utf8");

function setup() {
  const sent = [];
  const socket = {readyState:1, send: data => sent.push(data), close: () => { socket.closed = true; }};
  const ctx = {WebSocket:{OPEN:1}, setTimeout(fn,ms){ ctx.timeout=fn; ctx.ms=ms; }, clearTimeout(){}};
  vm.runInNewContext(source.slice(source.indexOf("function finishContinuous("), source.indexOf("function closeRelay(")),ctx);
  return {socket,sent,ctx,c:{ws:socket,continuous:true,running:true}};
}
test("simulation sends its last timestamp before stopping and waits for the reply", async () => {
  const {socket,sent,ctx,c} = setup();
  const result = ctx.finishContinuous(c, 23.125);
  assert.deepEqual(sent, ["23.125","stop"]);
  assert.equal(socket.closed, undefined);
  assert.equal(c.running, false);
  socket.onclose();
  await result;
  assert.ok(socket.closed);
});
test("recording has a bounded wait and other modes do not wait", async () => {
  const {socket,sent,ctx,c} = setup();
  assert.equal(ctx.finishContinuous({...c,continuous:false}),undefined);
  const result = ctx.finishContinuous(c);
  assert.deepEqual(sent, ["stop"]);
  assert.equal(ctx.ms, 6000);
  ctx.timeout();
  await result;
  assert.ok(socket.closed);
});
