// Election dashboard Worker entry point (#13, #27, #28). Only the default export lives here: workerd
// treats every named export of the main module as an entrypoint. The API is in ./signup.js
// (signup, confirmation, routing) and ./unsubscribe.js (unsubscribe and the daily purge).
import { handle } from "./signup.js";
import { purge } from "./unsubscribe.js";

export default {
  fetch: (request, env) => handle(request, env),
  async scheduled(controller, env) {
    const result = await purge(env, new Date(controller.scheduledTime || Date.now()));
    console.log(`purge: ${JSON.stringify(result)}`);   // counts only
  },
};
