---
type: refactor
scope: repo-tests
issue: 23553
---
Walking one Python scope without entering nested scopes now has one home, `autobot_shared/ast_own_scope.py`, used by the guards, lint rules and backend test helpers that each had a private copy. The copies disagreed, so some counted a lambda's or a nested class's bindings as the enclosing function's. A nested function's decorators, defaults, annotations and a class's bases now count in the enclosing scope, where Python evaluates them, except in the guards that judge each def by itself (KB reads, worker identity, one-sync, firewall), where they stay with the nested def. The import-time exit guard now also sees class bodies, decorators and defaults. A new guard fails on a further private copy.
