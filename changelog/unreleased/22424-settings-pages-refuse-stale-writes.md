---
type: fix
scope: slm
issue: 22424
---
The SLM's General, Notifications, Monitoring and Backend settings pages no longer overwrite a value that someone else changed after the page was opened: the save is refused and the page offers to reload. A setting that was deleted meanwhile is not created again. Switches on the General and Monitoring pages now show a stored "off" as off. The general settings API no longer returns the stored LLM provider entries, and it refuses to write settings that have their own page (#23931).
