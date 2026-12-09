---
type: fix
scope: backend
issue: 22239
---
Assigning a category to a fact now writes `category_id` through one conditional script that runs only while the fact hash exists, so an assign that lands after a delete no longer recreates a stub `fact:{id}` hash or re-adds the deleted id to the category set.
