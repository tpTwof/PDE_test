import test from "node:test";
import assert from "node:assert/strict";
import { createTurn } from "../src/api/stream.ts";

const frame = (event, data) =>
  "event: " + event + "\r\ndata: " + JSON.stringify(data) + "\r\n\r\n";
const start = frame("start", {
  request_id: "r",
  turn_id: "t",
  conversation_id: "c",
});
const part = frame("part", { part_no: 1, text: "测试中文" });
const done = frame("done", { turn_id: "t", part_count: 1 });

async function collect(t, body) {
  t.mock.method(globalThis, "fetch", async (_, req) => {
    assert.equal(req.headers["Idempotency-Key"], "key");
    assert.deepEqual(JSON.parse(req.body), { question: "测试" });
    return new Response(
      new ReadableStream({
        start(ctrl) {
          for (const b of new TextEncoder().encode(body))
            ctrl.enqueue(Uint8Array.of(b));
          ctrl.close();
        },
      }),
      { headers: { "X-Request-ID": "r" } },
    );
  });
  return Array.fromAsync(
    createTurn({ question: "测试" }, "key", new AbortController().signal),
  );
}

test("split UTF8 and CRLF frames", async (t) => {
  const events = await collect(t, start + part + done);
  assert.equal(events[1].data.text, "测试中文");
  assert.deepEqual(
    events.map((x) => x.event),
    ["start", "part", "done"],
  );
});
test("stream failure terminates immediately", async (t) => {
  const events = await collect(
    t,
    start + frame("error", { message: "失败" }) + done,
  );
  assert.equal(events.at(-1).event, "error");
});
test("missing terminal event", async (t) =>
  assert.rejects(collect(t, start + part), /中断/));
test("invalid part order", async (t) =>
  assert.rejects(collect(t, part + done), /格式/));
