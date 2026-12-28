---
type: fix
scope: frontend
issue: 17274
---
The knowledge pipeline result panel reads the fields the run endpoint actually sends: the five counts, the completed stages and the document id. A run that ended with errors is headed "finished with errors" and lists them, instead of saying the pipeline completed.
