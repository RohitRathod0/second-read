"""Run a review in the terminal: python run.py samples/northwind.txt [--save]

--save keeps the result as the app's backup run for that sample."""
import sys
from pathlib import Path

from pipeline import run_review

if __name__ == "__main__":
    path = Path(sys.argv[1])
    review = run_review(path.read_text(encoding="utf-8"), "Customer",
                        lambda agent, name, output: print(f"  [{agent}] {name}"))
    for route in ("ready", "escalate", "needs_call", "meets"):
        print(f"\n== {route}")
        for f in (f for f in review.findings if f.route == route):
            print(f"- Clause {f.clause_id} | {f.title}: {f.why_route}")
            if f.replacement:
                print(f"    - {f.quote}\n    + {f.replacement}")
    print(f"\n{review.seconds}s  {review.models}")
    for w in review.warnings:
        print("WARNING", w)
    if "--save" in sys.argv:
        out = Path("saved_runs") / f"{path.stem}.json"
        out.write_text(review.model_dump_json(indent=1), encoding="utf-8")
        print("Saved", out)
