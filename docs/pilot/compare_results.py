"""Compare a Node result dump with a Central result dump (pilot reconciliation).

    python3 compare_results.py node.json central.json [--node-id NODE_UUID]

Each input is the stdout of dump_results.py (the JSON object on its last
line). Prints counts and every discrepancy; exit code 0 only when every
submitted Node attempt is present on Central exactly once with the same
score, and Central holds nothing extra for that Node.
"""

import argparse
import collections
import json
import sys


def _load(path):
    with open(path) as handle:
        lines = [line for line in handle.read().splitlines() if line.strip()]
    return json.loads(lines[-1])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("node_json")
    parser.add_argument("central_json")
    parser.add_argument("--node-id", help="only count Central events received from this Node")
    args = parser.parse_args()

    node = _load(args.node_json)
    central = _load(args.central_json)
    if node.get("profile") != "node" or central.get("profile") != "central":
        print("inputs must be a node dump followed by a central dump", file=sys.stderr)
        return 2

    submitted = {row["attempt_public_id"]: row for row in node["submitted"]}
    received_rows = [
        row for row in central["received"] if args.node_id is None or row["node_id"] == args.node_id
    ]
    per_attempt = collections.defaultdict(list)
    for row in received_rows:
        per_attempt[row["attempt_public_id"]].append(row)

    missing = sorted(set(submitted) - set(per_attempt))
    extra = sorted(set(per_attempt) - set(submitted))
    duplicated = sorted(attempt for attempt, rows in per_attempt.items() if len(rows) > 1)
    score_mismatch = sorted(
        attempt
        for attempt, rows in per_attempt.items()
        if attempt in submitted
        and any(
            (row["score"], row["max_score"]) != (submitted[attempt]["score"], submitted[attempt]["max_score"])
            for row in rows
        )
    )
    summary = {
        "node_attempts_started": node["attempts_started"],
        "node_attempts_submitted": len(submitted),
        "node_distinct_learners": len({row["learner_public_id"] for row in node["submitted"]}),
        "node_outbox_states": node["outbox_states"],
        "central_events_received": len(received_rows),
        "central_distinct_attempts": len(per_attempt),
        "matched": len(set(submitted) & set(per_attempt)) - len(score_mismatch),
        "missing_on_central": missing,
        "duplicated_on_central": duplicated,
        "extra_on_central": extra,
        "score_mismatch": score_mismatch,
    }
    json.dump(summary, sys.stdout, indent=2)
    sys.stdout.write("\n")
    clean = not (missing or duplicated or extra or score_mismatch)
    print("RECONCILIATION: " + ("MATCH" if clean else "DIFFERENCES FOUND"))
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
