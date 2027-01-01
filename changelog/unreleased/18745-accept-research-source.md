---
type: feat
scope: frontend
issue: 18745
---
The Research panel's Accept is back: it adds the source to the knowledge base (#12419). The server fetches the page itself and stores its text. A card shows as accepted only after the server confirmed, says when the page was already there, and shows why when it was not added. Only administrators are offered it. When no answer comes, the card says that the result could not be confirmed.

Adding a page from an address (`POST /api/knowledge_base/url`) now follows redirects, checking each address on the way; it refuses a page over the web fetch size limit instead of storing its first 4 MB, and refuses anything that is not a web page, text, XML, a feed or JSON. The address a page finally came from is recorded.
