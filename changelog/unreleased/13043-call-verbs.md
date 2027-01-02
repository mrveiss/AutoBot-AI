---
type: fix
scope: analytics
issue: 13043
---
The codebase analytics scanner reads the HTTP method of a frontend call over the whole statement, so calls written over several lines are matched by method. The last method in the options counts; a spread after it makes the method unknown. Generated API type files are no longer counted as calls.
