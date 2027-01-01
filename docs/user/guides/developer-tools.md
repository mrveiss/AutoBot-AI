---
tags:
  - user
  - guides
aliases:
  - Developer Tools
---

# Developer tools

**Analytics > Dev Tools** is for administrators. It holds the folder analyses, the search index status and code templates.

## Analyze a folder

Nothing runs when the page opens.

1. Type a folder inside the AutoBot installation in **Folder**: a full path, or a path that starts at the AutoBot project root. The server refuses any other folder, and says when there is no such folder.
2. Choose one **Analysis**: code patterns, dead code, quality, imports or duplicate code.
3. Press **Run analysis**.

Dead code, quality, imports and duplicate code read Python files only. Code patterns reads the indexed code files of the folder; most of its patterns describe Python. When no file was read, the page says that there is no result.

With imports, the page also lists the 10 most used modules.

The first run of any analysis except duplicate code builds an index of the folder and can take a long time. The index is then used for up to 24 hours, so newer files are missing until it expires. It cannot be rebuilt from this page.

The duplicate search reads every Python file each time. On a large folder it may not finish in time; choose a smaller folder.

The page waits up to five minutes (the installation can set another limit), and a proxy in front of the server may stop sooner. **Stop waiting** ends the wait in your browser only: the server keeps working.

The result is one of:

- **The server refused the request** or **The analysis failed**, with the server's reason.
- A message that no answer came in time. This is not the same as finding nothing.
- **The analysis ran and found nothing.**
- The findings, each with its file and line. At most 100 rows are shown, and the total is given. **at least** means the search stopped at a limit or did not look at every file.

The page says how many files could not be read, could not be indexed or were left out as too large. "Nothing found" then covers only the other files. **Try again** appears after a failure or a time limit.

Names and suggestions of findings are in English. The findings come from text patterns, so check each one before changing code.

## Search index status

Shows what the code search index holds for one registered code source. Nothing is checked when the page opens.

1. Choose a source in **Code source**.
2. Press **Check status**.

The answer is one of:

- **Checking the index...**: the request is running.
- **The status check failed**: with the reason the server gave.
- **No files are indexed for this source.**: the check worked and the index is empty. Index entries expire after 24 hours.
- The index is in an older form and has to be built again.
- The number of files indexed, the number of cached searches, and the files per language.

Each answer also says whether NPU acceleration is available.

**Build the index** (or **Build it again**) indexes the whole chosen source, then reads the status again. The page says how many files were indexed, skipped and failed, or that the build failed (also when no file could be indexed). When no answer comes in time, the build may still be running: press **Check status**, and the build button returns after that. It replaces the stored index of that source only.

This is the index of the code search. It is not the index of Codebase Analytics and not the one the folder analyses use.
