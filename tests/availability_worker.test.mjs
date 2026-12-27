import assert from "node:assert/strict";
import test from "node:test";
import worker from "../scripts/availability_worker.mjs";

const cutoff = Date.parse("2027-01-31T18:30:00Z");
const event = { scheduledTime: cutoff - 1000 };

test("scheduled checks use only the public liveness endpoint", async t => {
  t.mock.method(Date, "now", () => event.scheduledTime);
  const probe = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "https://dellivery-ndr-rescue-03ox.onrender.com/api/live");
    assert.deepEqual(options, { redirect: "error", cache: "no-store" });
    return Response.json({ status: "ok", eval_enabled: true });
  });
  assert.equal((await worker.fetch()).status, 404);
  assert.equal(probe.mock.callCount(), 0);
  await worker.scheduled(event);
  assert.equal(probe.mock.callCount(), 1);
});

test("the deadline covers both the scheduled time and delayed runs", async t => {
  const now = t.mock.method(Date, "now", () => event.scheduledTime);
  const probe = t.mock.method(globalThis, "fetch", () => assert.fail("late probe"));
  await worker.scheduled({ scheduledTime: cutoff });
  now.mock.mockImplementation(() => cutoff);
  await worker.scheduled(event);
  assert.equal(probe.mock.callCount(), 0);
});

test("unavailable or disabled evaluators fail the scheduled event", async t => {
  t.mock.method(Date, "now", () => event.scheduledTime);
  const probe = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 503 }));
  await assert.rejects(worker.scheduled(event), /Probe HTTP 503/);
  probe.mock.mockImplementation(async () => Response.json({ status: "ok", eval_enabled: false }));
  await assert.rejects(worker.scheduled(event), /Evaluator unavailable/);
  probe.mock.mockImplementation(async () => new Response("<html>Starting</html>"));
  await assert.rejects(worker.scheduled(event), SyntaxError);
});
