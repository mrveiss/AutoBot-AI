---
type: fix
scope: config
issue: 23738
---
Saving settings no longer overwrites `settings.json` or `config.yaml` while the file cannot be loaded (a syntax error, not a mapping, or nested too deeply). The file is left as it is and the save fails with a message naming it; saving works again once the file is repaired. The configuration test command in the guide now fails when a file was not applied. A file that was broken when it was loaded and has been repaired since is loaded before anything is written over it. This also holds after a later load failed on another file, and the message then names that file only. A refused save no longer leaves its values in the running configuration, and the speech provider setting reports the refusal instead of an invalid request.
