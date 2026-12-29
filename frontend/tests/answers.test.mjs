import test from "node:test";
import assert from "node:assert/strict";
import {
  choicesFor,
  noticesFor,
  verified,
} from "../src/features/chat/answers.ts";

test("server selections survive an interlude, expired ones never fall back to text", () => {
  const part = {
    status: "clarify",
    choices: ["甲"],
    clarification: { id: "a", options: [{ id: "b", label: "甲" }] },
  };
  assert.deepEqual(choicesFor(part, ["a"], false), [
    { label: "甲", selection: { clarification_id: "a", option_id: "b" } },
  ]);
  assert.deepEqual(choicesFor(part, [], true), []);
  assert.deepEqual(choicesFor(part, undefined, true), []);
  const old = { status: "clarify", choices: ["乙"] };
  assert.deepEqual(choicesFor(old, undefined, true), [{ label: "乙" }]);
  assert.deepEqual(choicesFor(old, undefined, false), []);
});
test("specific failure replaces legacy label, preserves retrieval warnings", () => {
  const part = {
    status: "evidence_only",
    degraded: ["generation_failed", "reranker_timeout"],
  };
  assert.deepEqual(noticesFor(part), [
    "模型生成异常（展示原文）",
    "精排超时，已使用融合排序",
  ]);
  const notices = noticesFor({ ...part, reason_code: "generation_timeout" });
  assert.equal(notices.length, 2);
  assert.match(notices[0], /超时/);
  assert.equal(notices[1], "精排超时，已使用融合排序");
  assert.deepEqual(
    noticesFor({
      ...part,
      status: "no_evidence",
      degraded: ["generation_failed"],
      reason_code: "generation_timeout",
    }).filter((n) => n.includes("原文")),
    [],
  );
  assert.equal(verified([part]), false);
  assert.equal(verified([{ status: "answered" }, part]), false);
  assert.equal(verified([{ status: "answered" }]), true);
});
