---
type: fix
scope: deploy
issue: 18357
---
The update step that checks whether the deployed embedding model can embed now asks the deployed code which Ollama server the backend's env file names, so it follows the same precedence as the backend. On a host whose deployed code is older than this change, the check may go unanswered once; the model is then kept.
