---
type: feat
scope: plugins
issue: 18015
---

A package can serve HTTP routes: it declares them in its manifest and the base serves them under `/api/packages/{name}/`, signing the caller in and applying the declared access (admin by default). Registering a route needs `network:inbound`. A package that declares routes is recorded as disabled when it is unloaded. `hello-plugin` serves `GET /api/packages/hello-plugin/greeting`. SDK 1.2. `GET /api/plugins/discover` says whether each package is enabled (`null` while the enable table cannot be read), and nginx passes package paths to the backend even when they end like a static file.
