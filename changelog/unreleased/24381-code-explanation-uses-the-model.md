---
type: fix
scope: code-analysis
issue: 24381
---
The plain-language code explanation uses the language model; before, it imported a module that does not exist and answered with a description made from the code's text. When there is no explanation, `/explain` answers 503 with the reason and a search result says why, including when the model did not answer in time. An answer from the model that is not in the requested form counts as no explanation. A search now asks for explanations only when the request says so (`include_explanations` is off by default), because the code text and file path go to the configured model provider; it explains the first 3 results within 20 seconds (both adjustable), and `max_results` is at most 100.
