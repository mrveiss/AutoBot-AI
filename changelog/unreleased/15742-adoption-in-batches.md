---
type: fix
scope: knowledge
issue: 15742
---
Starting the backend no longer asks the database once per knowledge fact, and one slow query no longer stops the rest of the knowledge base's start work. The image and audio models load beside the server instead of holding it up. A damaged fact is left as it is and named by its id in the log. `AUTOBOT_FACT_SCAN_BATCH_SIZE` is limited to 1 to 10,000.
