import { test } from "node:test";
import assert from "node:assert/strict";
import { loadConfigFromFile } from "vite";
import { fileURLToPath } from "node:url";

test("Vite forwards API requests to the default fastapi dev address and preserves Host", async () => {
  const configPath = fileURLToPath(
    new URL("../vite.config.ts", import.meta.url),
  );
  const { config } = await loadConfigFromFile(
    { command: "serve", mode: "development" },
    configPath,
  );
  const proxy = config.server.proxy["/api"];
  assert.equal(proxy.target, "http://127.0.0.1:8000");
  assert.equal(proxy.changeOrigin, false);
});
