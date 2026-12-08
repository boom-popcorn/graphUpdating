"""Run reviewed evolution fixtures or explicitly configured model proposals."""
import argparse
import json
from pathlib import Path

from mvp.evolution import CompatibleModel, EvolutionService, FixtureModel
from mvp.io import read_json

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=ROOT / "storage" / "evolution-review")
    commands = parser.add_subparsers(dest="command", required=True)
    propose = commands.add_parser("propose")
    propose.add_argument("--scenario", choices=["communication", "identity", "units"], default="communication")
    propose.add_argument("--provider", choices=["fixture", "model"], default="fixture")
    propose.add_argument("--delta", type=Path, help="DeltaSemantics JSON (required for real model)")
    propose.add_argument("--graph", type=Path, default=ROOT / "data" / "initial_graph.json")
    propose.add_argument("--conflict", action="store_true", help="fixture first attempt conflicts in HermiT")
    propose.add_argument("--max-attempts", type=int, default=3)
    commands.add_parser("list")
    review = commands.add_parser("review")
    review.add_argument("id")
    review.add_argument("--status", choices=["approved", "modified", "rejected"], required=True)
    review.add_argument("--reviewer", required=True)
    review.add_argument("--reason", required=True)
    review.add_argument("--document", type=Path)
    normalize = commands.add_parser("normalize")
    normalize.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    service = EvolutionService(args.state_dir, ROOT)
    if args.command == "propose":
        if args.provider == "model" and (not args.delta or args.conflict):
            parser.error("model provider requires --delta and does not support --conflict")
        provider = CompatibleModel() if args.provider == "model" else FixtureModel(args.scenario, args.conflict)
        graph = read_json(args.graph)
        if args.conflict:
            graph.setdefault("relations", []).append({"s": "V-017", "p": "invalidAreaLink", "o": "A-03"})
        result = service.submit(read_json(args.delta) if args.delta else {"scenario": args.scenario}, graph, provider, args.max_attempts)
    elif args.command == "review":
        result = service.review(args.id, args.status, args.reviewer, args.reason,
                                read_json(args.document) if args.document else None)
    elif args.command == "normalize":
        result = service.normalize(read_json(args.input))
    else:
        result = service.list()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
