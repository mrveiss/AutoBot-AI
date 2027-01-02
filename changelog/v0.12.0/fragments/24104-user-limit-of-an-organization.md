---
type: fix
scope: user-mgmt
issue: 24104
---
The user limit of an organization now holds: a user beyond it is refused when they are made, activated again or signed in for the first time through single sign-on. Lowering the limit removes nobody.
A directory that switches an account off with the text "False", or names several attributes in one operation without a path, now gets all of it applied.
