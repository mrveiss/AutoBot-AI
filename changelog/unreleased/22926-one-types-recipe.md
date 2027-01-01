---
type: chore
scope: ci
issue: 22926
---
The generated-types gate, its autofix, both `gen:types` npm scripts and the pre-commit hook now run one recipe, `scripts/regen-generated-api-types.sh`. The gate's failure text names that script and says no running service is needed.
