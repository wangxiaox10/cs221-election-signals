// Election dashboard Worker entry point (#13, #27, #28, #30). Only the default export lives here:
// workerd treats every named export of the main module as an entrypoint. The API is in
// ./signup.js (signup, confirmation, routing), ./unsubscribe.js (unsubscribe, purge) and
// ./digest.js (edition upload, sending, bounces).
import { handle } from "./signup.js";
import { purge } from "./unsubscribe.js";
import { sendPending } from "./digest.js";

const PURGE_CRON = "23 3 * * *";   // must match wrangler.jsonc

export default {
  fetch: (request, env, ctx) => handle(request, env, ctx ? { waitUntil: (p) => ctx.waitUntil(p) } : {}),
  async scheduled(controller, env) {
    const now = new Date(controller.scheduledTime || Date.now());
    if (!controller.cron || controller.cron === PURGE_CRON) {
      console.log(`purge: ${JSON.stringify(await purge(env, now))}`);    // counts only
    }
    const sent = await sendPending(env, {}, now);
    if (sent.sent || sent.retry || sent.failed || sent.cancelled.length || sent.done.length) {
      console.log(`send: ${JSON.stringify(sent)}`);                       // counts and edition ids only
    }
  },
};
