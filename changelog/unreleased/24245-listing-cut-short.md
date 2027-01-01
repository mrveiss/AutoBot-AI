---
type: fix
scope: backend
issue: 24245
---
A knowledge connector run whose listing was not read to its end is no longer a success, and the last sync time stays, so that the next run asks again. A listing refused for good no longer makes later runs skip or re-read the wrong sources, and the error names what was refused. Projects that have issues or merge requests switched off, and empty repositories, are not asked for them. Long Notion pages and Slack threads are read to the end, and a Jira connector without project keys sends a valid query. An answer that is not whole counts the same: a page without its list, more results without a next page, a next page that is named twice, a project record that cannot be read. Such an answer never replaces a stored text. One project, space or channel whose server keeps failing no longer ends the run before the others are listed. A Jira issue with many comments is read with all of them, and a GitLab project can be named by its path everywhere.
