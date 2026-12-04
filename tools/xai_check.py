"""One tiny request to each configured xAI model: proves XAI_API_KEY and the model names work.

``python -m tools.xai_check`` (with /etc/galadriel/env loaded). Prints model, tokens, latency — never the key.
Cost: well under $0.01.
"""

from __future__ import annotations

import sys

from agents.llm import LlmError, client_from_env
from agents.settings import Settings


def main() -> int:
    s = Settings.from_env()
    c = client_from_env(s.base_url, s.timeout_sec)
    if c is None:
        print("neither XAI_API_KEY nor ANTHROPIC_API_KEY is set")
        return 2
    bad = 0
    for model, effort in ((s.desk_model, s.desk_reasoning), (s.exec_model, s.exec_reasoning)):
        try:
            r = c.chat(
                model, "Reply with one JSON object only.", 'Return {"ok": true}', reasoning=effort, max_tokens=60
            )
        except LlmError as exc:
            bad += 1
            print(f"FAIL {model}: {exc}")
            continue
        print(f"OK {model} (served by {r.model}) reply={r.obj} "
              f"in={r.prompt_tokens} cached={r.cached_tokens} out={r.completion_tokens} "
              f"{r.latency_ms} ms")  # fmt: skip
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
