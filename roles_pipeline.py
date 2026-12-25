"""Propose and execute change sets for stacks with IAM roles.

roles-propose.yml creates the change set and prints every role, trust and policy with a review SHA-256.
roles-execute.yml repeats the same review on the change set in AWS and continues only with the same
SHA-256. IAM separates the two roles: the first cannot execute and the second cannot create.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from bootstrap_gate import change_set_type
from roles_gate import ALLOWED_TYPES, Refused, execution_role, report, review, scope_of

SUMMARY_LIMIT = 1000 * 1024  # GitHub drops a step summary over 1 MiB
FINAL = ("CREATE_COMPLETE", "UPDATE_COMPLETE")


def aws(*arguments):
    return subprocess.run(["aws", *arguments, "--output", "json"], capture_output=True, text=True, timeout=3900, stdin=subprocess.DEVNULL)


def error_of(done):
    return " ".join(done.stderr.split())[:400]


class Pipeline:
    def __init__(self, options, call=aws):
        self.options, self.call = options, call
        for name, pattern in (("account", r"[0-9]{12}"), ("region", r"[a-z]{2}(-[a-z]+)+-[0-9]"), ("owner", r"[A-Za-z0-9-]{1,39}"),
                              ("owner_id", r"[1-9][0-9]{0,19}"), ("workflow_repository", r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")):
            if not re.fullmatch(pattern, getattr(options, name)):
                raise Refused(f"invalid {name}")
        self.scope, _ = scope_of(options.prefix, options.stack)

    def cloudformation(self, action, *arguments, stack=None):
        done = self.call("cloudformation", action, "--stack-name", stack or self.options.stack, *arguments)
        if done.returncode:
            raise Refused(f"{action} failed: {error_of(done)}")
        return json.loads(done.stdout) if done.stdout.strip() else {}

    def template_text(self, *arguments):
        body = self.cloudformation("get-template", "--template-stage", "Original", *arguments).get("TemplateBody")
        return body if isinstance(body, str) else json.dumps(body)

    def read(self, change_set):
        return self.cloudformation("describe-change-set", "--change-set-name", change_set, "--include-property-values")

    def running(self):
        """Template and parameters of the running stack, or None for a stack that does not exist yet."""
        done = self.call("cloudformation", "describe-stacks", "--stack-name", self.options.stack)
        stack = json.loads(done.stdout)["Stacks"][0] if done.returncode == 0 else {}
        try:
            kind = change_set_type(stack.get("StackStatus", ""), error_of(done) or "describe-stacks failed" if done.returncode else "")
        except ValueError as error:
            raise Refused(str(error)) from None
        if kind == "CREATE":
            return kind, None
        return kind, (self.template_text(), {p["ParameterKey"]: p.get("ParameterValue", "") for p in stack.get("Parameters") or []})

    def review(self, described, before, expected=None):
        options = self.options
        if described.get("StackName") != options.stack:
            raise Refused("the change set belongs to another stack")
        return review(described, self.template_text("--change-set-name", described["ChangeSetId"]), prefix=options.prefix,
                      account=options.account, region=options.region, owner=options.owner, owner_id=options.owner_id,
                      workflow_owner=options.workflow_repository.split("/")[0], expected=expected, before=before)

    def propose(self, template, parameters, name):
        options = self.options
        data = template.read_bytes()
        text = data.decode("utf-8")
        values = json.loads(parameters)
        if not isinstance(values, list) or not all(
                isinstance(v, dict) and set(v) == {"ParameterKey", "ParameterValue"} and all(isinstance(x, str) for x in v.values()) for v in values):
            raise Refused("parameters must be a JSON list of {ParameterKey, ParameterValue}, all as text")
        if len({v["ParameterKey"] for v in values}) != len(values):
            raise Refused("a parameter is repeated")
        kind, before = self.running()
        bucket = f"{options.prefix}-templates-{options.account}-{options.region}"
        key = f"roles/{hashlib.sha256(data).hexdigest()}/{template.name}"
        done = self.call("s3api", "put-object", "--bucket", bucket, "--key", key, "--body", str(template), "--if-none-match", "*")
        # The same key means the same bytes, and the review compares the template of the change set with the file.
        if done.returncode and "PreconditionFailed" not in done.stderr:
            raise Refused(f"template upload failed: {error_of(done)}")
        suffix = "amazonaws.com.cn" if options.region.startswith("cn-") else "amazonaws.com"
        partition = "aws-cn" if options.region.startswith("cn-") else "aws-us-gov" if options.region.startswith("us-gov-") else "aws"
        created = self.cloudformation(
            "create-change-set", "--change-set-name", name, "--change-set-type", kind,
            "--template-url", f"https://{bucket}.s3.{options.region}.{suffix}/{key}",
            "--parameters", json.dumps(values), "--capabilities", "CAPABILITY_NAMED_IAM", "--resource-types", *ALLOWED_TYPES,
            "--role-arn", f"arn:{partition}:iam::{options.account}:role/{execution_role(options.prefix, options.stack)}",
            "--description", f"run={os.environ.get('GITHUB_RUN_ID', 'local')}",
            *(("--on-stack-failure", "DELETE") if kind == "CREATE" else ()))
        waited = self.call("cloudformation", "wait", "change-set-create-complete", "--stack-name", options.stack, "--change-set-name", created["Id"])
        described = self.read(created["Id"])
        if waited.returncode or described.get("Status") != "CREATE_COMPLETE":
            raise Refused(f"the change set was not created: {described.get('StatusReason') or error_of(waited)}")
        return self.review(described, before, expected=text)

    def execute(self, change_set, approved, allowed):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,127}", change_set):
            raise Refused("invalid change set name")
        if not re.fullmatch(r"[0-9a-f]{64}", approved):
            raise Refused("the review SHA-256 must have 64 lowercase hexadecimal digits")
        described = self.read(change_set)
        kind, before = self.running()
        result = self.review(described, before)
        if result["sha256"] != approved:
            result["problems"].append("this is not the approved change set: the review SHA-256 is different")
        result["problems"] += [f"{need} was not set" for need in result["needs"] if need not in allowed]
        if result["problems"]:
            return result, None
        stack_id = described["StackId"]
        self.cloudformation("execute-change-set", "--change-set-name", described["ChangeSetId"], stack=stack_id)
        self.call("cloudformation", "wait", f"stack-{kind.lower()}-complete", "--stack-name", stack_id)
        status = self.cloudformation("describe-stacks", stack=stack_id)["Stacks"][0]["StackStatus"]
        if status not in FINAL:
            events = self.cloudformation("describe-stack-events", "--max-items", "60", stack=stack_id).get("StackEvents", [])
            for event in events:
                if event.get("ResourceStatus", "").endswith("FAILED"):
                    result["warnings"].append(f"{event.get('LogicalResourceId')}: {event.get('ResourceStatusReason', 'no reason')}")
        return result, status


def publish(text, outputs=()):
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        short = text if len(text.encode()) <= SUMMARY_LIMIT else "The review is too large for the summary. Read it in the log of this step.\n"
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(short)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.writelines(f"{key}={value}\n" for key, value in outputs)


def main(arguments=None, call=aws):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prefix", "stack", "account", "region", "owner", "owner-id", "workflow-repository"):
        parser.add_argument("--" + name, required=True)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("check", help="validate the inputs without AWS and print the scope")
    propose = modes.add_parser("propose")
    propose.add_argument("--template", type=Path, required=True)
    propose.add_argument("--parameters", required=True)
    propose.add_argument("--name", required=True)
    execute = modes.add_parser("execute")
    execute.add_argument("--change-set", required=True)
    execute.add_argument("--sha256", required=True)
    execute.add_argument("--allow-remove", action="store_true")
    execute.add_argument("--allow-replace", action="store_true")
    options = parser.parse_args(arguments)
    try:
        pipeline = Pipeline(options, call)
        if options.mode == "check":
            print(pipeline.scope)
            return 0
        if options.mode == "propose":
            result = pipeline.propose(options.template, options.parameters, options.name)
            outputs = () if result["problems"] else (("change-set", options.name), ("review-sha256", result["sha256"]))
            publish(report(result, options.account), outputs)
            return 1 if result["problems"] else 0
        allowed = {name for name, given in (("allow-remove", options.allow_remove), ("allow-replace", options.allow_replace)) if given}
        result, status = pipeline.execute(options.change_set, options.sha256, allowed)
        publish(report(result, options.account) + (f"\nFinal stack status: {status}\n" if status else ""))
        return 0 if status in FINAL else 1
    except (Refused, json.JSONDecodeError, UnicodeDecodeError) as error:
        print(f"REFUSED: {error}".replace(options.account, "<account>"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
