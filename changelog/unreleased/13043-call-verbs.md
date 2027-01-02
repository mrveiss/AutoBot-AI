---
type: fix
scope: analytics
issue: 13043
---
The codebase analytics scanner reads the HTTP method of a frontend call over the whole statement, so calls written over several lines are matched by method. Generated API type files are no longer counted as calls.
