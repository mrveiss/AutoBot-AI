---
type: fix
scope: llm
issue: 23834
---
A cached AI reply is no longer reused when the same provider name points at a different server, or after the provider's default model has changed. Replies made with credentials given for one run, or with a user's own provider sign-in, are not cached. Amazon Bedrock is only partly covered: a region taken from the secrets store or the environment is not told apart. Replies cached before the update are not reused.
