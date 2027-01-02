---
type: fix
scope: skills
issue: 24534
---
Enabling, disabling or configuring a skill now reaches every backend worker within a few seconds, without a restart. Skills are restored in dependency order, refusals are logged, and a change that cannot be saved is reported instead of applied. An onboarding preset now enables its skills and answers which ones were refused.
