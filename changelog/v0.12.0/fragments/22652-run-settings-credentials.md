---
type: fix
scope: llm
issue: 22652
---
An AI provider set up with a run's own settings now uses only the credentials in those settings, except Amazon Bedrock, which is not changed yet. A run that relied on the system's key or sign-in for OpenAI, Anthropic, Hugging Face or a custom OpenAI-compatible provider must now supply its own. Vertex AI can no longer be used through a run's own settings, because they carry no Google credentials. When a run's settings cannot build a provider, the system's provider of the same name is no longer used in its place.
