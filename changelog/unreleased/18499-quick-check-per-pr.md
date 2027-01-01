---
type: chore
scope: ci
issue: 18499
---
The check that runs on one pull request before it joins a landing group now also runs the fast guards, on the merge with the current main. In the nine days before this change, 64 of 157 red groups failed on one of those guards. Its published verdict is `pass` only when the tests and the guards both passed.
