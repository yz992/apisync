"""Find O1 calls on proven local OpenAI clients and flag other literal references."""

import ast
from pathlib import PurePath

from apisync.matcher.stripe_client import _bindings
from apisync.matcher.stripe_s2 import MAX_SOURCE_BYTES, SKIPPED_DIRECTORIES, Match
from apisync.records.models import ChangeRecord, ModelRenameFix


def _clients(tree: ast.Module) -> set[ast.Call]:
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    counts = _bindings(tree)
    if "*" in counts:
        return set()

    def scope(node: ast.AST) -> ast.AST:
        while node in parents:
            node = parents[node]
            if isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                return node
        return tree

    def visible(definition: ast.AST, use: ast.AST) -> bool:
        return (scope(definition) is tree or scope(definition) is scope(use)) and (
            definition.lineno,
            definition.col_offset,
        ) < (use.lineno, use.col_offset)

    mutated = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
            node.ctx, (ast.Store, ast.Del)
        ):
            base = node.value
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            if isinstance(base, ast.Name):
                mutated.add(base.id)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"setattr", "delattr"}
            and node.args
            and isinstance(node.args[0], ast.Name)
        ):
            mutated.add(node.args[0].id)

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
            if counts.get(name) != 1 or name in mutated:
                continue
            if isinstance(node, ast.Import) and alias.name == "openai":
                imports[name] = ("module", node)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module == "openai"
                and alias.name in {"OpenAI", "AsyncOpenAI"}
            ):
                imports[name] = ("constructor", node)

    def constructor(call: ast.Call) -> bool:
        if call.args or any(
            kw.arg not in {"api_key", "organization", "project", "timeout", "max_retries"}
            for kw in call.keywords
        ):
            return False
        func = call.func
        if isinstance(func, ast.Name) and func.id in imports:
            kind, definition = imports[func.id]
            return kind == "constructor" and visible(definition, call)
        if (
            isinstance(func, ast.Attribute)
            and func.attr in {"OpenAI", "AsyncOpenAI"}
            and isinstance(func.value, ast.Name)
            and func.value.id in imports
        ):
            kind, definition = imports[func.value.id]
            return kind == "module" and visible(definition, call)
        return False

    clients = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        else:
            continue
        owner = scope(node)
        if (
            isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef))
            and node in owner.body
            and isinstance(target, ast.Name)
            and counts.get(target.id) == 1
            and target.id not in mutated
            and isinstance(value, ast.Call)
            and constructor(value)
        ):
            clients[target.id] = node

    proven = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "create":
            continue
        service = node.func.value
        if not isinstance(service, ast.Attribute):
            continue
        if service.attr == "responses":
            base = service.value
        elif (
            service.attr == "completions"
            and isinstance(service.value, ast.Attribute)
            and service.value.attr == "chat"
        ):
            base = service.value.value
        else:
            continue
        if isinstance(base, ast.Name) and base.id in clients and visible(clients[base.id], node):
            proven.add(node)
    return proven


def _api_create(call: ast.Call) -> bool:
    if not isinstance(call.func, ast.Attribute) or call.func.attr != "create":
        return False
    service = call.func.value
    return isinstance(service, ast.Attribute) and (
        service.attr == "responses"
        or (
            service.attr == "completions"
            and isinstance(service.value, ast.Attribute)
            and service.value.attr == "chat"
        )
    )


def _endpoint(call: ast.Call) -> str:
    return "responses" if call.func.value.attr == "responses" else "chat"


def _text(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


O1_ENV_NOTE = "apisync cannot see environment variables set outside the repo."
O1_CONTENT_NOTE = "The content could not be checked; test your prompts."


def _dynamic_content(node: ast.AST) -> bool:
    return isinstance(node, (ast.Name, ast.JoinedStr))


def _messages(node: ast.AST) -> bool:
    if not isinstance(node, ast.List) or not node.elts:
        return False
    for item in node.elts:
        if not isinstance(item, ast.Dict) or len(item.keys) != 2:
            return False
        if not all(
            isinstance(key, ast.Constant) and isinstance(key.value, str) for key in item.keys
        ):
            return False
        fields = {key.value: value for key, value in zip(item.keys, item.values, strict=True)}
        if set(fields) != {"role", "content"} or not _text(fields["content"]):
            return False
        role = fields["role"]
        if not isinstance(role, ast.Constant) or role.value != "user":
            return False
    return True


def compatibility_reason(call: ast.Call, record: ChangeRecord) -> str | None:
    """Accept only documented text-only shapes and literal streaming flags."""
    if not isinstance(record.fix, ModelRenameFix):
        return "The record has no verified model compatibility rules."
    endpoint = _endpoint(call)
    if call.args or any(kw.arg is None for kw in call.keywords):
        return "Positional arguments or expanded options cannot be verified."
    kwargs = {kw.arg: kw.value for kw in call.keywords}
    if len(kwargs) != len(call.keywords):
        return "Duplicate parameters cannot be verified."
    allowed = record.fix.supported_parameters.get(endpoint, [])
    if set(kwargs) - {"model", *allowed}:
        return "Some request parameters are not verified for the replacement model."
    required = "input" if endpoint == "responses" else "messages"
    if required not in kwargs:
        return "The required text input could not be verified."
    for name, value in kwargs.items():
        if name == "model":
            continue
        if name == "input" and (_text(value) or _dynamic_content(value)):
            continue
        if name == "messages" and (_messages(value) or _dynamic_content(value)):
            continue
        if name == "stream" and isinstance(value, ast.Constant) and isinstance(value.value, bool):
            continue
        return f"The value of {name!r} cannot be verified for the replacement model."
    return None


def _unproven_reasons(tree: ast.Module) -> dict[str, str]:
    """Describe obvious client configurations without retaining argument values."""
    constructors = {"OpenAI": "standard", "AsyncOpenAI": "standard",
                    "AzureOpenAI": "azure", "AsyncAzureOpenAI": "azure"}
    names = dict(constructors)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "openai" and node.level == 0:
            for alias in node.names:
                if alias.name in constructors:
                    names[alias.asname or alias.name] = constructors[alias.name]
    reasons = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        else:
            continue
        if not isinstance(target, ast.Name) or not isinstance(value, ast.Call):
            continue
        func = value.func
        name = func.id if isinstance(func, ast.Name) else (
            func.attr if isinstance(func, ast.Attribute) else None
        )
        if names.get(name) == "azure":
            reasons[target.id] = "Azure client requires manual review."
        elif names.get(name) == "standard" and any(kw.arg == "base_url" for kw in value.keywords):
            reasons[target.id] = "Custom base_url client requires manual review."
    return reasons


def match_openai_python(
    source: str, file: str, record: ChangeRecord, *, report_unproven: bool = False
) -> list[Match]:
    """Match exact retired IDs. Unproven model arguments are skipped."""
    path = PurePath(file)
    if (
        record.id != "O1"
        or record.provider != "openai"
        or path.suffix != ".py"
        or any(part in SKIPPED_DIRECTORIES for part in path.parts[:-1])
        or len(source.encode("utf-8")) > MAX_SOURCE_BYTES
    ):
        return []
    try:
        tree = ast.parse(source, filename=file)
        proven = _clients(tree)
    except (SyntaxError, ValueError, RecursionError):
        return []
    names = set(record.matcher.model_names)
    model_args = set()
    matches = []

    def add(node: ast.AST, kind: str, reason: str | None) -> None:
        segment = ast.get_source_segment(source, node)
        if segment is not None and node.end_lineno is not None:
            matches.append(
                Match(
                    file,
                    node.lineno,
                    node.end_lineno,
                    segment if kind == "match" else "",
                    record.id,
                    kind == "match" and reason is None,
                    "affected",
                    "model",
                    kind,
                    (reason if kind == "review_manually" else f"{reason} {O1_ENV_NOTE}")
                    if reason else None,
                )
            )

    reasons = _unproven_reasons(tree) if report_unproven else {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg == "model":
                if _api_create(node):
                    model_args.add(kw.value)
                if _text(kw.value) and kw.value.value in names:
                    if node in proven:
                        add(node, "match", compatibility_reason(node, record))
                    elif report_unproven and _api_create(node):
                        service = node.func.value
                        base = service.value
                        if service.attr == "completions":
                            base = service.value.value
                        reason = reasons.get(base.id) if isinstance(base, ast.Name) else None
                        add(node, "review_manually", reason or "The client could not be verified.")

    # Exact standalone strings are useful leads, but never automatic changes.
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    docstrings = set()
    for owner in ast.walk(tree):
        if isinstance(owner, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if owner.body and isinstance(owner.body[0], ast.Expr):
                docstrings.add(owner.body[0].value)
    for node in ast.walk(tree):
        if not _text(node) or node.value not in names or node in model_args or node in docstrings:
            continue
        parent = parents.get(node)
        if isinstance(parent, (ast.JoinedStr, ast.FormattedValue)):
            continue
        add(node, "review_manually", "This literal is outside a proven OpenAI model argument.")
    return sorted(matches, key=lambda match: (match.start_line, match.end_line, match.snippet))
