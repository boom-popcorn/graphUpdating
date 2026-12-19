"""Generate a real model-backed ontology proposal for observed semantic input."""
import argparse
import json
from pathlib import Path

from mvp.evolution import CompatibleModel, EvolutionService
from mvp.io import read_json

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=ROOT / "storage" / "evolution-review")
    commands = parser.add_subparsers(dest="command", required=True)
    propose = commands.add_parser("propose")
    propose.add_argument("--delta", type=Path, required=True, help="Observed DeltaSemantics JSON")
    propose.add_argument("--graph", type=Path, default=ROOT / "data" / "initial_graph.json")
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
        provider = CompatibleModel()
        result = service.submit(read_json(args.delta), read_json(args.graph), provider, args.max_attempts)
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
