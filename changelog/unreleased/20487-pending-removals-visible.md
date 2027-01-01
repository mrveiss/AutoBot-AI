---
type: feat
scope: frontend
issue: 20487
---
The approvals page now tells an administrator how many deleted conversation files, and how much data, are still on disk, or that none are. None is removed without approval. All pending approvals are now read, not the first 50 only, for the menu badge and the approvals page alike; past 5000 the badge shows a plus sign and the page says so. After a failed reload no earlier figures or proposals stay on screen. When the server reports that live events may be missing, the approvals list and lists waiting for an approved deletion are read again.
