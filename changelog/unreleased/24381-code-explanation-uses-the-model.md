---
type: fix
scope: code-analysis
issue: 24381
---
The plain-language code explanation uses the language model; before, it imported a module that does not exist and answered with a description made from the code's text. When no model answers, `/explain` answers 503 with that reason, and search results say that no explanation was made.
