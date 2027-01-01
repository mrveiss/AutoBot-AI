---
type: perf
scope: chat
issue: 22278
---

A chat turn about AutoBot itself gets a short pointer to the self-model query tool instead of the system state in every message, and the chat system prompt offers that tool.
