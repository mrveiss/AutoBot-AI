---
type: fix
scope: chat
issue: 23891
---
A chat now answers again after a turn that ended in a model error. Every per-turn value of the chat graph starts fresh with each message, so the inline judge's one retry and the count of unknown tool calls also no longer carry over from earlier turns.
