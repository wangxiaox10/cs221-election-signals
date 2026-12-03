// Election dashboard Worker entry point (#13, #27). Only the default export lives here: workerd
// treats every named export of the main module as an entrypoint. The API is in ./signup.js.
import { handle } from "./signup.js";

export default {
  fetch: (request, env) => handle(request, env),
};
