---
type: fix
scope: slm
issue: 23965
---
"Renew" and "Rotate" for a self-signed certificate give one that clients can verify, with the names of the old one. For a certificate that a certificate authority signed they now refuse and say why, instead of replacing it with one that no client accepts.
