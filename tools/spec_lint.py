"""Lint rules that enforce the spec (BUILD_PLAN 1.4). Any finding fails the build.

GAL001  Python `and` / `or` / `not` inside a gate or veto (a function decorated `@gate` or
        `@veto`). Gates are three-valued; use the Kleene functions (SYSTEM_ARCHITECTURE
        §3.B.3a). `None and False` is `None` — truthiness, not logic.
GAL002  `on_null: PASS` in any form, in code or config (SYSTEM_ARCHITECTURE §3.B.3).
GAL003  The broker SDK imported outside `engine/exe/send_order.py` and `engine/plumbing/`.
GAL004  An LLM client imported, or the xAI endpoint named, anywhere in `engine/`
        (no LLM in the engine's decision path; agents live outside it).

    uv run python tools/spec_lint.py            # lint the repository
    uv run python tools/spec_lint.py PATH ...   # lint specific files or folders

The `spec/` folder (a read-only copy of the specs, which quote these patterns) and Markdown
are not linted. A line may carry `# spec-lint: allow GAL00N <reason>` — used only by tests that
prove a forbidden construct is refused; every allowance is greppable.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "spec",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
}
CONFIG_SUFFIXES = {".yaml", ".yml", ".json", ".toml", ".sql"}

BROKER_MODULES = ("fyers_apiv3", "fyers_api")
BROKER_ALLOWED = ("engine/exe/send_order.py", "engine/plumbing/")
LLM_MODULES = (
    "openai",
    "anthropic",
    "xai_sdk",
    "xai",
    "google.generativeai",
    "google.genai",
    "litellm",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "groq",
    "mistralai",
    "cohere",
    "ollama",
)
LLM_ENDPOINTS = re.compile(r"api\.x\.ai|api\.openai\.com|api\.anthropic\.com")
GATE_DECORATORS = {"gate", "veto"}
PASS_CONFIG = re.compile(r"""on_null["']?\s*[:=]\s*["']?PASS\b""", re.IGNORECASE)
ALLOW = re.compile(r"spec-lint:\s*allow\s+(GAL\d{3})")


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    line: int
    col: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}:{self.col}: {self.code} {self.message}"


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _decorator_name(node: ast.expr) -> str | None:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _module_matches(module: str, names: Iterable[str]) -> bool:
    return any(module == n or module.startswith(n + ".") for n in names)


def _imports(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node, node.module
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if (
                name in {"import_module", "__import__"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                yield node, node.args[0].value


def _is_pass(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.upper() == "PASS"
    if isinstance(node, ast.Attribute):
        return node.attr.upper() == "PASS"
    if isinstance(node, ast.Name):
        return node.id.upper() == "PASS"
    return False


def lint_python(path: Path, rel: str, source: str) -> list[Finding]:
    out: list[Finding] = []
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return [Finding(rel, exc.lineno or 1, exc.offset or 0, "GAL000", f"syntax error: {exc.msg}")]

    # GAL001 — boolean operators inside gates and vetoes
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(_decorator_name(d) in GATE_DECORATORS for d in fn.decorator_list):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.BoolOp):
                op = "and" if isinstance(node.op, ast.And) else "or"
                out.append(
                    Finding(
                        rel,
                        node.lineno,
                        node.col_offset,
                        "GAL001",
                        f"Python `{op}` inside gate `{fn.name}`; use kleene_{op} (SYSTEM_ARCHITECTURE §3.B.3a)",
                    )
                )
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                out.append(
                    Finding(
                        rel,
                        node.lineno,
                        node.col_offset,
                        "GAL001",
                        f"Python `not` inside gate `{fn.name}`; use kleene_not (SYSTEM_ARCHITECTURE §3.B.3a)",
                    )
                )

    # GAL002 — on_null PASS written in code
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "on_null" and _is_pass(node.value):
            out.append(
                Finding(
                    rel,
                    node.value.lineno,
                    node.value.col_offset,
                    "GAL002",
                    "on_null PASS is forbidden (SYSTEM_ARCHITECTURE §3.B.3)",
                )
            )
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values, strict=True):
                if isinstance(k, ast.Constant) and k.value == "on_null" and _is_pass(v):
                    out.append(
                        Finding(
                            rel,
                            v.lineno,
                            v.col_offset,
                            "GAL002",
                            "on_null PASS is forbidden (SYSTEM_ARCHITECTURE §3.B.3)",
                        )
                    )
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if value is not None and _is_pass(value):
                for t in targets:
                    name = t.attr if isinstance(t, ast.Attribute) else t.id if isinstance(t, ast.Name) else ""
                    if name.lower() == "on_null":
                        out.append(
                            Finding(
                                rel,
                                value.lineno,
                                value.col_offset,
                                "GAL002",
                                "on_null PASS is forbidden (SYSTEM_ARCHITECTURE §3.B.3)",
                            )
                        )

    # GAL003 / GAL004 — imports
    in_engine = rel.startswith("engine/")
    broker_ok = any(rel == a or (a.endswith("/") and rel.startswith(a)) for a in BROKER_ALLOWED)
    for node, module in _imports(tree):
        line, col = getattr(node, "lineno", 1), getattr(node, "col_offset", 0)
        if _module_matches(module, BROKER_MODULES) and not broker_ok:
            out.append(
                Finding(
                    rel,
                    line,
                    col,
                    "GAL003",
                    f"broker SDK `{module}` imported outside engine/exe/send_order.py and engine/plumbing/",
                )
            )
        if in_engine and _module_matches(module, LLM_MODULES):
            out.append(Finding(rel, line, col, "GAL004", f"LLM client `{module}` imported in engine/"))
    if in_engine:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and LLM_ENDPOINTS.search(node.value):
                out.append(Finding(rel, node.lineno, node.col_offset, "GAL004", "LLM endpoint named in engine/"))
    return out


def lint_config(rel: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    for i, line in enumerate(text.splitlines(), start=1):
        m = PASS_CONFIG.search(line)
        if m:
            out.append(Finding(rel, i, m.start(), "GAL002", "on_null PASS is forbidden (SYSTEM_ARCHITECTURE §3.B.3)"))
    return out


def iter_files(paths: Iterable[Path]) -> Iterator[Path]:
    for p in paths:
        if p.is_file():
            yield p
            continue
        for f in sorted(p.rglob("*")):
            if f.is_file() and not (set(f.relative_to(p).parts[:-1]) & SKIP_DIRS):
                yield f


def _allowed(found: list[Finding], text: str) -> list[Finding]:
    lines = text.splitlines()
    keep = []
    for f in found:
        line = lines[f.line - 1] if 0 < f.line <= len(lines) else ""
        if f.code not in ALLOW.findall(line):
            keep.append(f)
    return keep


def lint(paths: Iterable[Path], root: Path = ROOT) -> list[Finding]:
    findings: list[Finding] = []
    for f in iter_files(paths):
        rel = _rel(f, root)
        if rel.split("/", 1)[0] in SKIP_DIRS:
            continue
        if f.suffix == ".py":
            text = f.read_text(encoding="utf-8")
            findings += _allowed(lint_python(f, rel, text), text)
        elif f.suffix in CONFIG_SUFFIXES:
            text = f.read_text(encoding="utf-8", errors="replace")
            findings += _allowed(lint_config(rel, text), text)
    return findings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    targets = [Path(a) for a in args] or [ROOT]
    findings = lint(targets)
    for f in findings:
        print(f)
    if findings:
        print(f"spec_lint: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("spec_lint: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
