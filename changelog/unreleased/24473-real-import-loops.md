### Fixed

- Codebase Analytics no longer lists circular dependencies that do not exist. The dependency analysis read only the first 1,500 Python files and counted an import of an unread file as an import of its package; it now reads every file, and an import of a module that is not there is no edge (#24473).
- The import tree reads every Python file too. It lists the 500 most connected files and says how many files there are (#24473).
