---
type: fix
scope: backend
issue: 24333
---
The Jira connector and the Jira integration search through `/rest/api/3/search/jql`, the address Jira Cloud still serves, and the connector reads the results page by page. The integration's search answers with the first page only and no longer has a total.
