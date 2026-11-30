"""The dependency rule, checked on the source with :mod:`ast`.

The domain imports only the standard library and itself. The application layer
imports only the domain and itself. Neither imports a framework or asyncio.
"""

import ast
from pathlib import Path
from types import ModuleType

import pytest

import exchange_sandbox.application
import exchange_sandbox.domain

FRAMEWORKS = {"fastapi", "starlette", "pydantic", "httpx", "uvicorn", "websockets", "asyncio"}


def imported_modules(path: Path, package: str) -> list[str]:
    """Absolute names of the modules imported by ``path``, a module of ``package``."""
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                names.append(node.module or "")
                continue
            parts = package.split(".")
            base = parts[: len(parts) - (node.level - 1)]
            names.append(".".join([*base, *([node.module] if node.module else [])]))
    return names


def layer_imports(layer: ModuleType) -> list[tuple[str, str]]:
    """``(file, imported module)`` for every module file under the ``layer`` package."""
    assert layer.__file__ is not None
    root = Path(layer.__file__).parent
    files = sorted(root.rglob("*.py"))
    assert files, f"no modules found under {layer.__name__}"
    found = []
    for path in files:
        package = ".".join([layer.__name__, *path.relative_to(root).parent.parts])
        found += [(path.name, name) for name in imported_modules(path, package)]
    return found


def violations(layer: ModuleType, allowed: set[str]) -> list[str]:
    problems = []
    for file, name in layer_imports(layer):
        parts = name.split(".")
        foreign = parts[0] == "exchange_sandbox" and (len(parts) < 2 or parts[1] not in allowed)
        if parts[0] in FRAMEWORKS or foreign:
            problems.append(f"{file} imports {name}")
    return problems


def test_domain_imports_nothing_outside_the_domain() -> None:
    assert violations(exchange_sandbox.domain, allowed={"domain"}) == []


def test_application_imports_only_the_domain() -> None:
    assert violations(exchange_sandbox.application, allowed={"application", "domain"}) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import asyncio", ["asyncio"]),
        ("from fastapi import APIRouter", ["fastapi"]),
        ("from . import model", ["pkg.domain"]),
        ("from .model import Order", ["pkg.domain.model"]),
        ("from ..state import Sandbox", ["pkg.state"]),
    ],
)
def test_import_resolution(tmp_path: Path, source: str, expected: list[str]) -> None:
    module = tmp_path / "m.py"
    module.write_text(source + "\n")
    assert imported_modules(module, "pkg.domain") == expected


def test_a_violation_is_reported(tmp_path: Path) -> None:
    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "bad.py").write_text("import asyncio\nfrom ..state import Sandbox\n")
    layer = ModuleType("exchange_sandbox.domain")
    layer.__file__ = str(tmp_path / "__init__.py")
    assert violations(layer, allowed={"domain"}) == [
        "bad.py imports asyncio",
        "bad.py imports exchange_sandbox.state",
    ]
