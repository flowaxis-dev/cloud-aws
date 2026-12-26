import contextlib
import copy
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import roles_gate
from roles_gate import Refused, Resolver, parse, report, review, scope_of
from roles_pipeline import main

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT, REGION = "111122223333", "us-east-1"
IAM = f"arn:aws:iam::{ACCOUNT}:"
CONTEXT = dict(prefix="fx", account=ACCOUNT, region=REGION, owner="acme", owner_id="10", workflow_owner="flowaxis-dev")
TEMPLATE = """
AWSTemplateFormatVersion: 2010-09-09
Parameters:
  Prefix: {Type: String}
  Extra: {Type: String, Default: ''}
Conditions:
  HasExtra: !Not [!Equals [!Ref Extra, '']]
Resources:
  Read:
    Type: AWS::IAM::ManagedPolicy
    Properties:
      ManagedPolicyName: !Sub '${Prefix}-roles-reports-read'
      PolicyDocument:
        Version: 2012-10-17
        Statement:
          - Effect: Allow
            Action: ssm:GetParameter
            Resource: !Sub 'arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/${Prefix}/reports'
          - !If
            - HasExtra
            - {Effect: Allow, Action: !Ref Extra, Resource: '*'}
            - !Ref AWS::NoValue
  Reports:
    Type: AWS::IAM::Role
    Properties:
      RoleName: !Sub '${Prefix}-roles-reports'
      PermissionsBoundary: !Sub 'arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/${Prefix}-roles-ceiling'
      MaxSessionDuration: 3600
      ManagedPolicyArns: [!Ref Read]
      Tags: [{Key: team, Value: data}]
      AssumeRolePolicyDocument:
        Version: 2012-10-17
        Statement:
          - Effect: Allow
            Principal: {Service: lambda.amazonaws.com}
            Action: sts:AssumeRole
"""
GITHUB = """          - Effect: Allow
            Principal:
              Federated: !Sub 'arn:${AWS::Partition}:iam::${AWS::AccountId}:oidc-provider/token.actions.githubusercontent.com'
            Action: sts:AssumeRoleWithWebIdentity
            Condition:
              StringEquals:
                token.actions.githubusercontent.com:aud: sts.amazonaws.com
                token.actions.githubusercontent.com:sub: repo:acme@10/site@20:environment:prod
                token.actions.githubusercontent.com:ref: refs/heads/main
                token.actions.githubusercontent.com:job_workflow_ref: acme/site/.github/workflows/run.yml@refs/tags/v1
"""


def change(logical="Reports", kind="AWS::IAM::Role", action="Add", replacement=None, **extra):
    return {"Type": "Resource", "ResourceChange": {"LogicalResourceId": logical, "ResourceType": kind, "Action": action, "Scope": [],
                                                   **({"Replacement": replacement} if replacement else {}), **extra}}


def describe(stack="fx-roles-reports", parameters=(("Prefix", "fx"),), changes=None, **extra):
    return {"StackName": stack, "StackId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{stack}/1",
            "ChangeSetId": f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:changeSet/gh-1-1/2", "ChangeSetName": "gh-1-1",
            "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "Capabilities": ["CAPABILITY_NAMED_IAM"],
            "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in parameters],
            "Changes": [change("Read", "AWS::IAM::ManagedPolicy"), change()] if changes is None else changes, **extra}


def with_context(described, template, change_value=lambda properties: properties):
    """Add the result that CloudFormation reports for each resource."""
    values = {p["ParameterKey"]: p["ParameterValue"] for p in described["Parameters"]}
    resources = Resolver(parse(template), values, ACCOUNT, REGION).resources()
    for item in described["Changes"]:
        found = item["ResourceChange"]
        if found["Action"] != "Remove":
            properties = roles_gate.normal(copy.deepcopy(resources[found["LogicalResourceId"]]["Properties"]))
            found["AfterContext"] = json.dumps({"Properties": change_value(properties)})
    return described


class GateTests(unittest.TestCase):
    def review(self, template=TEMPLATE, described=None, **changes):
        return review(described or describe(), template, **{**CONTEXT, **changes})

    def refused(self, text, template=TEMPLATE, described=None, **changes):
        with self.subTest(text=text):
            try:
                problems = self.review(template, described, **changes)["problems"]
            except Refused as error:
                problems = [str(error)]
            self.assertTrue(any(text in p for p in problems), problems)

    def edit(self, old, new):
        self.assertIn(old, TEMPLATE)
        return TEMPLATE.replace(old, new)

    def test_a_complete_stack_is_accepted(self):
        result = self.review(described=with_context(describe(), TEMPLATE))
        self.assertEqual((result["problems"], result["needs"], result["warnings"]), ([], [], []))
        self.assertEqual(self.review(TEMPLATE + GITHUB)["problems"], [])

    def test_stacks_out_of_scope(self):
        self.assertEqual(scope_of("fx", "fx-app-api"), ("app", "api"))
        self.assertEqual(scope_of("fx", "fx-roles-reports"), ("roles", "reports"))
        for stack in ("fx-access", "fx-bootstrap-keys", "fx-app-", "fx-application", "other-app-api", "fx-roles-", "fx-app-API", "fx-app-a;b"):
            with self.subTest(stack=stack), self.assertRaises(Refused):
                scope_of("fx", stack)

    def test_a_role_needs_the_exact_boundary(self):
        line = "      PermissionsBoundary: !Sub 'arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/${Prefix}-roles-ceiling'\n"
        self.refused("PermissionsBoundary must be", self.edit(line, ""))
        for other in ("!Ref Read", "arn:aws:iam::aws:policy/AdministratorAccess", "!Sub 'arn:aws:iam::${AWS::AccountId}:policy/fx-delivery-ceiling'"):
            self.refused("PermissionsBoundary must be", self.edit(line, f"      PermissionsBoundary: {other}\n"))

    def test_the_pipeline_does_not_change_itself(self):
        for name in ("fx-iam-proposer", "fx-iam-exec-roles", "fx-workflow-executor", "fx-api-apply", "admin", "fx-roles-other", "fx-roles-reportsx"):
            self.refused("role name out of scope", self.edit("RoleName: !Sub '${Prefix}-roles-reports'", f"RoleName: {name}"))
        for name in ("fx-roles-ceiling", "fx-runtime-ceiling", "fx-delivery-ceiling", "fx-roles-reports-ceiling", "fx-propose-changesets"):
            self.refused("policy name out of scope", self.edit("ManagedPolicyName: !Sub '${Prefix}-roles-reports-read'", f"ManagedPolicyName: {name}"))
        for tag in ("flowaxis:app", "FlowAxis:App", "flowaxis:parameters", "flowaxis:writable"):
            self.refused("tag not allowed here", self.edit("Key: team", f"Key: '{tag}'"))

    def test_only_roles_and_policies(self):
        for kind in ("User", "OIDCProvider", "Group", "InstanceProfile", "Policy"):
            self.refused("type not allowed", self.edit("Type: AWS::IAM::Role", f"Type: AWS::IAM::{kind}"))
            self.refused("type not allowed", described=describe(changes=[change(kind=f"AWS::IAM::{kind}")]))
        self.refused("property not allowed: Users", self.edit("ManagedPolicyName:", "Users: [someone]\n      ManagedPolicyName:"))
        self.refused("property not allowed: Path", self.edit("RoleName:", "Path: /x/\n      RoleName:"))

    def test_attached_policies_are_in_the_review(self):
        self.refused("only policies of this template", self.edit("[!Ref Read]", "['arn:aws:iam::aws:policy/AdministratorAccess']"))

    def test_trusts(self):
        full = TEMPLATE + GITHUB
        for old, new in (("acme@10/site", "other@11/site"), ("acme@10/site@20", "acme/site"), ("site@20:environment:prod", "*"), ("refs/heads/main", "refs/heads/*"),
                         ("refs/tags/v1", "refs/heads/main"), ("acme/site/.github", "stranger/site/.github"), ("aud: sts", "aud: other")):
            self.assertIn(old, full)
            self.refused("GitHub trust has an invalid", full.replace(old, new))
        self.refused("needs StringEquals", full.replace("StringEquals:", "StringLike:"))
        self.refused("needs StringEquals", full.replace("                token.actions.githubusercontent.com:ref: refs/heads/main\n", ""))
        for principal in ("'*'", "{AWS: '*'}", "{AWS: '444455556666'}", "{Service: [lambda.amazonaws.com], AWS: '*'}"):
            self.refused("trust accepts only", self.edit("{Service: lambda.amazonaws.com}", principal))
        self.refused("trust accepts only", self.edit("lambda.amazonaws.com", "ec2.amazonaws.com"))
        self.refused("may only allow", self.edit("Principal: {Service", "NotPrincipal: {Service"))

    def test_nothing_hides_from_the_review(self):
        self.refused("aliases", "Resources:\n  A: &x {Type: 'AWS::IAM::Role'}\n  B: *x\n")
        self.refused("is repeated", self.edit("      MaxSessionDuration: 3600\n", "      MaxSessionDuration: 3600\n      MaxSessionDuration: 3600\n"))
        self.refused("dynamic references", self.edit("Value: data", "Value: '{{resolve:ssm:x}}'"))
        self.refused("section not allowed: Transform", "Transform: AWS::Serverless-2016-10-31\n" + TEMPLATE)
        self.refused("only the type String", self.edit("Prefix: {Type: String}", "Prefix: {Type: 'AWS::SSM::Parameter::Value<String>'}"))
        self.refused("NoEcho", self.edit("Prefix: {Type: String}", "Prefix: {Type: String, NoEcho: true}"))
        self.refused("is not allowed here", self.edit("!Ref Extra, Resource", "!ImportValue x, Resource").replace("Default: ''", "Default: x"))
        self.refused("is not the reviewed file", expected=TEMPLATE + GITHUB)
        shown = report(self.review(described=describe(parameters=(("Prefix", "fx"), ("Extra", "s3:GetObject")))), ACCOUNT)
        self.assertIn("s3:GetObject", shown)
        self.assertIn("lambda.amazonaws.com", shown)
        self.assertNotIn(ACCOUNT, shown)

    def test_a_different_result_in_cloudformation_is_refused(self):
        def widen(properties):
            if "PolicyDocument" in properties:
                properties["PolicyDocument"]["Statement"][0]["Action"] = "*"
            return properties
        self.refused("CloudFormation reports another value at /PolicyDocument/Statement/0/Action", described=with_context(describe(), TEMPLATE, widen))

        def unknown(properties):
            if "ManagedPolicyArns" in properties:
                properties["ManagedPolicyArns"] = [roles_gate.UNKNOWN]
                properties["PermissionsBoundary"] = IAM + "policy/" + roles_gate.UNKNOWN
            return properties
        self.assertEqual(self.review(described=with_context(describe(), TEMPLATE, unknown))["problems"], [])
        cut = describe(changes=[change(AfterContext='{"Properties": {"Role')])
        self.assertEqual(len(self.review(described=cut)["warnings"]), 1)

    def test_change_set_state(self):
        self.refused("not executable", described=describe(ExecutionStatus="OBSOLETE"))
        self.refused("only capability", described=describe(Capabilities=["CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"]))
        self.refused("imports are not allowed", described=describe(ImportExistingResources=True))
        self.refused("action not allowed: Import", described=describe(changes=[change(action="Import")]))
        self.refused("incomplete", described=describe(NextToken="x"))
        self.refused("no changes", described=describe(changes=[]))
        for replacement in ("True", "Conditional"):
            self.assertEqual(self.review(described=describe(changes=[change(action="Modify", replacement=replacement)]))["needs"], ["allow-replace"])
        self.assertEqual(self.review(described=describe(changes=[change("Gone", action="Remove")]))["needs"], ["allow-remove"])

    def test_the_digest_covers_content_parameters_and_change_set(self):
        first = self.review()["sha256"]
        self.assertEqual(first, self.review()["sha256"])
        for described in (describe(parameters=(("Prefix", "fx"), ("Extra", "s3:*"))), {**describe(), "ChangeSetId": "other"},
                          describe(changes=[change()])):
            self.assertNotEqual(first, self.review(described=described)["sha256"])
        self.assertNotEqual(first, self.review(self.edit("Value: data", "Value: web"))["sha256"])


class FakeAws:
    """CloudFormation and S3 with one stack. The change set takes the uploaded template and the given parameters."""

    def __init__(self, status=None, template=None, parameters=(), changes=None, final=None, upload=""):
        self.status, self.template, self.parameters, self.changes = status, template, parameters, changes
        self.final, self.upload, self.calls, self.proposed, self.body = final, upload, [], None, None

    def __call__(self, *arguments):
        self.calls.append(arguments)
        option = lambda name: arguments[arguments.index(name) + 1]
        result, error = {}, ""
        action = arguments[1]
        if action == "put-object":
            self.body, error = Path(option("--body")).read_text(), self.upload
        elif action == "describe-stacks":
            if self.status:
                result = {"Stacks": [{"StackStatus": self.status, "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in self.parameters]}]}
            else:
                error = "An error occurred (ValidationError): Stack with id x does not exist"
        elif action == "create-change-set":
            given = [(p["ParameterKey"], p["ParameterValue"]) for p in json.loads(option("--parameters"))]
            self.proposed = with_context(describe(option("--stack-name"), given, self.changes), self.body)
            self.status = self.status or "REVIEW_IN_PROGRESS"
            result = {"Id": self.proposed["ChangeSetId"]}
        elif action == "describe-change-set":
            result = self.proposed
        elif action == "get-template":
            result = {"TemplateBody": self.body if "--change-set-name" in arguments else self.template}
        elif action == "execute-change-set":
            self.status = self.final or ("CREATE_COMPLETE" if self.status == "REVIEW_IN_PROGRESS" else "UPDATE_COMPLETE")
        elif action == "describe-stack-events":
            result = {"StackEvents": [{"LogicalResourceId": "Reports", "ResourceStatus": "CREATE_FAILED", "ResourceStatusReason": f"denied for {IAM}role/x"}]}
        return subprocess.CompletedProcess(arguments, 1 if error else 0, json.dumps(result), error)

    def named(self, action):
        return [c for c in self.calls if c[1] == action]


class PipelineCase(unittest.TestCase):
    def run_main(self, fake, *arguments, stack="fx-roles-reports"):
        self.output = Path(self.directory.name, "output")
        self.output.write_text("")
        out, err = io.StringIO(), io.StringIO()
        os.environ["GITHUB_OUTPUT"] = str(self.output)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        self.addCleanup(os.environ.pop, "GITHUB_OUTPUT", None)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--prefix", "fx", "--stack", stack, "--account", ACCOUNT, "--region", REGION, "--owner", "acme", "--owner-id", "10",
                         "--workflow-repository", "flowaxis-dev/cloud-aws", *arguments], fake)
        self.text = out.getvalue() + err.getvalue()
        self.assertNotIn(ACCOUNT, self.text)
        return code

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.file = Path(self.directory.name, "reports.yaml")
        self.file.write_text(TEMPLATE)

    def propose(self, fake, parameters=(("Prefix", "fx"),), **options):
        values = json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, v in parameters])
        code = self.run_main(fake, "propose", "--template", str(self.file), "--parameters", values, "--name", "gh-1-1", **options)
        found = re.search(r"review-sha256=(\w{64})", self.output.read_text())
        return code, found and found.group(1)


class PipelineTests(PipelineCase):
    def test_propose_then_execute(self):
        fake = FakeAws()
        code, digest = self.propose(fake)
        self.assertEqual(code, 0, self.text)
        created, = fake.named("create-change-set")
        for name, value in (("--role-arn", IAM + "role/fx-iam-exec-roles"), ("--change-set-type", "CREATE"), ("--on-stack-failure", "DELETE")):
            self.assertEqual(created[created.index(name) + 1], value)
        self.assertIn(f"https://fx-templates-{ACCOUNT}-{REGION}.s3.{REGION}.amazonaws.com/roles/", " ".join(created))
        self.assertFalse(fake.named("execute-change-set"))
        self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", digest), 0, self.text)
        self.assertEqual(len(fake.named("execute-change-set")), 1)
        self.assertIn("Final stack status: CREATE_COMPLETE", self.text)

    def test_another_digest_never_executes(self):
        fake = FakeAws()
        _, digest = self.propose(fake)
        for wrong in ("0" * 64, digest.upper(), "", digest[:-1]):
            self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", wrong), 1)
        fake.body = fake.body.replace("Value: data", "Value: web")
        self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", digest), 1)
        self.assertFalse(fake.named("execute-change-set"))

    def test_remove_and_replacement_need_a_choice(self):
        for item, flag in ((change("Gone", action="Remove"), "--allow-remove"), (change(action="Modify", replacement="True"), "--allow-replace")):
            fake = FakeAws("UPDATE_COMPLETE", TEMPLATE, (("Prefix", "fx"),), [item])
            code, digest = self.propose(fake)
            self.assertEqual(code, 0, self.text)
            self.assertIn("to execute", self.text)
            command = ("execute", "--change-set", "gh-1-1", "--sha256", digest)
            other = "--allow-replace" if flag == "--allow-remove" else "--allow-remove"
            self.assertEqual(self.run_main(fake, *command), 1)
            self.assertEqual(self.run_main(fake, *command, other), 1)
            self.assertFalse(fake.named("execute-change-set"))
            self.assertEqual(self.run_main(fake, *command, flag), 0, self.text)

    def test_a_refused_proposal_gives_no_digest(self):
        self.file.write_text(TEMPLATE.replace("roles-ceiling", "roles-reports-read"))
        code, digest = self.propose(FakeAws())
        self.assertEqual((code, digest), (1, None))
        self.assertIn("PermissionsBoundary must be", self.text)

    def test_out_of_scope_stops_before_aws(self):
        for stack in ("fx-access", "fx-bootstrap-keys", "other-roles-x"):
            fake = FakeAws()
            self.assertEqual(self.propose(fake, stack=stack), (1, None))
            self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", "0" * 64, stack=stack), 1)
            self.assertFalse(fake.calls)

    def test_the_same_template_again_and_a_denied_upload(self):
        self.assertEqual(self.propose(FakeAws(upload="(PreconditionFailed) exists"))[0], 0)
        fake = FakeAws(upload="(AccessDenied) no")
        self.assertEqual(self.propose(fake)[0], 1)
        self.assertFalse(fake.named("create-change-set"))

    def test_a_failed_stack_shows_the_reason_without_the_account(self):
        fake = FakeAws(final="ROLLBACK_COMPLETE")
        _, digest = self.propose(fake)
        self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", digest), 1)

    def test_an_update_shows_the_difference(self):
        fake = FakeAws("UPDATE_COMPLETE", TEMPLATE.replace("Value: data", "Value: web"), (("Prefix", "fx"),), [change(action="Modify", replacement="False")])
        self.assertEqual(self.propose(fake)[0], 0, self.text)
        self.assertIn('-      "Value": "web"', self.text)
        self.assertIn('+      "Value": "data"', self.text)
        self.assertNotIn("--on-stack-failure", fake.named("create-change-set")[0])


BOOTSTRAP = os.environ.get("BOOTSTRAP")


@unittest.skipUnless(BOOTSTRAP, "set BOOTSTRAP to a checkout of flowaxis-dev/bootstrap")
class ApplicationTests(PipelineCase):
    """The real lambda-app.yaml of the pinned bootstrap commit."""
    VALUES = dict(Prefix="fx", App="api", GitHubOrg="acme", GitHubOrgId="10", AppRepo="api", AppRepoId="20", Environment="prod",
                  WorkflowOrg="flowaxis-dev", PublishTag="v6", DeployTag="v2")

    def setUp(self):
        super().setUp()
        self.file = Path(BOOTSTRAP, "cfn/access/lambda-app.yaml")

    def changes(self, action, **values):
        resources = Resolver(parse(self.file.read_text()), {**self.VALUES, **values}, ACCOUNT, REGION).resources()
        return [change(k, v["Type"], action, "False" if action == "Modify" else None) for k, v in resources.items()]

    def test_a_new_application(self):
        fake = FakeAws(changes=self.changes("Add"))
        code, digest = self.propose(fake, self.VALUES.items(), stack="fx-app-api")
        self.assertEqual(code, 0, self.text)
        self.assertEqual(self.run_main(fake, "execute", "--change-set", "gh-1-1", "--sha256", digest, stack="fx-app-api"), 0, self.text)

    def test_adoption_keeps_the_boundaries_and_refuses_to_write_them(self):
        values = {**self.VALUES, "KeepOldBoundaries": "true"}
        everything = self.changes("Modify", KeepOldBoundaries="true")
        without = [c for c in everything if not c["ResourceChange"]["LogicalResourceId"].endswith("Boundary")]
        self.assertEqual(len(everything) - len(without), 2)
        running = ("UPDATE_COMPLETE", self.file.read_text(), tuple(values.items()))
        self.assertEqual(self.propose(FakeAws(*running, without), values.items(), stack="fx-app-api")[0], 0, self.text)
        self.assertEqual(self.propose(FakeAws(*running, everything), values.items(), stack="fx-app-api")[0], 1)
        self.assertIn("cannot write a boundary", self.text)

    def test_parameters_belong_to_the_stack(self):
        for name, value in (("App", "other"), ("Prefix", "zz"), ("WorkflowOrg", "stranger"), ("GitHubOrg", "stranger"), ("GitHubOrgId", "11")):
            values = {**self.VALUES, name: value}
            fake = FakeAws(changes=self.changes("Add", **{name: value}))
            self.assertEqual(self.propose(fake, values.items(), stack="fx-app-api")[0], 1, name)

    def test_workflow_and_checks_use_the_same_commit(self):
        pins = [re.findall(r"repository: flowaxis-dev/bootstrap\n\s+ref: ([0-9a-f]{40}) ", (ROOT / ".github/workflows" / name).read_text())
                for name in ("roles-propose.yml", "check.yml")]
        self.assertEqual(len(pins[0]), 1)
        self.assertEqual(pins[0], pins[1])


if __name__ == "__main__":
    unittest.main()
