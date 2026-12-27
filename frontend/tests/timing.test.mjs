import test from "node:test";
import assert from "node:assert/strict";
import { turnTiming } from "../src/features/chat/timing.ts";

test("timing follows the first surviving branch and never exports content", (t) => {
  let now = 10;
  t.mock.method(performance, "now", () => now);
  const c = turnTiming(0);
  const send = (part_no, attempt, delta) =>
    c.frame({ event: "delta", data: { part_no, attempt, delta, seq: 1 } });
  send(2, 1, "sensitive");
  c.paint({ 2: "sensitive" }, 2);
  now = 20;
  send(1, 1, "ok");
  c.paint({ 1: "ok" }, 2);
  c.frame({ event: "status", data: { part_no: 2, attempt: 2, reset: true } });
  now = 30;
  send(2, 2, "new");
  c.paint({ 2: "new" }, 2);
  now = 40;
  const r = c.finish("done", [
    { part_no: 1, text: "ok" },
    { part_no: 2, text: "new" },
  ]);
  assert.equal(r.origin.part_no, 2);
  assert.equal(r.first, 10);
  assert.equal(r.retained, 20);
  assert.equal(r.replaced, true);
  assert.equal(r.final, 40);
  assert.ok(!JSON.stringify(r).includes("sensitive"));
});

test("invisible or replaced drafts cannot count as retained", () => {
  const c = turnTiming(performance.now());
  c.frame({
    event: "delta",
    data: { part_no: 1, attempt: 1, seq: 1, delta: "bad" },
  });
  c.paint({ 1: "bad" }, 1);
  const r = c.finish("done", [{ part_no: 1, text: "other" }]);
  assert.equal(r.retained, r.final);
  assert.equal(r.replaced, true);
  const missing = turnTiming(performance.now()).finish("cancelled", []);
  assert.equal(missing.first, undefined);
  assert.equal(missing.retained, undefined);
});

test("recovered turn counts the restored answer paint", (t) => {
  let now = 10;
  t.mock.method(performance, "now", () => now);
  const c = turnTiming(0);
  c.frame({
    event: "delta",
    data: { part_no: 1, attempt: 1, seq: 1, delta: "正文" },
  });
  c.paint({ 1: "正文" }, 1);
  now = 40;
  const r = c.finish("recovered", [{ part_no: 1, text: "正文" }]);
  assert.equal(r.first, 10);
  assert.equal(r.retained, 40);
  assert.equal(r.replaced, true);
});
