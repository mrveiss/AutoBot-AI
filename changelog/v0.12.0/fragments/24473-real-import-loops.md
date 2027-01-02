---
type: fix
scope: backend
issue: 24473
---
Codebase Analytics no longer lists circular dependencies that do not exist. The dependency analysis read only the first 1,500 Python files and counted an import of an unread file as an import of its package; it now reads every file, an import of a module that is not there is no edge, and an import is looked up in the importing file's own top folder first. The import tree reads every Python file too; it lists the 500 most connected files and says how many files there are.
