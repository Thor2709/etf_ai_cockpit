"""sha256 of the compiled kernels and the static import closure of one etf_cockpit module (cache keys).

Kept free of heavy imports: the test harness calls it in every pytest process.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path


def code_digest(package: Path, root_module: str) -> str:
    """sha256 of the compiled kernels and the static import closure of ``root_module`` in ``package``.

    Every ``import`` inside etf_cockpit counts (module and function level, relative ones too), transitively, with the
    parent packages. A dynamic import or an unresolved module falls back to every source file of the package.
    """

    import etf_kernels.etf_kernels as compiled

    def inside(name: str | None) -> bool:
        return name is not None and (name == "etf_cockpit" or name.startswith("etf_cockpit."))

    def module_file(name: str) -> Path | None:
        base = package.joinpath(*name.split(".")[1:])
        return next((path for path in (base.with_suffix(".py"), base / "__init__.py") if path.is_file()), None)

    files: set[Path] | None = set()
    todo = [root_module]
    while todo and files is not None:
        name = todo.pop()
        path = module_file(name)
        if path is None:
            if package.joinpath(*name.split(".")[1:]).is_dir():
                continue  # a namespace package (no __init__.py) has no code of its own
            files = None
            break
        if path in files:
            continue
        files.add(path)
        parts = name.split(".")
        todo += [".".join(parts[:end]) for end in range(1, len(parts))]  # parent packages run first
        package_parts = parts if path.name == "__init__.py" else parts[:-1]
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                todo += [alias.name for alias in node.names if inside(alias.name)]
            elif isinstance(node, ast.ImportFrom):
                base = node.module
                if node.level:
                    base = ".".join(package_parts[: len(package_parts) - node.level + 1] + ([base] if base else []))
                if inside(base):
                    todo += [base] + [f"{base}.{alias.name}" for alias in node.names if module_file(f"{base}.{alias.name}")]
            elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in {"import_module", "__import__"}:
                target = node.args[0] if node.args else None
                if not (isinstance(target, ast.Constant) and isinstance(target.value, str) and not target.value.startswith(".")):
                    files = None
                    break
                if inside(target.value):
                    todo.append(target.value)  # a constant module name resolves like an import statement
    digest = hashlib.sha256(Path(compiled.__file__).read_bytes())
    for path in sorted(files if files is not None else package.rglob("*.py")):
        # LF and CRLF checkouts of one git tree (core.autocrlf) give one key; the kernel bytes above stay raw.
        digest.update(path.relative_to(package).as_posix().encode("utf-8") + b"\0" + path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()
