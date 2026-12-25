---
type: fix
scope: llm
issue: 22652
---
An AI provider set up with a run's own settings now uses only the credentials in those settings. A run that relied on the system's key or sign-in for a custom OpenAI-compatible provider must now supply its own. Vertex AI can no longer be used through a run's own settings, because they carry no Google credentials.
