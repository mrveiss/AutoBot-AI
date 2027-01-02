---
type: fix
scope: llm
issue: 24527
---
The Claude request optimisation code no longer invents answers or simulates failures. A request is answered by the model or refused, at the rate limit always refused, and old cached placeholder texts are never served. A TodoWrite batch that is not sent is no longer reported as done, and the pending list has a limit.
The Claude sender sends nothing when the provider has been switched away from Anthropic.
