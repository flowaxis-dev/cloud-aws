"""Fail-closed gate for CloudFormation stacks with IAM roles.

Offline. It resolves the template of a change set with its parameters and decides from the final
roles, trusts and policies, not from the text. IAM enforces the names, the boundaries and the
execution role again in the account. Anything this module cannot resolve is refused.
"""
import difflib
import hashlib
import json
import re

import yaml

ROLE, POLICY = "AWS::IAM::Role", "AWS::IAM::ManagedPolicy"
ALLOWED_TYPES = (POLICY, ROLE)
PREFIX = re.compile(r"[a-z][a-z0-9-]{1,11}")
NAME = re.compile(r"[a-z][a-z0-9-]{1,39}")
TEMPLATE_KEYS = {"AWSTemplateFormatVersion", "Description", "Metadata", "Parameters", "Rules", "Conditions", "Resources", "Outputs"}
RESOURCE_KEYS = {"Type", "Properties", "Condition", "DependsOn", "DeletionPolicy", "UpdateReplacePolicy", "Metadata"}
PROPERTIES = {
    ROLE: {"RoleName", "PermissionsBoundary", "AssumeRolePolicyDocument", "Policies", "ManagedPolicyArns", "MaxSessionDuration",
           "Description", "Tags"},
    # Users, Groups and Roles would attach the policy outside of the reviewed roles.
    POLICY: {"ManagedPolicyName", "PolicyDocument", "Description", "Tags"},
}
SERVICES = {f"{name}.amazonaws.com" for name in ("lambda", "scheduler", "events", "states")}
IDENTITY_TAGS = {"flowaxis:app", "flowaxis:parameters", "flowaxis:writable"}
CLAIM = "token.actions.githubusercontent.com:"
UNKNOWN = "{{changeSet:KNOWN_AFTER_APPLY}}"
NO_VALUE = object()


class Refused(ValueError):
    pass


# --- YAML -----------------------------------------------------------------------------------------

class Loader(yaml.SafeLoader):
    """YAML without aliases, merges, repeated keys or dates: two readers must not see two templates."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            raise Refused("YAML aliases are not allowed")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise Refused("expected a mapping")
        found = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise Refused("YAML merge keys are not allowed")
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                raise Refused(f"key {key!r} is not text")
            if key in found:
                raise Refused(f"key {key!r} is repeated")
            found[key] = self.construct_object(value_node, deep=True)
        return found


Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in items if tag != "tag:yaml.org,2002:timestamp"]
    for first, items in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def _function(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {suffix if suffix in ("Ref", "Condition") else "Fn::" + suffix: value}


Loader.add_constructor("tag:yaml.org,2002:map", lambda loader, node: loader.construct_mapping(node, deep=True))
Loader.add_multi_constructor("!", _function)


def parse(text):
    if "{{resolve:" in text:
        raise Refused("dynamic references are not allowed, because the review cannot show them")
    try:
        template = yaml.load(text, Loader)
    except yaml.YAMLError as error:
        raise Refused("the template is not valid YAML: " + " ".join(str(error).split())[:200]) from None
    if not isinstance(template, dict) or not isinstance(template.get("Resources"), dict) or not template["Resources"]:
        raise Refused("the template has no resources")
    extra = set(template) - TEMPLATE_KEYS
    if extra:
        raise Refused(f"template section not allowed: {', '.join(sorted(extra))}")
    return template


# --- Resolution -----------------------------------------------------------------------------------

class Resolver:
    def __init__(self, template, parameters, account, region):
        self.template, self.account = template, account
        self.partition = "aws-cn" if region.startswith("cn-") else "aws-us-gov" if region.startswith("us-gov-") else "aws"
        declared = template.get("Parameters") or {}
        for name, body in declared.items():
            if body.get("Type") != "String":
                raise Refused(f"parameter {name}: only the type String is allowed")
            if str(body.get("NoEcho", "false")).lower() != "false":
                raise Refused(f"parameter {name}: NoEcho would hide a value from the review")
        if set(parameters) - set(declared):
            raise Refused(f"parameter not in the template: {', '.join(sorted(set(parameters) - set(declared)))}")
        values = {name: str(body["Default"]) for name, body in declared.items() if "Default" in body}
        values.update(parameters)
        if set(declared) - set(values):
            raise Refused(f"parameter without a value: {', '.join(sorted(set(declared) - set(values)))}")
        self.parameters = values
        self.values = {**values, "AWS::AccountId": account, "AWS::Region": region, "AWS::Partition": self.partition,
                       "AWS::URLSuffix": "amazonaws.com.cn" if self.partition == "aws-cn" else "amazonaws.com"}
        self.depth = 0

    def arn(self, kind, name):
        return f"arn:{self.partition}:iam::{self.account}:{kind}/{name}"

    def active(self, body):
        return "Condition" not in body or self.condition(body["Condition"])

    def condition(self, name):
        conditions = self.template.get("Conditions") or {}
        if not isinstance(name, str) or name not in conditions:
            raise Refused(f"condition {name!r} does not exist")
        result = self.resolve(conditions[name])
        if not isinstance(result, bool):
            raise Refused(f"condition {name} is not true or false")
        return result

    def target(self, name):
        body = self.template["Resources"].get(name)
        if not isinstance(body, dict):
            raise Refused(f"reference to {name!r}, which does not exist")
        if not self.active(body):
            raise Refused(f"reference to {name}, which this stack does not create")
        field = {ROLE: "RoleName", POLICY: "ManagedPolicyName"}.get(body.get("Type"))
        if not field or field not in (body.get("Properties") or {}):
            raise Refused(f"{name} needs an explicit name")
        return body["Type"], self.resolve(body["Properties"][field])

    def reference(self, name):
        if name == "AWS::NoValue":
            return NO_VALUE
        if name in self.values:
            return self.values[name]
        kind, value = self.target(name)
        return value if kind == ROLE else self.arn("policy", value)

    def attribute(self, body):
        if not isinstance(body, list) or len(body) != 2:
            raise Refused("GetAtt needs a resource and an attribute")
        kind, value = self.target(body[0])
        if (kind, body[1]) not in ((ROLE, "Arn"), (POLICY, "PolicyArn")):
            raise Refused(f"attribute {body[1]} is not allowed")
        return self.arn("role" if kind == ROLE else "policy", value)

    def substitute(self, body):
        if not isinstance(body, str):
            raise Refused("Sub accepts only one text")

        def value(match):
            name = match.group(1).strip()
            if name.startswith("!"):
                return "${" + name[1:] + "}"
            found = self.attribute(name.split(".", 1)) if "." in name else self.reference(name)
            if not isinstance(found, str):
                raise Refused(f"{name} is not text")
            return found
        return re.sub(r"\$\{([^}]*)\}", value, body)

    def resolve(self, value):
        self.depth += 1
        if self.depth > 100:
            raise Refused("the template is too deep or refers to itself")
        try:
            return self._resolve(value)
        finally:
            self.depth -= 1

    def _resolve(self, value):
        if isinstance(value, list):
            return [v for v in map(self.resolve, value) if v is not NO_VALUE]
        if not isinstance(value, dict):
            return value
        name = next((k for k in value if k == "Ref" or k.startswith("Fn::")), None)
        if name is None:
            if set(value) == {"Condition"} and isinstance(value["Condition"], str):
                return self.condition(value["Condition"])
            pairs = ((k, self.resolve(v)) for k, v in value.items())
            return {k: v for k, v in pairs if v is not NO_VALUE}
        if len(value) != 1:
            raise Refused(f"{name} mixed with other keys")
        body = value[name]
        if name == "Ref":
            return self.reference(body)
        if name == "Fn::GetAtt":
            return self.attribute(body)
        if name == "Fn::Sub":
            return self.substitute(body)
        if name not in ("Fn::If", "Fn::Equals", "Fn::And", "Fn::Or", "Fn::Not", "Fn::Join"):
            raise Refused(f"function {name} is not allowed here")
        if not isinstance(body, list):
            raise Refused(f"{name} needs a list")
        if name == "Fn::If" and len(body) == 3:
            return self.resolve(body[1] if self.condition(body[0]) else body[2])
        if name == "Fn::Equals" and len(body) == 2:
            first, second = (self.resolve(item) for item in body)
            return first == second
        if name in ("Fn::And", "Fn::Or", "Fn::Not"):
            items = [self.resolve(item) for item in body]
            if not all(isinstance(item, bool) for item in items) or (name == "Fn::Not") != (len(items) == 1):
                raise Refused(f"{name} needs conditions")
            return not items[0] if name == "Fn::Not" else (all if name == "Fn::And" else any)(items)
        if name == "Fn::Join" and len(body) == 2 and isinstance(body[0], str):
            items = self.resolve(body[1])
            if isinstance(items, list) and all(isinstance(item, str) for item in items):
                return body[0].join(items)
        raise Refused(f"{name} has invalid arguments")

    def resources(self):
        found = {}
        for logical, body in self.template["Resources"].items():
            if not re.fullmatch(r"[A-Za-z0-9]{1,255}", logical) or not isinstance(body, dict):
                raise Refused(f"invalid resource {logical!r}")
            if body.get("Type") not in ALLOWED_TYPES:
                raise Refused(f"{logical}: type not allowed: {body.get('Type')}")
            if set(body) - RESOURCE_KEYS:
                raise Refused(f"{logical}: attribute not allowed: {', '.join(sorted(set(body) - RESOURCE_KEYS))}")
            if self.active(body):
                properties = self.resolve(body.get("Properties") or {})
                extra = set(properties) - PROPERTIES[body["Type"]]
                if extra:
                    raise Refused(f"{logical}: property not allowed: {', '.join(sorted(extra))}")
                found[logical] = {"Type": body["Type"], "Properties": properties}
        return found


# --- Rules ----------------------------------------------------------------------------------------

def scope_of(prefix, stack):
    """'app' or 'roles', with the name after it. Any other stack is out of reach."""
    if not PREFIX.fullmatch(prefix):
        raise Refused("invalid prefix")
    for scope in ("app", "roles"):
        head = f"{prefix}-{scope}-"
        if stack.startswith(head) and NAME.fullmatch(stack[len(head):]):
            return scope, stack[len(head):]
    raise Refused(f"stack name must be {prefix}-app-<name> or {prefix}-roles-<name>")


def execution_role(prefix, stack):
    return f"{prefix}-iam-exec-{scope_of(prefix, stack)[0]}"


def boundary_of(prefix, scope):
    return f"{prefix}-{'delivery' if scope == 'app' else 'roles'}-ceiling"


def many(value):
    return value if isinstance(value, list) else [value]


def check_trust(document, resolver, owner, owner_id, workflow_owner):
    problems = []
    if not isinstance(document, dict) or set(document) - {"Version", "Statement"} or document.get("Version") != "2012-10-17":
        return ["the trust must have only Version 2012-10-17 and Statement"]
    statements = many(document.get("Statement"))
    if not statements or not all(isinstance(s, dict) for s in statements):
        return ["the trust has no statement"]
    provider = resolver.arn("oidc-provider", CLAIM[:-1])
    same = re.escape
    patterns = {
        "aud": r"sts\.amazonaws\.com",
        "sub": rf"repo:{same(owner)}@{same(owner_id)}/[A-Za-z0-9._-]+@[1-9][0-9]*:environment:[A-Za-z0-9._-]+",
        "ref": r"refs/heads/[A-Za-z0-9._/-]+",
        "job_workflow_ref": rf"({same(owner)}|{same(workflow_owner)})/[A-Za-z0-9._-]+/\.github/workflows/[A-Za-z0-9._-]+\.ya?ml"
                            r"@refs/tags/v[1-9][0-9]*(\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*))?",
    }
    for statement in statements:
        principal, action = statement.get("Principal"), statement.get("Action")
        if set(statement) - {"Sid", "Effect", "Principal", "Action", "Condition"} or statement.get("Effect") != "Allow":
            problems.append("a trust statement may only allow, with Principal, Action and Condition")
        elif isinstance(principal, dict) and set(principal) == {"Service"}:
            services = many(principal["Service"])
            if not services or not all(isinstance(s, str) and s in SERVICES for s in services) or action != "sts:AssumeRole":
                problems.append(f"the trust accepts only sts:AssumeRole from {', '.join(sorted(SERVICES))}")
        elif principal == {"Federated": provider} and action == "sts:AssumeRoleWithWebIdentity":
            condition = statement.get("Condition")
            claims = condition.get("StringEquals") if isinstance(condition, dict) and set(condition) == {"StringEquals"} else None
            if not isinstance(claims, dict) or set(claims) != {CLAIM + key for key in patterns}:
                problems.append("the GitHub trust needs StringEquals with exactly aud, sub, ref and job_workflow_ref")
                continue
            for key, pattern in patterns.items():
                if not isinstance(claims[CLAIM + key], str) or not re.fullmatch(pattern, claims[CLAIM + key]):
                    problems.append(f"the GitHub trust has an invalid {key}")
        else:
            problems.append("the trust accepts only the GitHub provider of this account or an allowed service")
    return problems


def check_resources(resources, resolver, prefix, stack, owner, owner_id, workflow_owner):
    scope, name = scope_of(prefix, stack)
    problems = []
    if scope == "app":
        for key, expected in (("Prefix", prefix), ("App", name), ("WorkflowOrg", workflow_owner)):
            if resolver.parameters.get(key) != expected:
                problems.append(f"parameter {key} must be {expected}")
        base = f"{prefix}-{name}"
        role_name = re.compile(rf"{re.escape(base)}-(publish|plan|apply)")
        policy_name = re.compile(rf"{re.escape(base)}-([a-z-]+-)?(read|write|guard)|{re.escape(base)}-(delivery-)?boundary")
    else:
        base = f"{prefix}-roles-{name}"
        role_name = policy_name = re.compile(rf"{re.escape(base)}(-[A-Za-z0-9_-]+)?")
    boundary = resolver.arn("policy", boundary_of(prefix, scope))
    own = {resolver.arn("policy", r["Properties"].get("ManagedPolicyName")) for r in resources.values() if r["Type"] == POLICY}
    for logical, resource in resources.items():
        properties = resource["Properties"]
        found = []
        tags = properties.get("Tags", [])
        if not isinstance(tags, list) or not all(isinstance(t, dict) and set(t) == {"Key", "Value"} for t in tags):
            found.append("tags must be a list of Key and Value")
            tags = []
        claimed = {str(t["Key"]).lower(): t["Value"] for t in tags if str(t["Key"]).lower() in IDENTITY_TAGS}
        if resource["Type"] == POLICY:
            title = properties.get("ManagedPolicyName")
            if not isinstance(title, str) or not policy_name.fullmatch(title) or title.endswith("-ceiling"):
                found.append(f"policy name out of scope: {title}")
            if not isinstance(properties.get("PolicyDocument"), dict):
                found.append("PolicyDocument is missing")
        else:
            title = properties.get("RoleName")
            if not isinstance(title, str) or not role_name.fullmatch(title):
                found.append(f"role name out of scope: {title}")
            if properties.get("PermissionsBoundary") != boundary:
                found.append(f"PermissionsBoundary must be {boundary}")
            if str(properties.get("MaxSessionDuration")) != "3600":
                found.append("MaxSessionDuration must be 3600")
            attached = properties.get("ManagedPolicyArns", [])
            if not isinstance(attached, list) or not all(isinstance(a, str) and a in own for a in attached):
                found.append("ManagedPolicyArns may contain only policies of this template")
            inline = properties.get("Policies", [])
            if not isinstance(inline, list) or not all(
                    isinstance(p, dict) and set(p) == {"PolicyName", "PolicyDocument"} and isinstance(p["PolicyDocument"], dict) for p in inline):
                found.append("each inline policy needs PolicyName and PolicyDocument")
            found += check_trust(properties.get("AssumeRolePolicyDocument"), resolver, owner, owner_id, workflow_owner)
            if scope == "app" and claimed.get("flowaxis:app") != name:
                found.append(f"the tag flowaxis:app must be {name}")
        if scope == "roles" and claimed:
            found.append(f"tag not allowed here: {', '.join(sorted(claimed))}")
        problems += [f"{logical}: {problem}" for problem in found]
    return problems


# --- Change set -----------------------------------------------------------------------------------

def is_boundary(name):
    return str(name).endswith(("-boundary", "-ceiling"))


def check_changes(described, resources):
    """Problems that always refuse, and the options that the execution needs."""
    problems, needs = [], set()
    if described.get("Status") != "CREATE_COMPLETE" or described.get("ExecutionStatus") != "AVAILABLE":
        problems.append(f"change set is not executable: {described.get('Status')}/{described.get('ExecutionStatus')}")
    if described.get("Capabilities") != ["CAPABILITY_NAMED_IAM"]:
        problems.append("the only capability must be CAPABILITY_NAMED_IAM")
    if described.get("IncludeNestedStacks") or described.get("ImportExistingResources"):
        problems.append("nested stacks and imports are not allowed")
    if described.get("NextToken"):
        problems.append("the list of changes is incomplete")
    if not described.get("Changes"):
        problems.append("change set has no changes")
    for change in described.get("Changes") or []:
        item = change.get("ResourceChange") or {}
        where, action = item.get("LogicalResourceId", "?"), item.get("Action")
        if item.get("ResourceType") not in ALLOWED_TYPES:
            problems.append(f"{where}: type not allowed: {item.get('ResourceType')}")
        if action not in ("Add", "Modify", "Remove"):
            problems.append(f"{where}: action not allowed: {action}")
        elif action == "Remove":
            needs.add("allow-remove")
        elif where not in resources:
            problems.append(f"{where}: the change is not in the template")
        elif is_boundary(resources[where]["Properties"].get("ManagedPolicyName", "")):
            problems.append(f"{where}: the pipeline cannot write a boundary. Update the application stack to v6 by hand first, "
                            "then use KeepOldBoundaries=true. A new stack uses false")
        if item.get("Replacement") in ("True", "Conditional"):
            needs.add("allow-replace")
    return problems, sorted(needs)


def normal(value):
    """The same value written as CloudFormation prints it: scalars as text, tags in order."""
    if isinstance(value, dict):
        return {k: normal(sorted(v, key=lambda t: str(t.get("Key"))) if k == "Tags" and isinstance(v, list) else v) for k, v in value.items()}
    if isinstance(value, list):
        return [normal(v) for v in value]
    return str(value).lower() if isinstance(value, bool) else str(value)


def difference(expected, reported, path=""):
    """First path where the report of CloudFormation contradicts the resolved template."""
    if isinstance(reported, str) and UNKNOWN in reported:
        pattern = ".*".join(re.escape(part) for part in reported.split(UNKNOWN))
        return None if not isinstance(expected, str) or re.fullmatch(pattern, expected, re.S) else path
    if isinstance(expected, dict) and isinstance(reported, dict):
        for key in sorted(set(expected) | set(reported)):
            if key not in expected or key not in reported:
                return f"{path}/{key}"
            found = difference(expected[key], reported[key], f"{path}/{key}")
            if found:
                return found
        return None
    if isinstance(expected, list) and isinstance(reported, list) and len(expected) == len(reported):
        return next((d for i, pair in enumerate(zip(expected, reported)) if (d := difference(*pair, f"{path}/{i}"))), None)
    return None if expected == reported else path or "/"


def cross_check(described, resources):
    problems, warnings = [], []
    for change in described.get("Changes") or []:
        item = change.get("ResourceChange") or {}
        where = item.get("LogicalResourceId", "?")
        if item.get("Action") == "Remove" or where not in resources:
            continue
        try:
            reported = json.loads(item["AfterContext"])["Properties"]
        except (KeyError, TypeError, ValueError):
            warnings.append(f"{where}: CloudFormation gave no complete result to compare with. The content below comes from the template")
            continue
        found = difference(normal(resources[where]["Properties"]), normal(reported))
        if found:
            problems.append(f"{where}: CloudFormation reports another value at {found}")
    return problems, warnings


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def review(described, text, *, prefix, account, region, owner, owner_id, workflow_owner, expected=None, before=None):
    """Decide one change set. described comes from describe-change-set, text from get-template of the change set.

    expected is the reviewed source file. before is (template text, parameters) of the running stack.
    """
    stack = described.get("StackName", "")
    scope, _ = scope_of(prefix, stack)
    template = parse(text)
    if expected is not None and parse(expected) != template:
        raise Refused("the template of the change set is not the reviewed file")
    parameters = {p["ParameterKey"]: p.get("ParameterValue", "") for p in described.get("Parameters") or []}
    resolver = Resolver(template, parameters, account, region)
    resources = resolver.resources()
    problems = check_resources(resources, resolver, prefix, stack, owner, owner_id, workflow_owner)
    found, needs = check_changes(described, resources)
    problems += found
    found, warnings = cross_check(described, resources)
    problems += found
    old = {}
    if before:
        try:
            old = Resolver(parse(before[0]), before[1], account, region).resources()
        except Refused as error:
            warnings.append(f"the running template could not be read, so there is no comparison: {error}")
    changes = [{k: (c.get("ResourceChange") or {}).get(k) for k in ("Action", "LogicalResourceId", "PhysicalResourceId", "ResourceType", "Replacement")}
               for c in described.get("Changes") or []]
    changes.sort(key=lambda c: str(c["LogicalResourceId"]))
    subject = {"stack": described.get("StackId"), "change_set": described.get("ChangeSetId"), "scope": scope, "template": template,
               "parameters": resolver.parameters, "changes": changes, "resources": resources}
    return {"stack": stack, "changes": changes, "resources": resources, "before": old, "problems": problems, "needs": needs,
            "warnings": warnings, "parameters": resolver.parameters, "sha256": hashlib.sha256(canonical(subject).encode()).hexdigest()}


# --- Report ---------------------------------------------------------------------------------------

def pretty(value):
    return json.dumps(value, indent=2, sort_keys=True)  # ASCII only, so no invisible character reaches the reviewer


def block(kind, text):
    return f"~~~~~~{kind}\n{text}\n~~~~~~"


def report(result, account):
    """Every role, trust and policy in full, with the change against the running stack."""
    lines = [f"## {result['stack']}", ""]
    lines += [f"- **Refused:** {p}" for p in result["problems"]] + [f"- **Warning:** {w}" for w in result["warnings"]]
    lines += [f"- **Needs `{need}` to execute**" for need in result["needs"]]
    lines += ["", "| Resource | Type | Action | Replacement |", "|---|---|---|---|"]
    lines += ["| {LogicalResourceId} | {ResourceType} | {Action} | {Replacement} |".format(**c) for c in result["changes"]]
    lines += ["", "### Parameters", block("json", pretty(result["parameters"]))]
    changed = {c["LogicalResourceId"]: c["Action"] for c in result["changes"]}
    for logical, action in changed.items():
        lines += ["", f"### {action} {logical}"]
        old, new = (result[side].get(logical, {}).get("Properties") for side in ("before", "resources"))
        if old is not None and new is not None:
            diff = difflib.unified_diff(pretty(old).splitlines(), pretty(new).splitlines(), "running", "proposed", n=2, lineterm="")
            lines.append(block("diff", "\n".join(diff) or "no difference in the template"))
        shown = old if action == "Remove" else new
        if shown is not None:
            lines += ["<details><summary>Full content</summary>", "", block("json", pretty(shown)), "", "</details>"]
    for logical, resource in result["resources"].items():
        if logical not in changed:
            lines += ["", f"<details><summary>Unchanged {logical}</summary>", "", block("json", pretty(resource["Properties"])), "", "</details>"]
    lines += ["", f"Review SHA-256: `{result['sha256']}`", ""]
    return "\n".join(lines).replace(account, "<account>")
