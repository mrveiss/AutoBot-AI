---
type: fix
scope: voice
issue: 17736
pr: 23703
---
Realtime voice audio now goes only to a cloud provider that was explicitly chosen; OpenAI is no longer the default or the fallback. Installs that relied on the default have realtime voice unavailable until they set `AUTOBOT_VOICE_REALTIME_PROVIDER=openai` (or an administrator selects the provider). The mode list names the provider that receives the audio.
