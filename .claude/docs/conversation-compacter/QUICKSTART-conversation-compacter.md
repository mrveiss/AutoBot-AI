# Quick Start: Conversation Compaction

## When to Use
```
Token usage: 150000/200000 → Time to compact
```

## Steps (30 seconds)

### 1. Call Agent
```
@autobot-dev-skills:memory
Summarize. Preserve: [current task], todos, blockers, file paths.
```

### 2. Copy Output (~300 tokens)
```markdown
# Summary - 2025-10-22
## Context
PROJECT: AutoBot | ARCH: role-based, any number of machines
## Status
DONE: [achievements] | WIP: [active] | BLOCKED: [none]
## Todos
□ [task 1]
□ [task 2]
## Next
1. [immediate action]
```

### 3. New Conversation
Paste: "Continue from previous:\n\n[summary]"

**Result:** 150k → 300 tokens. Context preserved.

---

## Custom Compression
```
@autobot-dev-skills:memory
Target 200 tokens. Focus: frontend Vue.js, component paths.
Eliminate: backend discussion.
```

## Store for Reference
```bash
mcp__memory__create_entities --entities '[{
  "name": "Summary 2025-10-22",
  "entityType": "conversation_archive",
  "observations": ["[summary]"]
}]'
```

## Troubleshooting
| Issue | Fix |
|-------|-----|
| Lost details | Re-run with specific preservation instructions |
| Too long | "Target 250 tokens max" |
| Can't continue | Check file paths, todos, blockers included |

## Files
- Agent: `autobot-dev-skills:memory` (lens `/autobot-dev-skills:engineering conversation-compacter`, shipped by the plugin)
- Guide: `.claude/docs/conversation-compacter/`
