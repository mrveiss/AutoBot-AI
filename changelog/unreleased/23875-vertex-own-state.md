---
type: fix
scope: backend
issue: 23875
---
Two Google Vertex AI connections with different projects, locations or credentials no longer affect each other. Each Gemini request now goes out with the project, location and credentials of the connection it belongs to, also when requests run at the same time. Gemini calls always go to a googleapis.com host. A Gemini stream that ends with an empty closing part no longer fails after the answer has arrived.
