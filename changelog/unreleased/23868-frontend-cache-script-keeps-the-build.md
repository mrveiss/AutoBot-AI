---
type: fix
scope: frontend
issue: 23868
---
`clear-all-caches.sh` finds the frontend cache script again, so a run without options can succeed. That script, `autobot-frontend/clear-cache.sh`, now works on its own folder whatever folder it is started from, keeps the build in `dist` that nginx may be serving, and keeps `package-lock.json` with `--full`, so a reinstall uses the pinned versions. Without `--full` it no longer reinstalls the packages, which could break a running dev server. It exits with an error when a step fails or an option is unknown.
