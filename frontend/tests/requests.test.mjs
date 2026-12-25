import test from "node:test";
import assert from "node:assert/strict";
import {
  clearSubmittedDraft,
  restoreDraft,
  PreviewRequests,
} from "../src/features/chat/requests.ts";

test("retry and cancellation preserve a newer draft", () => {
  assert.equal(clearSubmittedDraft(" first ", "first"), "");
  assert.equal(clearSubmittedDraft("next", "first"), "next");
  assert.equal(restoreDraft("next", "first"), "next");
  assert.equal(restoreDraft("", "first"), "first");
});

test("only the latest preview can update the dialog", async () => {
  const previews = new PreviewRequests();
  const shown = [];
  const load = (request) =>
    previews.load(
      request,
      (text) => shown.push(text),
      () => shown.push("error"),
    );
  const old = Promise.withResolvers();
  const pending = load(() => old.promise);
  await load(async () => "new");
  old.resolve("old");
  await pending;
  const late = load(async () => {
    throw Error("cancelled");
  });
  previews.cancel();
  await late;
  assert.deepEqual(shown, ["new"]);
});
