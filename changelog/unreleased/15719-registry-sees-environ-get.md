---
type: fix
scope: config
issue: 15719
---
The environment variable check now sees os.environ.get, module constants and local reader functions, and the 101 variables it had missed are registered.
