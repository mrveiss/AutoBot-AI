---
type: fix
scope: backend
issue: 23169
---
The Gemini Live, ElevenLabs Conversational and Ultravox realtime voice providers now report "configured" only when the System vault (the secrets page) holds their key: `GEMINI_API_KEY`, `ELEVENLABS_API_KEY` or `ULTRAVOX_API_KEY`. They no longer read it from the environment. These names are now hydrated from the vault at startup, so a key saved on the secrets page is seen. If the vault cannot be read, the provider reports "not configured" instead of failing. A key that is set only in the environment can be moved into the vault with the provider-key migration action. These providers still refuse a connection until their upstream handshake is wired.
