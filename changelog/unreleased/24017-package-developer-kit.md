---
type: feat
scope: plugins
issue: 24017
---

A developer can create, test and install a module, extension or plugin from outside this repository: `python -m autobot_shared.plugin_sdk.new_package`, with a stated public SDK surface and version promise (#24017).

The plugin loader now imports a package only from its own directory: an `entry_point` whose import would run code elsewhere is refused, as is a package whose directory is not known.
