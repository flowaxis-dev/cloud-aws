"""Every job that reaches AWS runs in one of the two environments and assumes the role of its own file."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
ROLES = {"bootstrap-propose": "workflow-proposer", "bootstrap-execute": "workflow-executor", "roles-propose": "iam-proposer",
         "roles-execute": "iam-executor", "layer-publish": "layer-publisher", "lambda-publish": "publish", "site-publish": "publish"}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.files = {name: yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8")) for name in ROLES}

    def test_the_caller_gives_only_the_environment(self):
        for name, body in self.files.items():
            with self.subTest(name):
                self.assertTrue(body[True]["workflow_call"]["inputs"]["environment"]["required"])
                used = [job["environment"] for job in body["jobs"].values() if "environment" in job]
                self.assertEqual(used, ["${{ inputs.environment }}"])

    def test_roles_come_from_the_prefix(self):
        for name, body in self.files.items():
            assumed = [(step["with"]["role-to-assume"], "environment" in job) for job in body["jobs"].values() for step in job["steps"]
                       if "aws-actions/configure-aws-credentials" in step.get("uses", "")]
            self.assertEqual(assumed, [("arn:aws:iam::${{ inputs.account-id }}:role/${{ inputs.prefix }}-" + ROLES[name], True)], name)

    def test_publication_names_the_repository_by_the_id_of_github(self):
        for name in ("lambda-publish", "site-publish"):
            text = (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8")
            self.assertIn('--repository-id "$GITHUB_REPOSITORY_ID"', text)
            self.assertNotRegex(text, r"GITHUB_REPOSITORY_ID:")
            self.assertTrue(re.search(r"prod:refs/heads/main \| sandbox:refs/heads/release/\?\*\) ;;", text))

    def test_application_code_never_runs_with_credentials(self):
        for name in ("lambda-publish", "site-publish"):
            jobs = self.files[name]["jobs"]
            self.assertEqual(jobs["build"]["permissions"], {"contents": "read"})
            self.assertNotIn("path: src", yaml.safe_dump(jobs["publish"]))

    def test_publication_never_restores_a_cache(self):
        # A restored compile cache reaches the binary and go mod verify does not see it. See README.md.
        off = {"actions/setup-go": ("cache", False), "actions/setup-node": ("package-manager-cache", False)}
        for name in ("lambda-publish", "site-publish", "layer-publish"):
            for job in self.files[name]["jobs"].values():
                for step in job["steps"]:
                    action = step.get("uses", "").split("@")[0]
                    self.assertFalse(action.startswith("actions/cache"), name)
                    given = step.get("with", {})
                    if action in off:
                        key, value = off[action]
                        self.assertIs(given.get(key), value, name)
                    if action.startswith("actions/setup-") and action != "actions/setup-go":
                        self.assertNotIn("cache", given, name)

    def test_only_the_arm_runner_shares_compiled_objects_with_the_tests(self):
        step = next(step for step in self.files["lambda-publish"]["jobs"]["build"]["steps"] if step.get("id") == "build")
        for arch, expected in (("X64", []), ("ARM64", ["--trim-tests"])):
            with tempfile.TemporaryDirectory() as folder:
                fake = Path(folder) / "python3"
                fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/args"\ntouch "$RUNNER_TEMP/lambda.zip"\n', encoding="utf-8")
                fake.chmod(0o755)
                env = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "RUNNER_TEMP": folder, "RUNNER_ARCH": arch,
                       "DIRECTORY": "app", "GITHUB_OUTPUT": f"{folder}/output"}
                subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], env=env, check=True)
                args = (Path(folder) / "args").read_text(encoding="utf-8").splitlines()
                self.assertEqual(args[4:], ["arm64", *expected], arch)

    def test_build_variables_reach_only_the_build_and_never_the_shell(self):
        body = self.files["site-publish"]
        self.assertEqual(body[True]["workflow_call"]["inputs"]["build-env"]["default"], "{}")
        text = (WORKFLOWS / "site-publish.yml").read_text(encoding="utf-8")
        self.assertEqual(text.count("inputs.build-env"), 1)
        step = next(step for step in body["jobs"]["build"]["steps"] if step.get("id") == "build")
        self.assertEqual(step["env"]["BUILD_ENV"], "${{ inputs.build-env }}")
        self.assertIn('--build-env "$BUILD_ENV"', step["run"])


class RunnerTests(unittest.TestCase):
    """A free label could send a job with credentials to a self-hosted machine."""

    def test_every_job_takes_the_runner_from_a_closed_list(self):
        expression = """${{ contains(fromJSON('["ubuntu-24.04", "ubuntu-24.04-arm"]'), inputs.runner) && inputs.runner || '' }}"""
        found = set()
        for path in WORKFLOWS.glob("*.yml"):
            workflow = yaml.load(path.read_text(encoding="utf-8"), yaml.BaseLoader)
            if "workflow_call" not in workflow["on"]:
                continue
            found.add(path.stem)
            runner = workflow["on"]["workflow_call"]["inputs"]["runner"]
            self.assertEqual((runner["type"], runner["default"]), ("string", "ubuntu-24.04"), path.name)
            self.assertEqual({job["runs-on"] for job in workflow["jobs"].values()}, {expression}, path.name)
        self.assertEqual(found, set(ROLES))


if __name__ == "__main__":
    unittest.main()
