---
type: feat
scope: plugins
issue: 17459
---

A package's declared capabilities are now checked and recorded: hooks that carry content, its tools' runs, outbound HTTP, the credential resolver and the base's registries answer only a package that is granted the capability. A plugin that is not shipped with AutoBot and has not been approved by an administrator loses these until it declares and is approved for them. Changing what every caller of the model service shares needs `agent:admin`. An approval survives a disable and is deleted on reinstall, or on unload by the worker that holds the package; a changed declaration is granted nothing until approved again; approving and forgetting are audited. SDK 1.1.
