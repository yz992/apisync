"""Propose O1 model renames for verified request shapes."""

import ast
import copy
import io
import re
import tokenize

from apisync.fixer.stripe_s2 import Change, FileFix, UnsafeFix, _diff, _offsets, _span
from apisync.matcher import Match
from apisync.matcher.openai_o1 import (
    O1_CONTENT_NOTE,
    O1_ENV_NOTE,
    _dynamic_content,
    compatibility_reason,
    match_openai_python,
)
from apisync.records.models import ChangeRecord, ModelRenameFix


def _fix_openai_file(
    file: str, source: str, matches: list[Match], record: ChangeRecord
) -> tuple[FileFix, str]:
    if not isinstance(record.fix, ModelRenameFix):
        raise UnsafeFix("O1 has no model rename rule.")
    if record.fix.replacement in record.matcher.model_names:
        raise UnsafeFix("The replacement is also retired.")
    tree = ast.parse(source, type_comments=True)
    fresh = match_openai_python(source, file, record)
    if any(match not in fresh or not match.eligible_for_rewrite for match in matches):
        raise UnsafeFix("The O1 match or its request parameters could not be verified.")
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    lines, starts = _offsets(source)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    replacements = set()
    edits = []
    changes = []
    for match in matches:
        candidates = [
            call
            for call in calls
            if call.lineno == match.start_line
            and call.end_lineno == match.end_line
            and ast.get_source_segment(source, call) == match.snippet
        ]
        if len(candidates) != 1:
            raise UnsafeFix("The O1 call position is ambiguous.")
        call = candidates[0]
        ancestor = call
        while ancestor in parents:
            ancestor = parents[ancestor]
            if isinstance(ancestor, ast.JoinedStr):
                raise UnsafeFix("Calls inside f-strings cannot be safely rewritten.")
        reason = compatibility_reason(call, record)
        if reason:
            raise UnsafeFix(reason)
        models = [kw.value for kw in call.keywords if kw.arg == "model"]
        if len(models) != 1 or not isinstance(models[0], ast.Constant):
            raise UnsafeFix("The model is not a literal.")
        model = models[0]
        if id(model) in replacements:
            raise UnsafeFix("Two matches refer to the same model.")
        start, end = _span(model, lines, starts)
        literal = source[start:end]
        tokens = [
            token
            for token in tokenize.generate_tokens(io.StringIO(literal).readline)
            if token.type not in {tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER}
        ]
        if len(tokens) != 1 or tokens[0].type != tokenize.STRING:
            raise UnsafeFix("The model must be one string token.")
        parts = re.match(r"(?i)^([ru]*)(\"\"\"|'''|\"|')", literal)
        if parts is None:
            raise UnsafeFix("The model string style cannot be preserved.")
        quote = parts.group(2)
        replacement = parts.group(1) + quote + record.fix.replacement + quote
        edits.append((start, end, replacement))
        replacements.add(id(model))
        content_note = (
            f" {O1_CONTENT_NOTE}"
            if any(kw.arg in {"input", "messages"} and _dynamic_content(kw.value)
                   for kw in call.keywords)
            else ""
        )
        changes.append(
            Change(
                call.lineno,
                f"Replace {model.value} with {record.fix.replacement}. {record.fix.explanation} "
                f"{O1_ENV_NOTE}{content_note} Confidence: {record.fix.confidence}. Compatibility: "
                + ", ".join(map(str, record.fix.compatibility_urls))
                + f". Source: {record.source_url}",
            )
        )
    edits.sort()
    if any(left[1] > right[0] for left, right in zip(edits, edits[1:], strict=False)):
        raise UnsafeFix("The proposed edits overlap.")
    rewritten = source
    for start, end, replacement in reversed(edits):
        rewritten = rewritten[:start] + replacement + rewritten[end:]

    class Rename(ast.NodeTransformer):
        def visit_Constant(self, node: ast.Constant) -> ast.AST:
            if id(node) in replacements:
                node = copy.deepcopy(node)
                node.value = record.fix.replacement
            return node

    expected = Rename().visit(tree)
    if ast.dump(expected) != ast.dump(ast.parse(rewritten, type_comments=True)):
        raise UnsafeFix("The syntax tree changed beyond the model literals.")
    if any(m.eligible_for_rewrite for m in match_openai_python(rewritten, file, record)):
        raise UnsafeFix("The matcher still finds an eligible O1 call.")
    changes.sort(key=lambda change: change.line)
    return FileFix(file, "fixed", _diff(file, source, rewritten), tuple(changes)), rewritten
