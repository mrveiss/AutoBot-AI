# Knowledge Management Guide

The Knowledge Base is where AutoBot stores and organizes your documents, notes,
and data. This guide explains every section of the Knowledge Base and how to
use it effectively.

## Accessing the Knowledge Base

Click **Knowledge Base** in the navigation bar, or navigate to `/knowledge`.
A sidebar on the left lists all available sections.

<!-- Screenshot: Knowledge Base view with sidebar sections -->

## Sections Overview

| Section | Path | Purpose |
|---------|------|---------|
| Search | `/knowledge/browser` | Find information across all documents |
| Research | `/knowledge/research` | Live research panel with browser collaboration |
| Categories | `/knowledge/browser` | Browse documents organized by topic |
| Knowledge Graph | `/knowledge/graph` | Visual map of topics and relationships |
| Manage | `/knowledge/manage` | Add, edit, and delete knowledge entries |
| Verification | `/knowledge/health?tab=verification` | Review and approve imported content |
| Connectors | `/knowledge/connectors` | Import data from external sources |
| Statistics | `/knowledge/health` | View usage metrics and storage details (Analytics tab) |
| Maintenance | `/knowledge/health?tab=tools` | Clean up, re-index, and maintain data |

## Uploading Documents

1. Navigate to **Manage** (`/knowledge/manage`).
2. Click the **Upload** or **Add Entry** button.
3. Select a file from your computer. Common formats include PDF, TXT, Markdown,
   CSV, and DOCX.
4. Optionally add:
   - **Title** -- a human-readable name for the document.
   - **Category** -- a topic grouping (for example, "Finance" or "HR Policies").
   - **Tags** -- keywords to make searching easier.
5. Click **Save** to upload. Processing happens in the background.

<!-- Screenshot: Upload form with title, category, and tags -->

## Searching Knowledge

1. Go to the **Browser** (`/knowledge/browser`).
2. Type a keyword, phrase, or full question in the search bar.
3. Press **Enter**.
4. Results appear ranked by relevance, showing matching passages and the
   document they came from.

Search also works from the chat: ask AutoBot a question and it will
automatically search the knowledge base if relevant documents exist.

## Browsing Categories

1. Go to the **Browser** (`/knowledge/browser`).
2. Categories are displayed as folders or cards.
3. Click a category to see all documents within it.
4. Click a document to read its content or edit its metadata.

## Knowledge Graph

The Knowledge Graph (`/knowledge/graph`) is an interactive visualization that
shows how your documents, topics, and entities relate to each other.

- **Nodes** represent documents, topics, or entities.
- **Edges** (lines) represent relationships.
- Click a node to see its details.
- Zoom in and out to explore large graphs.

An open graph follows changes: when knowledge you may read is added, changed or removed, the nodes and links are
updated in place, and your selection, zoom and node positions stay as they were. A new fact appears even when it
is not among the pages you have loaded. It reads at most every ten seconds, waits while the tab is hidden, and keeps
what it shows when something cannot be read. After a lost connection, or more than 200 changes at once, a new fact
outside the loaded pages shows after "Load more" or a refresh.

Sub-sections within the Knowledge Graph:

| Sub-section | Path | Purpose |
|-------------|------|---------|
| Pipeline | `/knowledge/graph/pipeline` | Run processing pipelines on your data |
| Entities | `/knowledge/graph/entities` | Explore extracted entities |
| Timeline | `/knowledge/graph/timeline` | View events on a chronological timeline |
| Summaries | `/knowledge/graph/summaries` | Search and browse auto-generated summaries |

<!-- Screenshot: Knowledge Graph visualization -->

## Source Verification

The Verification Queue (`/knowledge/health?tab=verification`) lets you review content
before it is used in AI responses:

1. Open the queue to see pending items.
2. Review each item for accuracy.
3. **Approve** to make the content available, or **Reject** to remove it.

This is especially useful when importing content from external sources.

## Connectors

Connectors (`/knowledge/connectors`) pull data from external services
automatically. To set up a connector:

1. Go to **Connectors**.
2. Click **Add Connector**.
3. Choose the source type and provide any required credentials or URLs.
4. Configure the sync schedule (how often data is refreshed).
5. Save the connector. Data will begin importing on the configured schedule.

## Statistics and Maintenance

- **Statistics** — the Analytics tab of the Health view (`/knowledge/health`)
  shows how many documents you have, storage used, and search activity.
- **Maintenance** — the Tools tab of the Health view
  (`/knowledge/health?tab=tools`) provides tools to re-index documents, clean
  up orphaned entries, and optimize storage.

### Quality score and warnings

The health strip of the Browser shows two figures to everyone who is signed in:

- **Quality score** (0 to 100) — the weighted score of completeness, consistency, freshness, uniqueness and
  validity over the stored facts. The quality report and the health dashboard use the same score.
- **Warnings** — how many facts need attention: not served (rejected, replaced or outside its validity), not
  vectorized, more than a year old, its source gone, or an extra copy of another fact. A fact counts once,
  however many of these apply. Administrators see in the tooltip how many facts are quarantined; those are not
  counted as warnings.

The strip gives counts only: nothing lists the facts behind the warnings. The quality report, for administrators,
names problems that its own checks find (such as missing tags or short content) for a limited number of facts, and
leaves quarantined and replaced facts out.

The figures are kept for five minutes (`AUTOBOT_KB_QUALITY_TTL_SECONDS`), so a change shows after that at the
latest. A figure that could not be read says **Unavailable**, and is tried again after half a minute
(`AUTOBOT_KB_QUALITY_RETRY_SECONDS`); an empty knowledge base says **Not assessed**.

A fact opened in the Browser shows its own quality. **Not assessed** means nothing has rated it yet.

## Map of a collection (administrators)

Open a collection in the ChromaDB Explorer and choose **Draw the map**. **Overall shape** (PCA) shows the biggest
differences in the collection and looks the same every time; **Close groups** (t-SNE) puts similar documents
together, and the space between two groups says little. Points can be coloured by a metadata field.

Choose a point, a document in the list beside the map, or **Show similar documents** on a search result, to see the
ten most similar documents with their distances (smaller is more alike).

A map is calculated from at most 500 documents (`AUTOBOT_KB_PROJECTION_SAMPLE_CAP`), taken from across a larger
collection, and says how many it shows. It needs at least three. Research-quarantined facts are left out, and a
document without metadata is not shown. Nothing is kept: each map is calculated when asked for.

## Tips

- Add meaningful titles and tags when uploading. This dramatically improves
  search quality.
- Use the verification queue to ensure imported content is accurate before the
  AI uses it.
- Check the Knowledge Graph periodically to discover unexpected connections
  between your documents.

## Related Guides

- [Quick Start: Knowledge Base](../quick-start-knowledge.md)
- [Chat Interface](chat-interface.md) -- asking questions about your knowledge
- [Working with Agents](working-with-agents.md) -- agents can search and manage
  knowledge on your behalf
