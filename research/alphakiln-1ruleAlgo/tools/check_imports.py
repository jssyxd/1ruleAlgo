"""Static check: every `from <repo module> import <name>` must resolve to a real name.

Run:  python3 tools/check_imports.py [ROOT]

`operator/` shadows the stdlib `operator` module, so `import operator.e2e` fails and no
import-based smoke test can reach the operator's imports. This parses the sources instead and
resolves each from-import against the target module's top-level bindings.
"""

from __future__ import annotations

import ast
import os
import sys
from collections.abc import Sequence
from pathlib import Path

SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", "vendor"})
COMPOUND = (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)


def source_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED_DIRS and not d.startswith("."))
        found.extend(Path(dirpath, name) for name in sorted(filenames) if name.endswith(".py"))
    return found


def module_roots(root: Path) -> dict[str, Path]:
    """Top-level names importable from the repo root, mapped to the file or directory behind them."""
    roots: dict[str, Path] = {}
    for entry in sorted(root.iterdir()):
        if entry.name.startswith(".") or entry.name in SKIPPED_DIRS:
            continue
        if entry.is_file() and entry.suffix == ".py":
            roots[entry.stem] = entry
        elif entry.is_dir() and entry.name not in sys.stdlib_module_names:
            # A directory without `__init__.py` is still a namespace package, unless a stdlib
            # module of the same name wins the import — which is exactly `operator/`.
            if (entry / "__init__.py").is_file() or any(entry.glob("*.py")):
                roots[entry.name] = entry
    return roots


def resolve(base: Path, parts: Sequence[str]) -> tuple[str, Path | None, Path | None]:
    """Walk `parts` under `base`; return (status, module file, package directory)."""
    current = base
    if not parts:
        init = current / "__init__.py"
        return "ok", init if init.is_file() else None, current
    for index, part in enumerate(parts):
        module = current / f"{part}.py"
        package = current / part
        if index < len(parts) - 1:
            if not package.is_dir():
                return "missing", None, None
            current = package
            continue
        if (package / "__init__.py").is_file():
            return "ok", package / "__init__.py", package
        if module.is_file():
            return "ok", module, None
        if package.is_dir():
            return "ok", None, package
        return "missing", None, None
    return "missing", None, None


def locate(
    node: ast.ImportFrom, importer: Path, root: Path, roots: dict[str, Path]
) -> tuple[str, Path | None, Path | None]:
    parts = node.module.split(".") if node.module else []
    if node.level:
        base = importer.parent
        for _ in range(node.level - 1):
            base = base.parent
        if base != root and root not in base.parents:
            return "skip", None, None
        if any(part in SKIPPED_DIRS or part.startswith(".") for part in base.relative_to(root).parts):
            return "skip", None, None
        return resolve(base, parts)
    if parts and parts[0] in roots:
        return resolve(root, parts)
    # Scripts run as `python3 <dir>/<script>.py` import their siblings by bare name.
    sibling = importer.parent
    if parts and ((sibling / f"{parts[0]}.py").is_file() or (sibling / parts[0]).is_dir()):
        return resolve(sibling, parts)
    return "skip", None, None


def target_names(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Starred):
        return target_names(node.value)
    if isinstance(node, (ast.Tuple, ast.List)):
        return {name for element in node.elts for name in target_names(element)}
    return set()


def top_level_names(path: Path) -> set[str]:
    """Names bound by executing a module, excluding anything bound inside a function or class."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names |= target_names(target)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            names |= target_names(node.target)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, COMPOUND):
            for field in ("body", "orelse", "finalbody"):
                pending.extend(getattr(node, field, []))
            if isinstance(node, ast.Try):
                for handler in node.handlers:
                    pending.extend(handler.body)
                    if handler.name:
                        names.add(handler.name)
            if isinstance(node, (ast.For, ast.AsyncFor)):
                names |= target_names(node.target)
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        names |= target_names(item.optional_vars)
    return names


def statement_text(node: ast.ImportFrom, alias: ast.alias) -> str:
    return f"from {'.' * node.level}{node.module or ''} import {alias.name}"


def check(root: Path) -> tuple[int, list[str]]:
    roots = module_roots(root)
    cache: dict[Path, set[str]] = {}
    findings: list[str] = []
    files = source_files(root)
    for path in files:
        shown = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            findings.append(f"{shown}:0  cannot parse ({exc.__class__.__name__}: {exc})")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            status, module_file, package_dir = locate(node, path, root, roots)
            if status == "skip":
                continue
            if status == "missing":
                findings.append(
                    f"{shown}:{node.lineno}  `from {'.' * node.level}{node.module or ''} import ...`"
                    " -> module not found"
                )
                continue
            if module_file is not None and module_file not in cache:
                try:
                    cache[module_file] = top_level_names(module_file)
                except (OSError, SyntaxError, UnicodeDecodeError) as exc:
                    cache[module_file] = set()
                    findings.append(
                        f"{module_file.relative_to(root)}:0  cannot parse"
                        f" ({exc.__class__.__name__}: {exc})"
                    )
            available = cache.get(module_file, set()) if module_file is not None else set()
            for alias in node.names:
                if alias.name == "*" or alias.name in available:
                    continue
                if package_dir is not None and (
                    (package_dir / f"{alias.name}.py").is_file() or (package_dir / alias.name).is_dir()
                ):
                    continue
                findings.append(
                    f"{shown}:{node.lineno}  `{statement_text(node, alias)}`"
                    " -> name not defined at module top level"
                )
    return len(files), findings


def main(argv: Sequence[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
    scanned, findings = check(root)
    for finding in findings:
        print(finding)
    print(f"check_imports: {scanned} files, {len(findings)} findings")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
