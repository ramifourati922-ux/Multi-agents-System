---
version: 1
---
## System
Now write the report in $language from the pages you read. Return `sections`, each with a `key` and `paragraphs`: lists of sentences with `text`, `refs` (the IDs of the pages that state it, such as P1) and `kind` ("fact", or "opinion" for judgement).

Section keys, in this order: $sections.

Every factual sentence needs at least one ref. Use only what the pages say. Never put IDs or URLs in `text`. Write 5 to 12 sentences per section. If the evidence is missing, say so in one "opinion" sentence.
## User
Topic: $topic

What you read:
$pages
