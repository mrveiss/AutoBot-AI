---
type: fix
scope: slm
issue: 24021
---
Resyncing a component no longer reports success for a service that was restarted but did not answer in time: the result now says "not confirmed" and names the service. An update is still rolled back only when the service really failed. Services without a health address are now watched for 30 seconds (`AUTOBOT_UNIT_SETTLE_SECONDS`) instead of being looked at once, and a resync that runs in the background is finished only after that check, also when it restarts the SLM backend itself. Such a background resync now also goes back to the previous version when a service really fails, as the direct one already did, and that version is really the previous one: it was copied after the new files had arrived. Two resyncs no longer run at the same time.
