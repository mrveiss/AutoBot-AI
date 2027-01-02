---
type: feat
scope: analytics
issue: 20491
---
Codebase Analytics shows the last finished results when it is opened, for another source and on "Refresh All", with when each was made and whether the source was synced after it. A result made on the open page stays on "Refresh All". The Refresh button of the code intelligence section reads the stored findings again. A run that is still going when the page is opened again is followed until it ends, and the last full pattern analysis is shown. Codebase Analytics keeps the last finished result of each analysis for each code source, for 90 days by default (`AUTOBOT_LAST_ANALYSIS_RESULT_TTL_SECONDS`), and removes it together with the source. `GET /api/analytics/codebase/last-results/{section}` returns it without scanning. The dependency, import tree, duplicate, security score and bug prediction reads serve the last finished result while a newer run is going or after it failed, and say so in `latest_run`. A result above `AUTOBOT_LAST_ANALYSIS_RESULT_MAX_BYTES` is not kept, and the read says it was too large. A kept result that cannot be shown names the reason.
