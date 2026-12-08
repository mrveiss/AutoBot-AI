---
type: fix
scope: security
issue: 22378
pr: 22376
---
The development-speedup routes (`/api/dev-speedup/*`) now require an administrator: they index and read the platform source tree, so a signed-in non-admin gets 403. The Dev Tools analytics tab and route are admin-only, and a 403 shows a translated message.
