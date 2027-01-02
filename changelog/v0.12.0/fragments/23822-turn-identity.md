---
type: fix
scope: security
issue: 23822
---
A chat turn now uses only its own signed-in user and company for knowledge facts, the memory summary, past questions and company instructions, also when two users post in one shared chat at the same time. Where a chat turn is saved to memory, it is saved with its signed-in owner, also when the request body names none. Entries saved earlier without an owner are left as they are.
