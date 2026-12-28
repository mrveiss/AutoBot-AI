---
type: fix
scope: config
issue: 23721
---
Saving web research settings, rolling back an agent's configuration and changing the selected language model no longer lose the change when another request reloads the configuration at the same moment. If writing the settings file fails, the unsaved values are dropped and cannot be written by a later, unrelated save. If the second of the two files cannot be written while changing the selected language model, the first is put back, so the model reported as failed does not take effect. Saving inference optimization settings works again; it always answered with an error. A generated JWT signing secret is no longer recorded as a settings change, so it cannot end up in the settings file; the log now says it is temporary and lost on restart. Switching the LLM provider at runtime lasts until a restart, as before, and no longer leaves an unused entry in the settings file.
