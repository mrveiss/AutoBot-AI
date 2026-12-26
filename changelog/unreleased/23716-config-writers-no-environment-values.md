---
type: security
scope: config
issue: 23716
---
Saving a setting, changing the model and rolling a revision back no longer copy values that came only from environment variables, defaults or `settings.json` into `config.yaml` or `settings.json`. A save writes what was changed over what the file holds; a settings page that sends a whole section back stores only the values that differ from what it was shown. A masked secret sent to the settings sync is no longer stored over the real one.

Copies already in either file, such as an old Redis password, are not removed or masked: that needs the approval queue. Comments in `config.yaml` are still lost on a save, as before.

A save or rollback that still holds a redaction mask inside a value is refused and names the key. A new or changed value that contains a mask spelling (`**********`, `***REDACTED***`, `<redacted>`) is refused, free text included. A list item gets its hidden value back by its `id` or `name`, never by its position; where no item matches safely the save is refused. That includes an item whose URL, host or port changed while its secret was left masked: enter the secret again.

The settings sync response no longer returns stored credentials: it lists each changed key with masked values.

Two limits. A value saved from a page that equals the effective one is not pinned, so it follows a later change of the variable or default behind it. Rolling back an old revision can write a non-secret value that came from the environment when the revision was made.

Setting one value by name replaces it: a mapping set to `{}` or to fewer keys loses the others in that file, instead of silently keeping them. A key another layer still supplies comes back on the next load.
