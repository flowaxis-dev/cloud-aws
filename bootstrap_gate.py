"""Fail-closed gate for CloudFormation bootstrap templates and change sets.

Standard library only. Offline. Used by bootstrap-propose.yml before a change set is created and
by bootstrap-execute.yml before it is executed.
"""
import argparse
import json
import re
import sys

ALLOWED_TYPES = frozenset({
    "AWS::KMS::Key",
    "AWS::KMS::Alias",
    "AWS::Lambda::LayerVersion",
    "AWS::SSM::Parameter",
    "AWS::Logs::LogGroup",
})
FORBIDDEN_MARKERS = ("AWS::IAM::", "AWS::CloudFormation::", "AWS::Serverless", "Custom::", "Fn::Transform")
TYPE_LINE = re.compile(r"""(?m)^\s*(?:-\s*)?["']?Type["']?\s*:\s*["']?((?:AWS|Custom)::[^\s"',}]+)""")
JSON_TYPE = re.compile(r"""["']Type["']\s*:\s*["']((?:AWS|Custom)::[^"']+)["']""")
PREFIX = re.compile(r"^[a-z][a-z0-9-]{1,11}$")
SUFFIX = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def check_stack_name(prefix, stack):
    problems = []
    if not PREFIX.fullmatch(prefix):
        problems.append(f"invalid prefix {prefix!r}")
        return problems
    head = f"{prefix}-bootstrap-"
    if not stack.startswith(head) or not SUFFIX.fullmatch(stack[len(head):]):
        problems.append(f"stack name must be {head}<suffix> with lowercase letters, digits and hyphens")
    return problems


def check_template(text):
    problems = []
    for marker in FORBIDDEN_MARKERS:
        if marker in text:
            problems.append(f"forbidden marker {marker}")
    if re.search(r"(?m)^\s*[\"']?Transform[\"']?\s*:", text):
        problems.append("top-level Transform is not allowed")
    types = TYPE_LINE.findall(text) + JSON_TYPE.findall(text)
    if not types:
        problems.append("no resource types found")
    for found in sorted(set(types)):
        if found not in ALLOWED_TYPES:
            problems.append(f"resource type not allowed: {found}")
    return problems


def check_changeset(described, allow_replace=False, allow_remove=False, require_available=False):
    problems = []
    if require_available:
        if described.get("Status") != "CREATE_COMPLETE" or described.get("ExecutionStatus") != "AVAILABLE":
            problems.append(f"change set is not executable: {described.get('Status')}/{described.get('ExecutionStatus')}")
    if described.get("Capabilities"):
        problems.append(f"capabilities are not allowed: {described['Capabilities']}")
    changes = described.get("Changes")
    if not changes:
        problems.append("change set has no changes")
        return problems
    for change in changes:
        item = change.get("ResourceChange", {})
        kind = item.get("ResourceType")
        action = item.get("Action")
        where = item.get("LogicalResourceId", "?")
        if kind not in ALLOWED_TYPES:
            problems.append(f"{where}: type not allowed: {kind}")
        if action not in ("Add", "Modify", "Remove"):
            problems.append(f"{where}: action not allowed: {action}")
        if action == "Remove" and not allow_remove:
            problems.append(f"{where}: removal needs allow-remove")
        if item.get("Replacement") in ("True", "Conditional") and not allow_replace:
            problems.append(f"{where}: replacement needs allow-replace")
    return problems


def change_set_type(status, error):
    """CREATE for a stack that is absent or was only proposed, UPDATE for a real one. Any other error stops."""
    if error:
        if "ValidationError" in error and "does not exist" in error:
            return "CREATE"
        raise ValueError("the stack could not be read: " + " ".join(error.split())[:300])
    if not re.fullmatch(r"[A-Z_]+", status):
        raise ValueError("the stack status is missing")
    return "CREATE" if status == "REVIEW_IN_PROGRESS" else "UPDATE"


def summary(described):
    rows = ["| Resource | Type | Action | Replacement |", "|---|---|---|---|"]
    for change in described.get("Changes", []):
        item = change.get("ResourceChange", {})
        rows.append("| {} | {} | {} | {} |".format(
            item.get("LogicalResourceId", "?"), item.get("ResourceType", "?"),
            item.get("Action", "?"), item.get("Replacement", "-")))
    return "\n".join(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    tpl = sub.add_parser("template")
    tpl.add_argument("--prefix", required=True)
    tpl.add_argument("--stack", required=True)
    tpl.add_argument("--file", required=True)
    chg = sub.add_parser("changeset")
    chg.add_argument("--file", required=True)
    chg.add_argument("--allow-replace", action="store_true")
    chg.add_argument("--allow-remove", action="store_true")
    chg.add_argument("--require-available", action="store_true")
    kind = sub.add_parser("kind", help="change set type from the result of describe-stacks")
    kind.add_argument("--status", required=True)
    kind.add_argument("--error", required=True)
    sub.add_parser("types", help="resource types that a change set may declare")
    args = parser.parse_args(argv)
    if args.mode == "types":
        print("\n".join(sorted(ALLOWED_TYPES)))
        return 0
    if args.mode == "kind":
        try:
            print(change_set_type(args.status.strip(), args.error.strip()))
        except ValueError as error:
            print(f"REFUSED: {error}", file=sys.stderr)
            return 1
        return 0
    if args.mode == "template":
        with open(args.file, encoding="utf-8") as handle:
            problems = check_stack_name(args.prefix, args.stack) + check_template(handle.read())
    else:
        with open(args.file, encoding="utf-8") as handle:
            described = json.load(handle)
        problems = check_changeset(described, args.allow_replace, args.allow_remove, args.require_available)
        print(summary(described))
    for problem in problems:
        print(f"REFUSED: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
