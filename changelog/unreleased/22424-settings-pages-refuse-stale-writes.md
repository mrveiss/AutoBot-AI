---
type: fix
scope: slm
issue: 22424
---
The SLM's General, Notifications, Monitoring and Backend settings pages no longer overwrite a value that someone else changed after the page was opened: the save is refused and the page offers to reload. The same holds for a setting that was deleted or first created meanwhile. The time zone and NTP servers are written only when the General page changed them. While the stored values cannot be read, these pages save nothing. The chat approval page also offers to reload. Switches on the General and Monitoring pages now show a stored "off" as off. The general settings API no longer returns the stored LLM provider entries, and it refuses to write settings that have their own page or belong to a running update (#23931).
