---
type: fix
scope: slm
issue: 23436
---
The setup wizard and the add-node dialog no longer fill in an SSH user and port of their own. A field left empty takes the user and port that are configured on the server. The wizard's connection test shows a node that cannot be reached as failed; it showed it as a success before. The setup can go on after a failed test.
