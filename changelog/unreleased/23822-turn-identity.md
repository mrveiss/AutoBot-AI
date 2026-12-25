---
type: fix
scope: security
issue: 23822
---
A chat turn now uses only its own signed-in user and company for knowledge facts, the memory summary, past questions and company instructions, also when two users post in one shared chat at the same time. Questions are saved with their owner even when the request body names none, and turns that run through the chat graph are now saved too, under the person who asked. Entries saved earlier without an owner are left as they are.
