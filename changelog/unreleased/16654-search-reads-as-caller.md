---
type: security
scope: knowledge
issue: 16654
---
The NPU semantic search, cross-modal search, the GPU semantic search, the knowledge-base tier of code search and the claim classifier return only the facts their caller may read; with no known user, non-private facts only. An administrator's read through the search routes is audited. A change of access applies to the next search, and a change to a fact's metadata reaches the vector rows recorded as that fact's. If a change to anything search filters on cannot be written to them, the update reports an error that says what to do: send it again, or save the text of the fact again. The claim classifier keeps no reading made before a change of access. A cached vectorization status without dimensions does not answer a request for them. Updating a fact through the maintenance route answers success when the update worked.
