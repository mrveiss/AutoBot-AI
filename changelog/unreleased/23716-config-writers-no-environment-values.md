---
type: security
scope: config
issue: 23716
---
Saving a setting, changing the model and rolling a revision back no longer copy values that came only from environment variables, defaults or `settings.json` into `config.yaml` or `settings.json`. A save writes what was changed over what the file holds; a settings page that sends a whole section back stores only the values that differ from what it was shown. A masked secret sent to the settings sync is no longer stored over the real one.

Copies already in either file, such as an old Redis password, are not removed or masked: that needs the approval queue. Comments in `config.yaml` are still lost on a save, as before.
