---
type: fix
scope: secrets
issue: 24485
---
A private key, or a password or token with characters such as `../` or `;rm`, can now be saved and changed as a secret: on the Secrets page, as a company secret, as your own provider API key, as a connector or external tool server credential, and as the WhatsApp app secret or verify token. A connection string and a workflow secret are still checked. A person whose password holds such characters, or ends in `--`, can sign in, sign up, change or reset it, and use it on a protected share link. Every other field and every other route is checked as before, and the size limit is unchanged. A repository token is encoded in the clone address.
