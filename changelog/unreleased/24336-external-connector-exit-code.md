---
type: fix
scope: knowledge
issue: 24336
---
An external connector whose command ends with an error code does not count as a successful run: the run is partial when it stored something and failed when it stored nothing, its errors name the exit code, and the last sync time stays. The connection check and the source listing fail on an error code too. What the command writes about errors is shown with credentials and the connector's own stored values masked. A run that is cancelled stops the command.

The sync history of a connector shows the warnings of a run: their number, and a list that opens, apart from the errors. A run with warnings only is still a success (#24337).

A web crawler leaves out a page without a version only in the run that resumes a cut-off one, and only for `AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS` (2 hours by default). After a run that ends with an error, every start page is read again (#24392).

The Notion connector reads the text in toggles, nested lists, columns and tables, in the order of the page, down to `AUTOBOT_NOTION_BLOCK_DEPTH` levels (default 5). A nested block that is not shared with the integration, or is gone, is left out and named in the run's warnings; when a level fails for another reason, the stored text of the page stays. A full refresh reads the nested text of pages that are already stored (#24390).

The Google Drive and OneDrive connectors take the text out of Word, PDF, Excel and PowerPoint files in a thread, so the backend keeps answering while a large file is read (#24403).

The enterprise connector setup guide names the setting or function that reads each value (#24393).
