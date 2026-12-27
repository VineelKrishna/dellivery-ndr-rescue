// Cloudflare Cron Trigger (UTC): 1,11,21,31,41,51 * * 1,12 *
const stopAt = Date.parse("2027-02-01T00:00:00+05:30");
const probe = "https://dellivery-ndr-rescue-03ox.onrender.com/api/live";

export default {
  async scheduled(event) {
    if (Date.now() >= stopAt || event.scheduledTime >= stopAt) return;
    const response = await fetch(probe, { redirect: "error", cache: "no-store" });
    if (response.status !== 200) throw new Error("Probe HTTP " + response.status);
    const data = await response.json();
    if (data.status !== "ok" || data.eval_enabled !== true) {
      throw new Error("Evaluator unavailable");
    }
    console.log("Evaluator online");
  },
  async fetch() {
    return new Response("Scheduled checks only", { status: 404 });
  }
};
