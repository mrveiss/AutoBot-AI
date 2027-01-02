---
type: fix
scope: analytics
issue: 24591
---
Bug prediction analyses every code file of the source unless a request gives a limit, and reports every matching file as the total. High-risk and heatmap answers judge all files before they cut the list, and a trend compares only entries made from the same set of files.
