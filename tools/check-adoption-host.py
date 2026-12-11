#!/usr/bin/env python3
"""Read-only Codex trial preflight. Does not launch models or verify sent messages."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/pipeline/scripts"))
from progress_host import codex_preflight


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"ready":false,"reason_code":"invalid_arguments"}\n')


if __name__ == "__main__":
    parser = Parser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--transcript", help="optional exact current-host transcript, no copied fixture")
    args = parser.parse_args()
    result = codex_preflight(args.project, args.transcript)
    print(json.dumps(result))
    sys.exit(0 if result["ready"] else 2)
