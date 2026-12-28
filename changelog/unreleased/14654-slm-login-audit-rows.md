---
type: fix
scope: slm
issue: 14654
---
The SLM writes its audit rows for sign-ins and other user actions again. On some installations a column of the audit table was missing, because an earlier update had recorded the change that adds it without making it, and each of these rows was refused. The update adds the missing columns and changes no stored value. Rows that were refused before the update cannot be restored.

Eleven database changes that need a table which is not there yet are now tried again at the next start, instead of being recorded as made.
