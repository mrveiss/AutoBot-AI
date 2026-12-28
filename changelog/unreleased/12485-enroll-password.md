---
type: feat
scope: slm
issue: 12485
---
Enrolling a node, or recovering the connection to one, asks for an SSH password first. Left empty, the password stored for the node is used; an entered one is used for that run only. The dialog says when enrolling failed or was refused, which was only written to the log before.
