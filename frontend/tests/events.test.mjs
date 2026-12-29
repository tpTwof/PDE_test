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
const delta = (part_no, attempt, seq) =>
  frame("delta", { part_no, attempt, seq, delta: "字" });
for (const live of [true, false]) {
  for (const count of [4, 5, 6, 7, 8, 9]) {
    test(`${live ? "live" : "replay"} with ${count} targets`, async (t) => {
      const targets = Array.from({ length: count }, (_, i) => i + 1);
      const progress = live
        ? frame("status", { label: "检索", part_count: count }) +
          targets.map((n) => delta(n, 1, 1)).join("")
        : "";
      const response = collect(
        t,
        start +
          progress +
          targets
            .map((n) => frame("part", { part_no: n, text: "结果" }))
            .join("") +
          frame("done", { turn_id: "t", part_count: count }),
      );
      if (count > 8) return assert.rejects(response, /格式/);
      const events = await response;
      assert.deepEqual(
        events.filter((e) => e.event === "part").map((e) => e.data.part_no),
        targets,
      );
      assert.equal(events.at(-1).event, "done");
    });
  }
}
for (const n of [0, 1.5, "4", 9]) {
  test(`reject invalid delta part ${JSON.stringify(n)}`, async (t) => {
    await assert.rejects(collect(t, start + delta(n, 1, 1)), /分段/);
  });
}
test("interleaved streams reset only one answer, discard stale chunks", async (t) => {
  const reset = frame("status", {
    part_no: 1,
    attempt: 2,
    reset: true,
    state: "retry",
    label: "正在修正",
  });
  const events = await collect(
    t,
    start +
      delta(2, 1, 1) +
      delta(1, 1, 1) +
      reset +
      delta(1, 1, 2) +
      delta(1, 2, 1) +
      delta(1, 2, 1) +
      part +
      frame("part", { part_no: 2, text: "第二问" }) +
      frame("done", { turn_id: "t", part_count: 2 }),
  );
  assert.deepEqual(
    events
      .filter((e) => e.event === "delta")
      .map((e) => [e.data.part_no, e.data.attempt]),
    [
      [2, 1],
      [1, 1],
      [1, 2],
    ],
  );
});
test("reject missing delta", async (t) =>
  assert.rejects(collect(t, start + delta(1, 1, 2) + part + done), /增量/));

test("verification retry keeps the generation attempt and ignores late text", async (t) => {
  const retry = frame("status", {
    stage: "verifying",
    state: "retry",
    attempt: 1,
    part_no: 1,
    reset: false,
    label: "正在重新核验",
  });
  const events = await collect(
    t,
    start +
      delta(1, 1, 1) +
      retry +
      retry +
      delta(1, 1, 2) +
      delta(2, 1, 1) +
      part +
      frame("part", {
        part_no: 2,
        reason_code: "generation_timeout",
        text: "原文",
      }) +
      frame("done", {
        turn_id: "t",
        part_count: 2,
        active_clarification_ids: ["c2"],
      }),
  );
  assert.deepEqual(
    events.filter((e) => e.event === "delta").map((e) => e.data.part_no),
    [1, 2],
  );
  assert.equal(events.filter((e) => e.event === "status").length, 1);
  assert.equal(events.at(-2).data.reason_code, "generation_timeout");
  assert.deepEqual(events.at(-1).data.active_clarification_ids, ["c2"]);
});

test("reject changing part count and non-positive sequence", async (t) => {
  const progress = (part_count) =>
    frame("status", { part_count, label: "检索" });
  await t.test("count", async (sub) =>
    assert.rejects(
      collect(sub, start + progress(2) + progress(1) + part + done),
      /分段/,
    ),
  );
  await t.test("seq", async (sub) =>
    assert.rejects(collect(sub, start + delta(1, 1, 0) + part + done), /增量/),
  );
});
test("stop discards buffered events in the same read", async (t) => {
  const ctrl = new AbortController();
  t.mock.method(
    globalThis,
    "fetch",
    async () =>
      new Response(start + delta(1, 1, 1) + part + done, {
        headers: { "X-Request-ID": "r" },
      }),
  );
  const events = createTurn({ question: "停止" }, "key", ctrl.signal);
  assert.equal((await events.next()).value.event, "start");
  ctrl.abort();
  await assert.rejects(events.next(), { name: "AbortError" });
});

test("429 shows wait seconds without retrying the submission", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async () =>
    Response.json(
      { message: "提问次数已达上限" },
      { status: 429, headers: { "Retry-After": "17" } },
    ),
  );
  await assert.rejects(
    Array.fromAsync(
      createTurn({ question: "问题" }, "k", new AbortController().signal),
    ),
    { status: 429, message: "提问次数已达上限，请在 17 秒后重试" },
  );
  assert.equal(request.mock.callCount(), 1);
});
