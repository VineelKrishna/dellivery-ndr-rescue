// Cloudflare Cron Trigger (UTC): 1,11,21,31,41,51 * * 1,12 *
const stopAt = Date.parse("2027-02-01T00:00:00+05:30");
const probe = "https://dellivery-ndr-rescue-03ox.onrender.com/api/live";

async function check() {
  const response = await fetch(probe, {
    redirect: "error", cache: "no-store",
    headers: { "Accept": "application/json", "User-Agent": "Dellivery-Availability/1.0" }
  });
  if (response.status !== 200) {
    await response.body?.cancel();
    throw new Error("Probe HTTP " + response.status);
  }
  const data = await response.json();
  if (data.status !== "ok" || data.eval_enabled !== true) throw new Error("Evaluator unavailable");
}

export default {
  async scheduled(event) {
    if (Date.now() >= stopAt || event.scheduledTime >= stopAt) return;
    event.noRetry?.();
    try {
      await check();
    } catch (error) {
      // Allow one retry for a cold start, gateway failure or transport error.
      if (!/^Probe HTTP 50[234]$/.test(error.message) &&
          !(error instanceof SyntaxError || error instanceof TypeError)) throw error;
      if (Date.now() + 30000 >= stopAt) throw error;
      console.warn("Temporary probe failure. Retrying in 30 seconds.");
      await new Promise(resolve => setTimeout(resolve, 30000));
      if (Date.now() >= stopAt) return;
      await check();
    }
    console.log("Evaluator online");
  },
  async fetch() {
    return new Response("Scheduled checks only", { status: 404 });
  }
};
