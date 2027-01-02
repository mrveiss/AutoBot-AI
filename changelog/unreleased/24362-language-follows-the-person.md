---
type: fix
scope: i18n
issue: 24362
---
The interface language a person chooses is now kept with their own preferences, next to the appearance settings, and shows after they sign in on another device. Someone who never chose one keeps the browser's language, except on a device that still holds English stored by an earlier version, and another person signing in on the same browser does not get the previous person's language. The choice no longer reads or writes the personality profile, which is shared by the whole installation and sets the language the assistant answers in. A language chosen before this change stays on that device; choosing it again stores it with the account.
