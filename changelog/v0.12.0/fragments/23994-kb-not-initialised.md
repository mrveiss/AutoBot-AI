---
type: fix
scope: backend
issue: 23994
---
A knowledge base that is not initialised answers 503 on the entries, categories and detailed statistics endpoints. They answered 200 with empty data before, which looked like a healthy, empty knowledge base. The entries and facts-by-category endpoints also answer 503 when the read itself fails.
