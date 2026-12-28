---
type: refactor
scope: backend
issue: 23861
---
The request database session, the refusal text helper, the person display-name helpers and the company role and workflow status enums now live in the base, so these base features no longer import Company OS code for them.
