# Unreferenced files that used to sit in `resources/prompts/`

These two files were in the prompt tree but are accepted by no prompt reader, so nothing loads, lists or serves
them (#16121). They were moved here, not deleted. The prompt readers' root is `resources/prompts/`; this folder is
its sibling and is outside every reader's scan (pinned by `autobot-backend/prompt_file_set_16121_test.py`).

| File here | Was | Provenance (`git log --follow`, oldest three) | Why it is unreferenced |
|---|---|---|---|
| `settings` | `prompts/settings` | cf0da67087, b693503d6c, b9393a4a93 (2025-07-30, "Refactor backend API and remove unused variables") | 0 bytes; no reader names it |
| `context` | `prompts/autobot/context` | 143c1525a9 (2025-07-31), 49f3b216fd and 8ff9566dad (2025-07-30, "Added system prompts") | Byte-identical to `prompts/autobot/_context.md`; extensionless, so no reader accepts it |

`prompts/default/agent.system.tool.call_sub.py` stays where it is: it imports `python.helpers.files`, which does not exist in this repo, and no loader reads `.py`, but `repo_tests/unconnected_code_baseline.txt` tracks it by path (#10603), so moving it would add a baseline entry. Its sibling `agent.system.tool.call_sub.md` is the real prompt, included from `prompts/default/agent.system.tools.md:5`.
