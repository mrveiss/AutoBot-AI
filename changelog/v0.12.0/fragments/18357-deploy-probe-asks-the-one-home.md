---
type: fix
scope: deploy
issue: 18357
---
The update step that checks whether the deployed embedding model can embed now asks the deployed code which Ollama server the backend's env file names, so it follows the same precedence as the backend. On a host whose deployed code is older than this change, the check may go unanswered once; the model is then kept. The shell configuration loader and the distributed health-check, status and coordinator scripts now check and show the same address, say when it is unknown, and no longer start a local Ollama then. The shell configuration library no longer exports its default Ollama host and port to child processes, and the Python diagnostic and analysis scripts use the configured Ollama address instead of this machine's. The knowledge base now embeds and generates on the configured Ollama server unless its own LlamaIndex endpoint is set; a host that names a remote server needs the embedding model on that server. The coordinator script starts a local Ollama only for a loopback address where nothing listens.
