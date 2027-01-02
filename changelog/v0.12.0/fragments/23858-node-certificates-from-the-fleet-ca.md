---
type: feat
scope: ansible
issue: 23858
---
An update gives each node a certificate signed by the fleet's own CA, so other nodes can check it. The private key stays the same, the old certificate is kept beside the new one, and certificates that AutoBot did not make are left alone. If the new certificate does not verify, or nginx does not accept it, the old one stays in use and the update summary says so.
A certificate from the fleet's CA or from your own is no longer overwritten with a self-signed one shortly before it expires, and where AutoBot renews a self-signed one it keeps a copy of the old certificate and key.
