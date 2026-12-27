---
type: feat
scope: plugins
issue: 23844
---

Each connection point now has a versioned contract. A package states what it fills in the `provides` of its `plugin.json`, which replaces `connection_points.json`; a package written for a contract version this base does not serve fills nothing, and the reason is shown under Plugins, Discover. A model provider registered by a package is withheld while the package is disabled and removed when it is unloaded, and while the package is disabled or unloaded in a running server, a request that chose it is not answered by another provider. The internal addresses and approval handlers a package registered are removed with it too; the limits on who may decide its approvals stay.
