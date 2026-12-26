---
type: fix
scope: security
issue: 17852
---
The permission system now has rules to read: one ruleset file, loaded by a source checkout, an Ansible install (including the builtin update) and the container image. Its deny and ask rules load; its allow rules wait for review and do not load. A deny or ask rule also applies to each command in a chained line and ignores extra spacing. A base deny rule cannot be removed through the API. A file named by `AUTOBOT_PERMISSION_RULES_FILE` now adds rules to that ruleset instead of replacing it. An ask rule is never auto-approved. If the ruleset is missing or unreadable, every command needs approval. The permission system stays off by default; with it on, some commands that ran before are now refused or need confirmation.
The command executor consults these rules; other execution paths do not yet (Refs #13589). In the rules, the admin-only bypass mode skips the questions, not the refusals. No execution path runs as an administrator today, so bypass and "don't ask" change nothing at execution.
