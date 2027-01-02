---
type: fix
scope: chat
issue: 23508
---
A chat turn whose LLM call runs past the per-call cap (`AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS`) is now logged as `Chat LLM call timed out`, naming the cap and its value, and the user gets the timeout message instead of the generic error. The turn's own deadline is still told apart by `deadline_expired`, and a plain inner `TimeoutError` still takes the generic branch (#21938).
