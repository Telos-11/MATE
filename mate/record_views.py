"""Check common direct HTML writes in generated records apps without running their scripts."""

import tree_sitter_javascript
from tree_sitter import Language, Parser, Query, QueryCursor

from .domain import BadOutput

JAVASCRIPT = Language(tree_sitter_javascript.language())
WRITES = Query(
    JAVASCRIPT,
    "[(assignment_expression) (augmented_assignment_expression) (call_expression)] @write",
)
DECLARATIONS = Query(
    JAVASCRIPT,
    """
    (program (lexical_declaration "const"
        (variable_declarator name: (identifier) @constant)))
    (variable_declarator name: (_) @binding)
    (formal_parameters) @parameters
    (arrow_function parameter: (identifier) @shadow)
    (catch_clause parameter: (_) @parameters)
    (for_in_statement left: (_) @parameters)
    [(function_declaration name: (identifier) @shadow)
     (function_expression name: (identifier) @shadow)
     (class_declaration name: (identifier) @shadow)]
    """,
)


def _unshadowed_constants(root):
    # Only flag simple top-level const bindings. If another declaration or
    # parameter may shadow a name anywhere, leave that name out of this check.
    names = QueryCursor(DECLARATIONS).captures(root)
    declared = set(names.get("constant", ()))
    constants = {node.text for node in declared}
    if not constants:
        return constants
    for node in names.get("shadow", ()):
        constants.discard(node.text)
    pending = list(names.get("parameters", ()))
    pending.extend(node for node in names.get("binding", ()) if node not in declared)
    while pending and constants:
        node = pending.pop()
        if node.type in ("identifier", "shorthand_property_identifier_pattern"):
            constants.discard(node.text)
        else:
            pending.extend(node.named_children)
    return constants


def _property(node):
    if node is None:
        return None
    name = node.child_by_field_name("property")
    if name is not None:
        return name.text
    index = node.child_by_field_name("index")
    if index is not None and index.type == "string":
        return index.text[1:-1]
    return None


def _html_value(node):
    if node.type == "call_expression":
        if _property(node.child_by_field_name("function")) == b"insertAdjacentHTML":
            args = node.child_by_field_name("arguments")
            if args is not None:
                values = [x for x in args.named_children if x.type != "comment"]
                if len(values) >= 2:
                    return values[1]
    elif _property(node.child_by_field_name("left")) in (b"innerHTML", b"outerHTML"):
        return node.child_by_field_name("right")
    return None


def check_record_views(scripts):
    parser = Parser(JAVASCRIPT)
    for script in scripts:
        tree = parser.parse(script.encode())
        if tree.root_node.has_error:
            raise BadOutput("A JavaScript syntax check failed.")
        writes = QueryCursor(WRITES).captures(tree.root_node)
        constants = _unshadowed_constants(tree.root_node)
        for node in writes.get("write", ()):
            left = node.child_by_field_name("left")
            if left and left.type == "identifier" and left.text in constants:
                raise BadOutput(
                    f"Reassignment of a const on script line {node.start_point.row + 1}. "
                    "Reload the records from the API after each save or delete. "
                    "Use let for variables that must be reassigned."
                )
            value = _html_value(node)
            if value is None or value.type == "string":
                continue
            if value.type == "template_string" and not any(
                x.type == "template_substitution" for x in value.named_children
            ):
                continue
            raise BadOutput(
                f"Dynamic HTML on script line {node.start_point.row + 1}. "
                "Create record rows with document.createElement. Set textContent for "
                "record values, attach event listeners and clear lists with replaceChildren(). "
                "Use only fixed string literals with innerHTML, outerHTML or insertAdjacentHTML."
            )
