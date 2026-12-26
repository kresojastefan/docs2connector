"""AST allowlist applied to generated code before it runs, even inside the sandbox."""

from __future__ import annotations

import ast

ALLOWED_IMPORTS = {
    "__future__", "abc", "base64", "collections", "contextlib", "csv", "dataclasses", "datetime",
    "decimal", "email.utils", "enum", "functools", "hashlib", "hmac", "html", "httpx", "io",
    "itertools", "json", "logging", "math", "os", "random", "re", "string", "threading", "time",
    "types", "typing", "urllib.parse", "uuid", "xml.etree.ElementTree",
}  # fmt: skip
BANNED_NAMES = {
    "eval", "exec", "compile", "open", "input", "breakpoint", "globals", "locals", "vars",
    "__import__", "__builtins__", "__loader__", "__spec__", "delattr", "exit", "quit",
}  # fmt: skip
ALLOWED_DUNDERS = {
    "__init__", "__name__", "__class__", "__doc__", "__enter__", "__exit__", "__iter__",
    "__next__", "__repr__", "__str__", "__len__", "__post_init__", "__all__", "__version__",
    "__cause__", "__annotations__", "__future__",
}  # fmt: skip
# Modules reachable as attributes of allowed ones (httpx._utils.os...), and process calls.
BANNED_ATTRS = {
    "os", "sys", "subprocess", "builtins", "importlib", "socket", "shutil", "pathlib", "ctypes",
    "system", "popen", "modules", "f_globals", "f_locals", "f_back", "gi_frame", "tb_frame",
    "_pool", "_os", "_sys", "_io", "_socket", "_inspect", "_types",
}  # fmt: skip
ALLOWED_OS = {"environ", "getenv"}
# File access through allowed modules, whatever name they were imported under.
FILE_ATTRS = {
    "open", "open_code", "FileIO", "FileHandler", "WatchedFileHandler", "BaseRotatingHandler",
    "RotatingFileHandler", "TimedRotatingFileHandler", "SocketHandler", "iterparse",
}  # fmt: skip
# Names too common to ban everywhere, so they are banned on these modules only.
BANNED_MEMBERS = {
    "xml.etree.ElementTree": {"parse"},
    "httpx": {"main"},
    "base64": {"main"},
    "logging": {"basicConfig", "handlers", "config"},
}
# The rest of `types` can build code objects and functions by hand.
ALLOWED_TYPES = {
    "TracebackType", "SimpleNamespace", "MappingProxyType", "GeneratorType", "NoneType",
    "GenericAlias", "UnionType",
}  # fmt: skip
MAX_SOURCE = 80_000


def _import_ok(module: str, extra: set[str]) -> bool:
    allowed = ALLOWED_IMPORTS | extra
    return module in allowed or any(module.startswith(a + ".") for a in extra | {"collections"})


def _dotted(node: ast.expr) -> list[str]:
    """["a", "b", "c"] for the expression a.b.c, and [] for anything else."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return [node.id, *reversed(parts)] if isinstance(node, ast.Name) else []


def _module_names(tree: ast.AST) -> dict[str, str]:
    """Local name -> module or its member, for imports and for `x = module.member`."""
    names = {}
    aliases: list[tuple[ast.expr, ast.expr | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
        elif isinstance(node, ast.Assign):
            aliases += [(target, node.value) for target in node.targets]
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            aliases.append((node.target, node.value))
    for _ in range(3):  # an alias of an alias of an alias
        for target, value in aliases:
            path = _dotted(value) if value else []
            if isinstance(target, ast.Name) and path and path[0] in names:
                names.setdefault(target.id, ".".join([names[path[0]], *path[1:]]))
    return names


def _attribute(name: str, value: ast.expr, modules: dict[str, str]) -> str | None:
    """Why reading `value.name` is refused."""
    owner = modules.get(ast.unparse(value), "")
    path = _dotted(value)
    in_module = bool(path) and path[0] in modules
    # QA tests may use the private parts of the connector they test.
    is_connector = in_module and modules[path[0]].split(".")[0] == "connector"
    if name.startswith("__") and name.endswith("__") and name not in ALLOWED_DUNDERS:
        return f"access to {name} is not allowed"
    if name in FILE_ATTRS or name in BANNED_MEMBERS.get(owner, set()):
        return f".{name} can access files or run a program"
    if name in BANNED_ATTRS:
        return f"access to .{name} is not allowed"
    if in_module and not is_connector and name.startswith("_") and not name.startswith("__"):
        return f"{name} is private to its module"
    if in_module and name in ("types", "inspect"):
        return f"access to .{name} is not allowed"
    if owner == "os" and name not in ALLOWED_OS:
        return f"os.{name} is not allowed"
    if owner == "types" and name not in ALLOWED_TYPES:
        return f"types.{name} is not allowed"
    return None


def _changes_httpx(target: ast.expr, modules: dict[str, str]) -> bool:
    """The harness limits and records requests by wrapping httpx, so connectors may not change it.
    QA tests may: faking a response that way is normal in a test."""
    path = _dotted(target)
    return bool(path) and ("httpx" in path[1:] or modules.get(path[0], "").startswith("httpx"))


def check_source(source: str, *, extra_imports: set[str] | None = None) -> list[str]:
    """Return violations; an empty list means the source may be run in the sandbox."""
    if len(source) > MAX_SOURCE:
        return [f"source is longer than {MAX_SOURCE} characters"]
    try:
        return _violations(ast.parse(source), extra_imports or set())
    except SyntaxError as e:
        return [f"line {e.lineno}: syntax error: {e.msg}"]
    except (RecursionError, MemoryError, ValueError) as e:
        return [f"the source cannot be parsed ({type(e).__name__})"]


def _violations(tree: ast.Module, extra: set[str]) -> list[str]:
    bad: list[str] = []
    modules = _module_names(tree)
    is_connector = "connector" not in extra
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            for a in node.names:
                if not _import_ok(a.name, extra):
                    bad.append(f"line {line}: import of {a.name} is not allowed")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            full = [f"{module}.{a.name}" for a in node.names]
            if node.level or not (
                _import_ok(module, extra) or all(_import_ok(f, extra) for f in full)
            ):
                bad.append(f"line {line}: import from {module or '.'} is not allowed")
            banned = FILE_ATTRS | BANNED_MEMBERS.get(module, set())
            for a in node.names:
                if a.name in banned or a.name == "*":
                    bad.append(f"line {line}: {module}.{a.name} is not allowed")
            if module == "os" and any(a.name not in ALLOWED_OS for a in node.names):
                bad.append(f"line {line}: only os.environ and os.getenv are allowed")
            if module == "types" and any(a.name not in ALLOWED_TYPES for a in node.names):
                bad.append(f"line {line}: only {sorted(ALLOWED_TYPES)} are allowed from types")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES:
                bad.append(f"line {line}: {node.id} is not allowed")
            if node.id in ("getattr", "setattr") and id(node) not in called:
                bad.append(f"line {line}: {node.id} may only be called directly")
        elif isinstance(node, ast.Attribute):
            why = _attribute(node.attr, node.value, modules)
            if why:
                bad.append(f"line {line}: {why}")
            changes = not isinstance(node.ctx, ast.Load) and _changes_httpx(node, modules)
            if is_connector and changes:
                bad.append(f"line {line}: httpx may not be changed")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("getattr", "setattr")
        ):
            name = node.args[1] if len(node.args) > 1 else None
            if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
                bad.append(f"line {line}: {node.func.id} needs a literal attribute name")
                continue
            why = _attribute(name.value, node.args[0], modules)
            if why:
                bad.append(f"line {line}: {why}")
            changes = node.func.id == "setattr" and _changes_httpx(node.args[0], modules)
            if is_connector and changes:
                bad.append(f"line {line}: httpx may not be changed")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if v.startswith("__") and v.endswith("__") and v not in ALLOWED_DUNDERS and len(v) > 4:
                bad.append(f"line {line}: string {v!r} is not allowed")
    return bad
