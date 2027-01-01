---
type: fix
scope: backend
issue: 19225
---
Anonymizing and adult filtering now apply to every web search, including chat, the librarian, the Reddit and Hacker News search and the web researcher. A search query keeps addresses, host and file names and version numbers; e-mail addresses, phone numbers and MAC addresses are dropped from it, and a query holding a key, token, password, card or ID number, or longer than 2000 characters, is not sent. A research run goes on when only one of its own sub-questions is refused. A provider that cannot filter adult content, such as a search source declared in configuration, is not used while the filter is on, and search logs and CAPTCHA notices no longer contain the query.

The web researcher also applies the on/off switch, the daily limit, the quality floor and saving results, as private entries of a requester who may write to the knowledge base. The settings page test is a connection test that saves nothing and is not counted, and nothing is saved until a signed-in person's research uses the web researcher, which no path in the product does today; chat search and the librarian do not apply these four settings.
