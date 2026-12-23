import argparse
import json
import sys

from .score import report

parser = argparse.ArgumentParser()
parser.add_argument("--strict", choices=("D19", "D10", "paraphrase", "all"), help="Exit 1 on any failure in this group")
args = parser.parse_args()
result = report()
print(json.dumps(result, indent=2))
groups = ("D19", "D10", "paraphrase") if args.strict == "all" else (args.strict,)
if args.strict and not all(s["pass"] for group in groups for s in result[group].values()):
    sys.exit(1)
