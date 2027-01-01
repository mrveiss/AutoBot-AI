---
type: fix
scope: frontend
issue: 24512
breaking: false
---
The workflow builder now reconnects its notice socket after a drop, reads the workflow lists again once it is back, and says so when notices are not arriving. It does not retry after a refusal or once you are signed out. A step refused because no judgment could be read now says so in your language instead of showing an internal code.
