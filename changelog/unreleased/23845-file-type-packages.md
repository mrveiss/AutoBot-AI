---
type: feat
scope: knowledge
issue: 23845
---

File types are declared in one place. Upload, the connectors, folder watching and extraction ask it, the built-in readers are packages that declare their types, and a plugin can add a type without a change in the base (read by the API server only). `AUTOBOT_DISABLED_FILE_TYPES` turns types off by name: their files are refused with the reason, never read as text. A sync leaves such a file out, does not count it as failed, and finds it again once its type may be read. Files that change in a watched folder are taken in: the step that reads them called a function that did not exist. Nextcloud reads PDF, Word and OpenDocument files with their readers instead of taking their bytes as text, and the media pipeline no longer does that to legacy Office files. The plain-text file connector no longer reads OpenDocument or other non-text files that a custom include pattern matched.
