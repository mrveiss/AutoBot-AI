---
type: feat
scope: frontend
issue: 17570
---
The knowledge explorer shows the vector space. An administrator can draw a map of a collection, either its overall shape or its close groups, colour the points by a metadata field, and open any document's ten most similar ones with their distances, from the map, the list beside it or a search result. A map is computed from at most `AUTOBOT_KB_PROJECTION_SAMPLE_CAP` documents (500) and says how many it shows. Research-quarantined facts are left out.
