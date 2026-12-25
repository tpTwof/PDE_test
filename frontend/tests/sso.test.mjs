import test from "node:test";
import assert from "node:assert/strict";
import { resolveSsoError, SSO_ERROR_MESSAGES } from "../src/features/auth/sso.ts";

test("maps known sso_error codes to Chinese messages", () => {
  assert.equal(resolveSsoError("disabled"), SSO_ERROR_MESSAGES.disabled);
  assert.equal(resolveSsoError("state_invalid"), SSO_ERROR_MESSAGES.state_invalid);
  assert.equal(resolveSsoError("cancelled"), SSO_ERROR_MESSAGES.cancelled);
  assert.equal(resolveSsoError("not_enabled"), SSO_ERROR_MESSAGES.not_enabled);
});

test("falls back to generic message for unknown error codes", () => {
  assert.equal(
    resolveSsoError("任意注入文本"),
    SSO_ERROR_MESSAGES.failed,
  );
  assert.equal(resolveSsoError(""), "");
  assert.equal(resolveSsoError(null), "");
});
