---
type: fix
scope: llm
issue: 22417
---
Bedrock is registered only when credentials are found (vault or the AWS credential chain), so a keyless host outside AWS no longer lists it. Credentials added later need a restart to take effect.
