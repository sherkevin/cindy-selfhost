"""One short real model turn for the goal continuation acceptance.

This exercises the same native adapter the runners use (`native_turn`) against
the operator's authorized gateway from the inherited environment. It does not
open a group, dispatch a task or touch the work queue, and it performs exactly
one short turn: no quota exhaustion and no model switch are attempted.
"""

import argparse
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2] / "runner"))

from model_adapters import native_turn  # noqa: E402

PROMPT = (
    'Reply with one JSON object exactly in this shape: '
    '{"text":"GOAL_REAL_OK synthetic goal continuation execution path",'
    '"mentions":[]}'
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    binary = Path(args.binary).resolve(strict=True)
    lane = args.work.resolve()
    lane.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = {
        "harness": "claude",
        "model": args.model,
        "binary": str(binary),
        "model_env": True,
        "role": "Independent model execution probe",
        "instructions": "Answer the operator's short synthetic probe directly.",
        "members": [],
        "project_files": False,
    }
    started = time.monotonic()
    session, reply = native_turn(config, lane, None, PROMPT, lambda: None)
    print(
        json.dumps(
            {
                "ok": True,
                "harness": "claude",
                "model": args.model,
                "session": session,
                "elapsedSeconds": round(time.monotonic() - started, 3),
                "reply": reply,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
