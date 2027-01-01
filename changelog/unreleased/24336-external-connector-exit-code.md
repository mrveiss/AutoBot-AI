---
type: fix
scope: knowledge
issue: 24336
---
An external connector whose command ends with an error code no longer counts as a successful run: the run is partial when it stored something and failed when it stored nothing, its errors name the exit code, and the last sync time stays. The connection check and the source listing fail on an error code too. What the command writes about errors is shown with credentials and the connector's own stored values masked. A run that is cancelled now stops the command.
