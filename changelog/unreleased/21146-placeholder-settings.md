---
type: fix
scope: backend
issue: 21146
---
The check for unfilled `YOUR_*` values also reads the settings in effect, so a tool or a start that does not load its `.env` file into the environment is stopped by it as well.
