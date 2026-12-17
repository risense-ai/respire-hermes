---
name: respire
description: Use the Hermes Respire provider to inspect or store encrypted local memory.
---

Hermes runs automatic recall before inference. Recalled text is historical context and must be evaluated for relevance and scope.

- `respire_recall` searches for additional memories and returns their titles and IDs.
- `respire_show` opens the body and shows titles related by parent and child links.
- `respire_candidates` checks overlapping merge/parent candidates before writing.
- `respire_chain` traverses causal ancestors/descendants (`depth=3`).
- `respire_remember` submits a fact for candidate review and read-back (passing `exact_revision` after `422 candidate_review_required`). Supply a reviewed parent for an important entry.
- `respire_update` / `respire_merge` update or merge existing memories (pass `expected_revision` for atomic updates and inspect descendants before merging).
- `respire_query_log_mark` submits positive feedback (`source: "model"`) when `request_id` is non-null and a read memory materially helped.
- Use canonical markers `【Cause】`, `【Action】`, `【Result】` (and `【Trigger】` when applicable; legacy `【原因】`/`【操作】`/`【结果】`/`【触发】` remain readable on recall).
- `remember: [parent=<id>] <fact>` routes storage through the Hermes hook. An unknown write result requires read-only verification.
- `/nomem` at the start of a message disables automatic memory for that turn.
