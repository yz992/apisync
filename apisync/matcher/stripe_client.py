"""Recognise subscription calls on locally constructed StripeClient instances."""

import ast
from dataclasses import dataclass
from typing import Literal

ClientSource = Literal["per_call", "client_constructor", "sdk"]


@dataclass(frozen=True)
class ClientVersion:
    source: ClientSource
    value: str | None = None


@dataclass(frozen=True)
class ClientCall:
    params: dict[str, ast.expr]
    version: ClientVersion


def _dict_items(node: ast.AST) -> dict[str, ast.expr] | None:
    if not isinstance(node, ast.Dict):
        return None
    result = {}
    for key, value in zip(node.keys, node.values, strict=True):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            return None
        if key.value in result:
            return None
        result[key.value] = value
    return result


def _option_version(value: ast.expr | None, source: ClientSource) -> ClientVersion:
    # StripeClient and merge_options both use "value or default".
    if value is None or isinstance(value, ast.Constant) and value.value in (None, ""):
        return ClientVersion("sdk")
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return ClientVersion(source, value.value)
    return ClientVersion(source)


def _bindings(tree: ast.Module) -> dict[str, int]:
    counts: dict[str, int] = {}

    def add(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            add(node.id)
        elif isinstance(node, ast.arg):
            add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            add(node.rest)
    return counts


def client_calls(tree: ast.Module) -> dict[ast.Call, ClientCall]:
    """Prove direct, single-bound clients within a module or function scope."""
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    counts = _bindings(tree)
    if "*" in counts:
        return {}

    def scope(node: ast.AST) -> ast.AST:
        while node in parents:
            node = parents[node]
            if isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                return node
        return tree

    def before(definition: ast.AST, use: ast.AST) -> bool:
        return (definition.lineno, definition.col_offset) < (use.lineno, use.col_offset)

    def visible(definition: ast.AST, use: ast.AST) -> bool:
        defined_in = scope(definition)
        return (defined_in is tree or defined_in is scope(use)) and before(definition, use)

    imports: dict[str, tuple[str, ast.AST]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        owner = scope(node)
        if not isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node not in owner.body:
            continue
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            if counts.get(name) != 1:
                continue
            if isinstance(node, ast.Import) and alias.name == "stripe":
                imports[name] = ("module", node)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module == "stripe"
                and alias.name == "StripeClient"
            ):
                imports[name] = ("constructor", node)

    def constructor(call: ast.Call) -> bool:
        func = call.func
        if (
            isinstance(func, ast.Name)
            and func.id in imports
            and func.id not in mutated_constructors
        ):
            kind, definition = imports[func.id]
            return kind == "constructor" and visible(definition, call)
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "StripeClient"
            and isinstance(func.value, ast.Name)
            and func.value.id in imports
            and func.value.id not in mutated_constructors
        ):
            kind, definition = imports[func.value.id]
            return kind == "module" and visible(definition, call)
        return False

    mutated = set()
    mutated_constructors = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            base = node.value
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            if isinstance(base, ast.Name):
                mutated.add(base.id)
                if isinstance(node, ast.Attribute) and node.attr == "StripeClient":
                    mutated_constructors.add(base.id)
                elif isinstance(node, ast.Subscript):
                    mutated_constructors.add(base.id)

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"setattr", "delattr"}
            and node.args
            and isinstance(node.args[0], ast.Name)
        ):
            mutated.add(node.args[0].id)
            if (
                len(node.args) < 2
                or not isinstance(node.args[1], ast.Constant)
                or (node.args[1].value == "StripeClient")
            ):
                mutated_constructors.add(node.args[0].id)

    clients: dict[str, tuple[ast.AST, ClientVersion]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        else:
            continue
        owner = scope(node)
        if (
            not isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef))
            or node not in owner.body
            or not isinstance(target, ast.Name)
            or counts.get(target.id) != 1
            or target.id in mutated
            or not isinstance(value, ast.Call)
            or not constructor(value)
        ):
            continue
        if len(value.args) > 1 and not any(isinstance(arg, ast.Starred) for arg in value.args):
            continue
        if not value.args and not any(kw.arg in {"api_key", None} for kw in value.keywords):
            continue
        keywords = [kw.value for kw in value.keywords if kw.arg == "stripe_version"]
        if any(kw.arg is None for kw in value.keywords) or any(
            isinstance(arg, ast.Starred) for arg in value.args
        ):
            version = ClientVersion("client_constructor")
        else:
            version = _option_version(keywords[0] if keywords else None, "client_constructor")
        clients[target.id] = node, version

    result = {}
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        if call.func.attr not in {"update", "resume", "update_async", "resume_async"}:
            continue
        service = call.func.value
        if not isinstance(service, ast.Attribute) or service.attr != "subscriptions":
            continue
        base = service.value
        if isinstance(base, ast.Attribute) and base.attr == "v1":
            base = base.value
        if not isinstance(base, ast.Name) or base.id not in clients:
            continue
        definition, version = clients[base.id]
        if not visible(definition, call):
            continue
        if not 1 <= len(call.args) <= 3 or any(isinstance(a, ast.Starred) for a in call.args):
            continue
        keywords = {kw.arg: kw.value for kw in call.keywords}
        if (
            None in keywords
            or set(keywords) - {"params", "options"}
            or len(keywords) != len(call.keywords)
        ):
            continue
        if (
            len(call.args) >= 2
            and "params" in keywords
            or len(call.args) >= 3
            and "options" in keywords
        ):
            continue
        params = call.args[1] if len(call.args) >= 2 else keywords.get("params")
        items = _dict_items(params) if params is not None else None
        if items is None or "billing_cycle_anchor" not in items:
            continue
        options = call.args[2] if len(call.args) >= 3 else keywords.get("options")
        if options is not None and not (
            isinstance(options, ast.Constant) and options.value is None
        ):
            option_items = _dict_items(options)
            if option_items is None:
                version = ClientVersion("per_call")
            elif "stripe_version" in option_items:
                override = _option_version(option_items["stripe_version"], "per_call")
                if override.source != "sdk":
                    version = override
        result[call] = ClientCall(items, version)
    return result
