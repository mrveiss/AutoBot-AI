---
type: fix
scope: config
issue: 23721
---
Saving web research settings, rolling back an agent's configuration and changing the selected language model no longer lose the change when another request reloads the configuration at the same moment. If a save fails, the unsaved values are dropped and cannot be written by a later, unrelated save.
