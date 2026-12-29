---
type: fix
scope: knowledge
issue: 23099
---
Search entries left behind by deleted facts can now be counted (`scripts/repair_kb_vector_index.py --leftovers`) and their removal filed for approval (`--request-leftover-removal`). Nothing is removed until a person approves, and the failed-vector-delete count is then set to what is still left.
