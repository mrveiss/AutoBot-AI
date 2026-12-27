---
type: fix
scope: tooling
issue: 23992
---
A changelog fragment with a misspelled `type:` or without frontmatter is no longer left out of the release notes without a word: the compiler stops and names the file, and a pull request that adds such a fragment fails its check. The seven entries that said `type: fixed` are back in the next release notes.
