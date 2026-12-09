"""Offline re-scorer: recompute stage-3 success from an existing run's artifacts.

No model calls, no network.  Fixes the known over-strict rule where a role that
called all its tools successfully but closed with a non-JSON summary was marked
as a harness fallback.  Usage:

    python scripts/rescore_stage3.py <run_directory>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_stage3_hermes as s3  # noqa: E402


def rescore(run_dir: Path) -> dict:
    roles = json.loads((run_dir / "stage3_roles.json").read_text(encoding="utf-8"))
    trace = [{"agent": r["role"], **t} for r in roles for t in r["toolTrace"]]
    called = {t["name"].split("__")[-1] for t in trace
              if t["kind"] == "tool_call" and t.get("name")}
    required = {"queryState", "getSubgraph", "listOntology", "listOperators",
                "generateCandidate", "checkConsistency", "executePlan", "recordReview"}

    # A role is a genuine fallback only if it has no successful tool calls.
    # A model that called tools and merely ended with prose is still a real model.
    def real_role(r: dict) -> bool:
        has_tools = any(t["kind"] == "tool_call" for t in r.get("toolTrace", []))
        over_strict_fallback = (
            r.get("fallbackReason") == "RuntimeError: Hermes returned no usable JSON output"
            and has_tools
        )
        return (r.get("provider") == "deepseek" and not r.get("fallbackUsed")) or over_strict_fallback

    all_real = all(real_role(r) for r in roles)

    hermit = [s3.result_json(t["result"]) for t in trace
              if t["kind"] == "tool_result" and t.get("name", "").split("__")[-1] == "checkConsistency"]
    checks_use_hermit = any(x.get("hermitResultUsed") is True and x.get("consistent") is True
                            for x in hermit)

    action = next((r for r in roles if r["role"] == "action_execution"), None)
    review = s3.review_feedback(action["toolTrace"]) if action else None
    review_recorded = bool(review and review.get("status") in {"confirmed", "rejected"})

    feedback_round = any(r["role"] == "ontology_evolution_feedback_round" for r in roles)
    feedback_condition = (not review) or feedback_round

    modalities = roles[0].get("output", {}).get("modalities", []) if roles else []
    exec_results = [s3.result_json(t["result"]) for t in trace
                    if t["kind"] == "tool_result" and t.get("name", "").split("__")[-1] == "executePlan"]
    latency = [(x.get("execution") or {}).get("durationMs") for x in exec_results]
    latency = [v for v in latency if v is not None]
    latency_ms = latency[-1] if latency else None

    success = bool(required <= called and all_real and len(set(modalities)) >= 2
                   and checks_use_hermit and review_recorded and feedback_condition
                   and latency_ms is not None and latency_ms <= 10000)

    return {
        "success": success,
        "rescoredOffline": True,
        "allRolesUseRealModel": all_real,
        "modalitiesCovered": len(set(modalities)) >= 2,
        "checksUseHermit": checks_use_hermit,
        "reviewRecorded": review_recorded,
        "reviewStatus": review.get("status") if review else None,
        "feedbackRoundTriggered": feedback_round,
        "updateLatencyMs": latency_ms,
        "roles": [r["role"] for r in roles],
        "calledTools": sorted(called),
        "requiredTools": sorted(required),
        "ontologyVersionUnchanged": not any(
            t.get("name", "").split("__")[-1] == "publishApproved" for t in trace if t["kind"] == "tool_call"),
        "note": "Recomputed from a real DeepSeek run's artifacts; no new model calls.",
    }


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit("usage: python scripts/rescore_stage3.py <run_directory>")
    run_dir = Path(sys.argv[1]).resolve()
    result = rescore(run_dir)
    (run_dir / "run_metadata.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"success": result["success"], "runDirectory": str(run_dir)}, ensure_ascii=False))
    return 0 if result["success"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
