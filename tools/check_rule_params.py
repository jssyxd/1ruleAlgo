"""Fail when a rule parameter is written as a literal outside nautilus/rule.py.

Run:  python3 -m tools.check_rule_params [repo_root]

The rule parameters (lookback, daily entry cap, stop dollars, day boundary, exit mode) have
one owner: `nautilus.rule.RuleParams`. A literal copy anywhere else in `nautilus/` or in
`operator/factors/` is a finding, because the copies drifted before and nothing caught it.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

OWNER_MODULE = "nautilus.rule"
OWNER_FILE = "nautilus/rule.py"

# Names of the parameters themselves: a literal bound to one of these is a copy of the rule.
PARAM_NAMES = frozenset(
    {"lookback", "max_entries_per_day", "stop_dollars", "day_boundary_tz", "day_boundary_hour"}
)
# Module-level constants that hold a rule parameter.
CONST_NAMES = frozenset(
    {"LOOKBACK", "MAX_ENTRIES", "MAX_ENTRIES_PER_DAY", "STOP_DOLLARS", "DAY_BOUNDARY_TZ", "DAY_BOUNDARY_HOUR"}
)

# Scanned packages. `audit/` re-derives the rule independently on purpose (see AGENTS.md), so it
# is not a copy of this rule. `operator/factors/` is this repo's own factor code, and the causal
# gate runs it against the same rule, so a literal there is a copy like any other.
SCANNED = ("nautilus", "operator/factors")


def _literal(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant)


def findings(path: Path, tree: ast.Module) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in PARAM_NAMES and _literal(node.value):
            out.append(f"{path}:{node.lineno}  `{node.arg}={ast.unparse(node.value)}` is a literal rule parameter")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if names & (PARAM_NAMES | CONST_NAMES) and _literal(node.value):
                name = sorted(names & (PARAM_NAMES | CONST_NAMES))[0]
                out.append(f"{path}:{node.lineno}  `{name} = {ast.unparse(node.value)}` is a literal rule parameter")
        elif isinstance(node, ast.ImportFrom) and node.module != OWNER_MODULE:
            for alias in node.names:
                if alias.name in CONST_NAMES:
                    out.append(
                        f"{path}:{node.lineno}  `{ast.unparse(node)}` re-exports the rule constant; "
                        f"import it from {OWNER_MODULE}"
                    )
    return out


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    problems: list[str] = []
    files = 0
    for package in SCANNED:
        for path in sorted((root / package).glob("*.py")):
            if path.relative_to(root).as_posix() == OWNER_FILE:
                continue
            files += 1
            problems.extend(findings(path.relative_to(root), ast.parse(path.read_text(), filename=str(path))))
    for line in problems:
        print(line)
    print(f"{files} files scanned, {len(problems)} findings")
    if problems:
        print(f"Take the value from {OWNER_MODULE}.RuleParams instead of writing it here.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
