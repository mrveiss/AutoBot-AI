---
type: fix
scope: backend
issue: 21146
---
The backend refuses to start with an unfilled `YOUR_*` value also when that value comes from a `.env` file; before, only the environment was checked.
