---
type: fix
scope: slm
issue: 15348
---
Role deployments and blue-green deployments now run with a real inventory, so the shared settings reach the deploy play with their normal priority. Before, the play loaded the whole settings file itself, which silently outranked the defaults of every role. A deployment whose shared settings cannot be found is refused instead of running on role defaults.
