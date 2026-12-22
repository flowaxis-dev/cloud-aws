import unittest

from bootstrap_gate import check_changeset, check_stack_name, check_template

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
        for kind in ("AWS::EC2::Instance", "Custom::Thing", "AWS::CloudFormation::Stack", "AWS::Serverless::Function"):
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
        self.assertTrue(check_changeset(described(change(action="Import"))))
        self.assertTrue(check_changeset(described(change(), Capabilities=["CAPABILITY_IAM"])))

    def test_rejects_unavailable_or_empty(self):
        self.assertTrue(check_changeset(described(change(), ExecutionStatus="UNAVAILABLE"), require_available=True))
        self.assertTrue(check_changeset(described(change(), Status="FAILED"), require_available=True))
        self.assertTrue(check_changeset({"Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE"}, require_available=True))


if __name__ == "__main__":
    unittest.main()
