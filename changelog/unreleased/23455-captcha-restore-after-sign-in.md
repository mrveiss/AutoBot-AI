---
type: fix
scope: frontend
issue: 23455
---
The pending-CAPTCHA restore (#22215) now runs when the user signs in, not when the notification mounts. Before, `GET /api/captcha/pending` was called on the public login route, its 401 raised a "could not be checked" banner that stayed after sign-in, and a CAPTCHA pending at sign-in was never shown. `useCaptchaStatus` now watches `userStore.isAuthenticated` (the same idiom as `App.vue` and `NavIconCluster`): it loads on the signed-in transition, clears the restore state and makes no call when signed out, and treats a 401 as "not signed in" rather than a failed restore.
