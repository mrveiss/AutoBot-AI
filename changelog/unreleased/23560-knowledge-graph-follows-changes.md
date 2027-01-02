---
type: feat
scope: knowledge
issue: 23560
---
The open Knowledge Graph follows knowledge changes: nodes and links are added, updated and removed in place, and the selection, zoom and positions stay. A new live event, `knowledge_changed`, carries only ids and the kind of change, and each person is sent only changes to knowledge they may read; memory-graph changes go to administrators. A new fact appears even when it is not in the pages the graph shows, data that cannot be read stays as it is shown, and an open graph reads at most every ten seconds and not while its tab is hidden. A fact extracted from a chat is not stored yet (#18075), so none appears from that. A write made by a background task reaches an open graph only where live events cross processes (#24508).
