---
type: perf
scope: backend
issue: 24403
---
The Google Drive and OneDrive connectors take the text out of Word, PDF, Excel and PowerPoint files in a thread, so the backend keeps answering while a large file is read.
