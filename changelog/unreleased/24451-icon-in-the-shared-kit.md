---
type: refactor
scope: frontend
issue: 24451
---
The main app and the admin app now draw their icons from one shared icon set. The shared parts (alerts, notices, dialogs, drawers, menus, checkboxes, the language picker) use it too and look as before. The API settings page of the admin app is its first page on the set; the other admin pages follow.
