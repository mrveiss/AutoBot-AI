---
type: fix
scope: ci
issue: 23478
---
actionlint passes on main again: pr-precheck.yml groups its three GITHUB_OUTPUT writes (SC2129), and visual-regression.yml quotes the Storybook URL (SC2086).
