---
type: fix
scope: slm
issue: 24267
---
The Backups page now says so when only the list could not be read after an action that worked, shows the server's reason when an action is refused, follows a running backup until it ends, and offers a secrets backup only for nodes with the backend role. The knowledge backup card has a "Try again" while the backup is not started. The OAuth removal is no longer offered with a backup whose time is ahead of the server's clock, and the backup's age is judged again when the proposal is sent.
