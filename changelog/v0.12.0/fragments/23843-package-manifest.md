---
type: feat
scope: backend
issue: 23843
---
One plugin manifest now describes a module, an extension or a plugin, with its parent, the base contract version it needs and what it owns. A refused or held package shows its reason in plugin discovery, and a package is on only while its parent is. Two enabled packages that claim the same owned entry are both refused. Plugin discovery, which answered with a server error, answers again.
