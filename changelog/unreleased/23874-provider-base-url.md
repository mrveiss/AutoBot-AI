---
type: fix
scope: llm
issue: 23874
---
Groq and HuggingFace now send to the server set in their base URL setting, and the "no external APIs" switch judges the same address the provider calls. A HuggingFace token stored on the system, or a sign-in token, is not sent to a server set this way. Vertex AI and Amazon Bedrock, which take no base URL, are now refused by the switch even if one is set. With the switch on, a health check or a model listing does not contact a refused provider either: it counts as unavailable, and its model list is the built-in one, or empty where there is none. When no provider is left and the switch refused one that the request could have used, the error names the switch. For Groq and HuggingFace the setting is the server root; each adds its own API path.
