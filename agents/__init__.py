"""AI agent layer (owner design 2026-12-03 23:40) — hybrid: code computes, agents decide, code guards.

1. Each desk's code computes its numbers (``engine/``, unchanged, deterministic).
2. That desk's agent (Orderbook, Indicators, Options, Strategies, Memory) turns them into a short JSON brief:
   bias, conviction, key levels, what changed, warnings — with the code's numbers attached verbatim.
3. The Execution agent reads the five briefs and decides entry, exit and size.
4. Risk code checks the decision against the owner's limits and places the stop at once; the stop, the target,
   the hard-flat time and the loss limits are then enforced by code every second, never by a model.

PAPER only. Lives outside ``engine/`` (spec_lint GAL004: no LLM client inside the engine). Provider: xAI.
"""
