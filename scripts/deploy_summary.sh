#!/usr/bin/env bash
# Job summary for .github/workflows/dashboard.yml (#13). Inputs come from the environment:
#   STATUS      publish.py status: ready | paused | archived | invalid | not reached
#   DEPLOY      outcome of the deploy step: success | failure | cancelled | skipped
#   DEPLOY_URL  URL reported by wrangler-action (may be empty)
#   CUTOFF, REASON
#   DIGEST      digest edition id (#29), or the digest step's outcome when none was built
#   SEND        the Worker's answer to the upload (#30): queued, exists, test_sent, sending_disabled…
# Writes to $GITHUB_STEP_SUMMARY (stdout when unset). Exits 1 only when a deploy was attempted
# and didn't succeed, so a successful deployment is reported, and shown, as successful.
set -euo pipefail
out="${GITHUB_STEP_SUMMARY:-/dev/stdout}"
STATUS="${STATUS:-not reached}" DEPLOY="${DEPLOY:-skipped}"
url="${DEPLOY_URL:-https://election.xiaowang.dev}"

code=0
if [ "$STATUS" = "ready" ] && [ "$DEPLOY" = "success" ]; then
  title="✅ Deployed to production"
  note="Live at ${url}."
elif [ "$STATUS" = "ready" ]; then
  title="❌ Deployment to production ${DEPLOY}"
  note="The site validated but the deploy step ended with '${DEPLOY}': the last good dashboard is still online."
  [ "$DEPLOY" = "skipped" ] || code=1
elif [ "$STATUS" = "paused" ] || [ "$STATUS" = "archived" ]; then
  title="⏸️ Not deployed (${STATUS})"
  note="Expected outcome: nothing was deployed and the last published dashboard is still online."
else
  title="❌ Not deployed (${STATUS})"
  note="The run or its validation failed: nothing was deployed and the last good dashboard is still online."
fi

{
  echo "### ${title}"
  echo ""
  echo "- ${note}"
  echo "- data cutoff: ${CUTOFF:-n/a}"
  if [ -n "${REASON:-}" ]; then echo "- reason: ${REASON}"; fi
  if [ -n "${DIGEST:-}" ]; then echo "- digest edition: ${DIGEST}"; fi
  if [ -n "${SEND:-}" ]; then echo "- digest send: ${SEND}"; fi
} >> "$out"
exit "$code"
