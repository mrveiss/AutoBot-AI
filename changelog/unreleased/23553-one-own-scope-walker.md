---
type: refactor
scope: repo-tests
issue: 23553
---
Walking one Python scope without entering nested scopes now has one home, `tools/lint/_own_scope.py`, used by the guards, lint rules and backend test helpers that each had a private copy. The copies disagreed, so some counted a lambda's or a nested class's bindings as the enclosing function's. A nested function's decorators, defaults, annotations and a class's bases now count in the enclosing scope, where Python evaluates them. A new guard fails on a further private copy.
