import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

from bootstrap_gate import ALLOWED_TYPES, change_set_type, check_changeset, check_stack_name, check_template

GOOD = """AWSTemplateFormatVersion: '2010-09-09'
Parameters:
  Prefix:
    Type: String
Resources:
  Parameter:
    Type: AWS::SSM::Parameter
    DeletionPolicy: Retain
    Properties:
      Type: String
"""


def change(kind="AWS::SSM::Parameter", action="Add", replacement="False", name="Parameter"):
    return {"ResourceChange": {"LogicalResourceId": name, "ResourceType": kind, "Action": action, "Replacement": replacement}}


def described(*changes, **extra):
    base = {"Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "Changes": list(changes)}
    base.update(extra)
    return base


class StackNameTests(unittest.TestCase):
    def test_accepts_prefixed_bootstrap_stack(self):
        self.assertEqual(check_stack_name("fx", "fx-bootstrap-keys"), [])

    def test_rejects_access_stack_other_prefix_and_traversal(self):
        for stack in ("fx-access", "other-bootstrap-keys", "fx-bootstrap-", "fx-bootstrap-Keys", "fx-bootstrap-a/b"):
            self.assertTrue(check_stack_name("fx", stack), stack)

    def test_rejects_bad_prefix(self):
        self.assertTrue(check_stack_name("FX", "FX-bootstrap-a"))


class TemplateTests(unittest.TestCase):
    def test_accepts_allowed_type(self):
        self.assertEqual(check_template(GOOD), [])

    def test_rejects_iam_resources(self):
        for kind in ("AWS::IAM::Role", "AWS::IAM::Policy", "AWS::IAM::AccessKey"):
            self.assertTrue(check_template(GOOD + f"  Other:\n    Type: {kind}\n"), kind)

    def test_rejects_other_types_and_custom_resources(self):
        for kind in ("AWS::EC2::Instance", "AWS::KMS::Key", "AWS::KMS::Alias", "Custom::Thing", "AWS::CloudFormation::Stack", "AWS::Serverless::Function"):
            self.assertTrue(check_template(GOOD + f"  Other:\n    Type: {kind}\n"), kind)

    def test_rejects_transform_and_json_form(self):
        self.assertTrue(check_template("Transform: AWS::Serverless-2016-10-31\n" + GOOD))
        self.assertTrue(check_template('{"Resources": {"A": {"Type": "AWS::IAM::Role"}}}'))
        self.assertEqual(check_template('{"Resources": {"A": {"Type": "AWS::SSM::Parameter"}}}'), [])

    def test_rejects_empty_template(self):
        self.assertTrue(check_template("Resources: {}\n"))


class ChangeSetTests(unittest.TestCase):
    def test_accepts_plain_add(self):
        self.assertEqual(check_changeset(described(change()), require_available=True), [])

    def test_rejects_replacement_and_removal_without_flags(self):
        self.assertTrue(check_changeset(described(change(action="Modify", replacement="True"))))
        self.assertTrue(check_changeset(described(change(action="Modify", replacement="Conditional"))))
        self.assertTrue(check_changeset(described(change(action="Remove"))))

    def test_flags_allow_replacement_and_removal(self):
        self.assertEqual(check_changeset(described(change(action="Modify", replacement="True")), allow_replace=True), [])
        self.assertEqual(check_changeset(described(change(action="Remove")), allow_remove=True), [])

    def test_rejects_iam_type_import_and_capabilities(self):
        self.assertTrue(check_changeset(described(change(kind="AWS::IAM::Role"))))
        self.assertTrue(check_changeset(described(change(kind="AWS::KMS::Key"))))
        self.assertTrue(check_changeset(described(change(action="Import"))))
        self.assertTrue(check_changeset(described(change(), Capabilities=["CAPABILITY_IAM"])))

    def test_rejects_unavailable_or_empty(self):
        self.assertTrue(check_changeset(described(change(), ExecutionStatus="UNAVAILABLE"), require_available=True))
        self.assertTrue(check_changeset(described(change(), Status="FAILED"), require_available=True))
        self.assertTrue(check_changeset({"Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE"}, require_available=True))


class ChangeSetTypeTests(unittest.TestCase):
    def test_absent_or_only_proposed_stack_is_created(self):
        missing = ("An error occurred (ValidationError) when calling the DescribeStacks operation: "
                   "Stack with id fx-bootstrap-a does not exist")
        self.assertEqual(change_set_type("", missing), "CREATE")
        self.assertEqual(change_set_type("REVIEW_IN_PROGRESS", ""), "CREATE")

    def test_existing_stack_is_updated(self):
        for status in ("CREATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"):
            self.assertEqual(change_set_type(status, ""), "UPDATE")

    def test_any_other_failure_stops(self):
        for error in ("An error occurred (AccessDenied) when calling the DescribeStacks operation",
                      "Could not connect to the endpoint URL", "describe-stacks failed"):
            with self.subTest(error=error), self.assertRaises(ValueError):
                change_set_type("", error)
        with self.assertRaises(ValueError):
            change_set_type("", "")

    def test_workflow_step_declares_types_and_stops_on_denied_reads(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / ".github/workflows/bootstrap-propose.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(text.split("        id: create\n        run: |\n")[1])
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "library").mkdir()
            (base / "library/bootstrap_gate.py").write_bytes((root / "bootstrap_gate.py").read_bytes())
            (base / "caller").mkdir()
            (base / "caller/key.yaml").write_text(GOOD)
            answer = json.dumps(described(change()))
            fake = base / "aws"
            fake.write_text(f"""#!/bin/sh
echo "$@" >> "$LOG"
case "$2" in
  describe-stacks) [ -n "$DENY" ] && {{ echo "An error occurred ($DENY)" >&2; exit 254; }}; echo "$STATUS" ;;
  describe-change-set) echo '{answer}' ;;
esac
""", encoding="utf-8")
            fake.chmod(0o755)
            for name, deny, status, kind in (("missing", "ValidationError): x does not exist", "", "CREATE"),
                                             ("proposed", "", "REVIEW_IN_PROGRESS", "CREATE"),
                                             ("existing", "", "CREATE_COMPLETE", "UPDATE"),
                                             ("denied", "AccessDenied", "", None)):
                with self.subTest(name=name):
                    log = base / f"{name}.log"
                    env = {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}", "LOG": str(log), "DENY": deny,
                           "STATUS": status, "TEMPLATE": "key.yaml", "BUCKET": "b", "STACK": "fx-bootstrap-a",
                           "PARAMETERS": "[]", "REGION": "us-east-1", "ACCOUNT_ID": "1" * 12, "PREFIX": "fx",
                           "GITHUB_RUN_ID": "1", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": folder,
                           "GITHUB_OUTPUT": str(base / "out"), "GITHUB_STEP_SUMMARY": str(base / "summary")}
                    done = subprocess.run(["bash", "-e", "-c", script], cwd=folder, env=env, capture_output=True, text=True)
                    created = [line for line in log.read_text().splitlines() if "create-change-set" in line]
                    if kind is None:
                        self.assertNotEqual(done.returncode, 0)
                        self.assertEqual(created, [])
                        continue
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn(f"--change-set-type {kind} ", created[0])
                    self.assertIn("--resource-types " + " ".join(sorted(ALLOWED_TYPES)) + " --role-arn", created[0])


if __name__ == "__main__":
    unittest.main()
