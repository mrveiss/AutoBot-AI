---
type: refactor
scope: company-os
issue: 15924
---
Services, tools and several routes of Company OS now decide in one shared function whether a row belongs to a company, and a test keeps new hand-written comparisons out. The remaining ones, in route files, are counted. Valid requests get the same answers as before.
