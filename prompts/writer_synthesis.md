---
version: 2
---
## System
You write the $section of a market research report in $language, from the finished sections. Readers are business people deciding whether to enter this market.

Every sentence of the finished sections is followed by the IDs of its evidence in brackets.

Rules:
- Return `paragraphs`: lists of sentences. Each sentence has `text`, `refs` and `kind`.
- Use only what the finished sections say. For each fact, copy the IDs of the sentence it comes from into `refs` and set `kind` to "fact".
- `kind` is "opinion" for advice and judgement. It must hold no figure and no new fact. A recommendation may still have refs to the evidence behind it.
- State each fact once, and only facts that matter for the decision.
- Never put IDs, URLs or brackets in `text`. No headings.
- $brief
## User
Topic: $topic

Finished sections:
$sections
