---
type: fix
scope: backend
issue: 22304
---
Agent prompts list only tools that can be run in chat. Each tool record now says whether it can, and the assistant's self-model query shows it for a tool that cannot. Chat's own prompt is unchanged.
