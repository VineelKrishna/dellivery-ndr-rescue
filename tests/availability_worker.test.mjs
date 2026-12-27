import assert from "node:assert/strict";
import test from "node:test";
import worker from "../scripts/availability_worker.mjs";

const cutoff = Date.parse("2027-01-31T18:30:00Z");
const event = { scheduledTime: cutoff - 1000 };

test("scheduled checks use only the public liveness endpoint", async t => {
  t.mock.method(Date, "now", () => event.scheduledTime);
  const probe = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "https://dellivery-ndr-rescue-03ox.onrender.com/api/live");
    assert.equal(options.redirect, "error");
    assert.equal(options.cache, "no-store");
    assert.equal(options.headers.Accept, "application/json");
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
  assert.equal(probe.mock.callCount(), 3);
});

test("cold starts retry once and never bypass the deadline", async t => {
  let now = cutoff - 600000;
  t.mock.method(Date, "now", () => now);
  const delay = t.mock.method(globalThis, "setTimeout", (resolve, ms) => {
    assert.equal(ms, 30000);
    now += ms;
    resolve();
  });
  const probe = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 502 }));
  probe.mock.mockImplementationOnce(async () => Response.json({ status: "ok", eval_enabled: true }), 1);
  const cron = { scheduledTime: now, noRetry: t.mock.fn() };
  await worker.scheduled(cron);
  assert.equal(probe.mock.callCount(), 2);
  assert.equal(cron.noRetry.mock.callCount(), 1);
  await assert.rejects(worker.scheduled(cron), /Probe HTTP 502/);
  assert.equal(probe.mock.callCount(), 4);
  assert.equal(delay.mock.callCount(), 2);
  delay.mock.mockImplementation(resolve => { now = cutoff; resolve(); });
  await worker.scheduled(cron);
  assert.equal(probe.mock.callCount(), 5);
});

test("only temporary failures get a second attempt", async t => {
  const cron = { scheduledTime: cutoff - 600000 };
  t.mock.method(Date, "now", () => cron.scheduledTime);
  const delay = t.mock.method(globalThis, "setTimeout", resolve => resolve());
  const probe = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 403 }));
  await assert.rejects(worker.scheduled(cron), /Probe HTTP 403/);
  probe.mock.mockImplementation(async () => Response.json({ status: "ok", eval_enabled: false }));
  await assert.rejects(worker.scheduled(cron), /Evaluator unavailable/);
  assert.equal(delay.mock.callCount(), 0);
  assert.equal(probe.mock.callCount(), 2);

  for (const transient of [
    () => new Response(null, { status: 503 }),
    () => new Response(null, { status: 504 }),
    () => new Response("<html>Starting</html>"),
    () => { throw new TypeError("Connection reset"); }
  ]) {
    probe.mock.mockImplementation(async () => Response.json({ status: "ok", eval_enabled: true }));
    probe.mock.mockImplementationOnce(transient);
    await worker.scheduled(cron);
  }
  assert.equal(delay.mock.callCount(), 4);
  assert.equal(probe.mock.callCount(), 10);
});
