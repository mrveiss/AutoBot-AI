---
type: feat
scope: voice
issue: 23066
---
Speech output can go to an OpenAI-compatible speech server that an administrator names on the SLM speech page: address, model, voices with a default one, and languages. Nothing of it is built in, it is never chosen for you, and nothing falls back to or from it. **The text spoken with it is sent to that server.** A key is optional, stored on AutoBot as `OPENAI_COMPATIBLE_TTS_API_KEY`. The address follows the same rules as the speech server that recognises speech. AutoBot neither prices nor counts the characters sent.
