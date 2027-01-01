---
type: fix
scope: fullstack
issue: 20173
---
The secret audit log now shows user names instead of ids, and lists secret operations only (the removal of duplicate secrets included, now with its own label and filter), so a page is no longer empty while secret entries exist. You can choose the period it shows (the last 30 days by default, or your own dates), the user and action filters work over the whole period, and a log that cannot be read says so instead of looking empty.
