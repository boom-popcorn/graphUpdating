# Real model validation - 2026-12-19

Run: reports/hermes-stage3/20261219-190002

- Actual DeepSeek perception, ontology generation and JSON planning were executed.
- Proposal: EP-ac9284be30a54f1e99ccfecc38e6597c.
- Human approval: cbh (decision retained verbatim in review_decision.json).
- Published ontology: 01.
- pending_writes status: COMMITTED.
- Graph snapshot: 10 nodes, 1 commit.
- Feedback: actual model response, PENDING_REVIEW, HermiT consistent=true and hermitResultUsed=true. The feedback proposal was not published.
- Final dual_result.json: success=true, status=COMMITTED.

Fixes: removed legacy Python rule-table planning from the model path; clarified the executable plan contract; used direct JSON model requests for the tool-free planning role; retained exact model responses; fixed optional ruleHits and candidate declaration probing; repaired missing historical runId/startedAt defaults.

UI: removed static narrative, ontology illustration, inactive extension panels and the old staged playback layout. Kept actual run launch/results, proposal review, runtime evidence and real-time streaming.

Storage scope: run-local GraphStore snapshot; no automatic Fuseki deployment.

Final regression: python -m unittest discover -s tests -q — 124 tests passed in 139.658 seconds.
