---
type: security
scope: slm
issue: 20744
---
After a rotation of the secrets root key, the sealed credential fields in the SLM's SSO provider config can be re-sealed under the new key, once, behind a human approval. Sign-in reads the stored secrets, not these config fields.
