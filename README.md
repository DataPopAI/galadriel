# Galadriel

A personal AI-managed Nifty 50 options-buying fund: long CE/PE only, Fyers API v3, flat by 15:29 IST.
The specification is in `spec/` (a read-only copy of the project specs); the build order is
`spec/BUILD_PLAN.md`.

## Layout (BUILD_PLAN 1.1)

| Path | What |
|---|---|
| `engine/` | Deterministic trading engine. Desks: `core ob ind opt exe risk strat mem pre`, plus `plumbing/` (broker feed, symbol master, rate budget). No LLM client may be imported here. |
| `gateway/` | FastAPI app (dashboard, owner commands, Fyers OAuth callback) and the Telegram bot. |
| `web/` | Dashboard (React + TypeScript, Phase 11). The browser never holds a database key. |
| `shared/` | Configuration loader and generated typed schema, gate declarations, shared enums. |
| `config/constants.yaml` | Every constant from the spec's configuration sections, once, under its owning desk. |
| `migrations/` | Numbered plain-SQL migrations (Phase 2). |
| `ops/` | Caddyfile, systemd units, deploy notes. |
| `tests/` | `unit/`, `golden/` (values from the spec), `replay/`, `chaos/`. |
| `tools/` | `spec_lint.py` (spec-enforcing lint rules), `gen_config_schema.py`. |

## Develop

```bash
uv sync                      # Python 3.12 + dev tools, from uv.lock
uv run pre-commit install    # run the CI gates before every commit
uv run pytest                # tests
uv run python tools/spec_lint.py
uv run python tools/gen_config_schema.py   # after editing config/constants.yaml
cd web && npm ci && npm run check
```

## Rules the build enforces

* **Config** (`shared/config`): every `*_PCT` is a fraction in [0, 1], every `*_PCTILE` a rank in
  [0, 100], weight vectors sum to 1 within 1e-9, no constant is defined twice or by two desks,
  retired names cannot return, a value exists exactly when its status says so, and a SHA-256
  `config_hash` identifies the configuration every log row ran under. Constants the spec names
  without a value are `spec_gap` (null), never invented.
* **Spec lint** (`tools/spec_lint.py`): GAL001 no Python `and`/`or`/`not` inside a gate or veto
  (use the Kleene functions); GAL002 no `on_null: PASS`; GAL003 the broker SDK only in
  `engine/exe/send_order.py` and `engine/plumbing/`; GAL004 no LLM client in `engine/`.

## Secrets

Never in the repo. The VPS reads `/etc/galadriel/env` (mode 600, owner `galadriel`); local DEV
uses `.env` (git-ignored, template in `.env.example`).
