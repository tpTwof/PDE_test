import { test } from "node:test";
import assert from "node:assert/strict";
import { readEvents } from "../src/api/stream.ts";

function stream(text, chunkSize = 1) {
  const bytes = new TextEncoder().encode(text);
  return new ReadableStream({
    start(controller) {
      for (let i = 0; i < bytes.length; i += chunkSize)
        controller.enqueue(bytes.slice(i, i + chunkSize));
      controller.close();
    },
  });
}
const start =
  'event: start\ndata: {"turn_id":"test","conversation_id":"conversation"}\n\n';
const delta = 'event: delta\ndata: {"part":1,"text":"申请环节"}\n\n';
const done = 'event: done\ndata: {"parts":[]}\n\n';
test("decode UTF-8 across chunks and ignore heartbeat comments", async () => {
  const events = await Array.fromAsync(
    readEvents(
      stream(
        (": keepalive\n\n" + start + delta + done).replaceAll("\n", "\r\n"),
      ),
    ),
  );
  assert.deepEqual(
    events.map((x) => x.event),
    ["start", "delta", "done"],
  );
  assert.equal(events[1].data.text, "申请环节");
});
test("multiple events in one read and stop at done", async () => {
  const events = await Array.fromAsync(
    readEvents(stream(start + delta + done + delta, 2048)),
  );
  assert.equal(events.length, 3);
});
test("reject incomplete answers", async () => {
  await assert.rejects(
    Array.fromAsync(readEvents(stream(start + delta))),
    /回答中断/,
  );
});
test("surface errors after partial text", async () => {
  await assert.rejects(
    Array.fromAsync(
      readEvents(
        stream(
          start +
            delta +
            'event: error\ndata: {"message":"请求失败","request_id":"r2"}\n\n',
        ),
      ),
    ),
    /请求失败.*r2/,
  );
});
