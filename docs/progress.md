# Engineering checkpoint

## 2026-12-19 · In-memory AWS publication receipt and identity checks

Initial integration targets `release/0.1.0` from `feature/offline-foundation`.
See the [pull request and checks](https://github.com/flowaxis-dev/cloud-aws/pulls?q=is%3Apr+head%3Afeature%2Foffline-foundation) for the exact head and merge candidate. Local scope only. No release or cloud qualification.

Two unit tests covering target isolation, idempotence and receipt verification.

Next step — Model OIDC session constraints, version promotion, readback and rollback. Decide code ownership with IaC before a pilot.

## 2026-12-19 · F5

[PR #1](https://github.com/flowaxis-dev/cloud-aws/pull/1) adds synthetic claims and single-writer Lambda version history. Six tests cover identity, session replay, receipt corruption, stale promotion, rollback and uncertain readback. All cloud data stays in memory. Next verify the Core integration and keep code ownership in the deployment adapter.

## 2026-12-19 · F7 governance

PR #1 verifies merge parents, route, secrets and applicable checks. Review the latest flowaxis-merge job on the current candidate. No ruleset was changed and no major version was published.

Offline follow-up in PR #1. MockOIDC optionally records nonce hashes in a dedicated SQLite file outside the checkout. Reuse the same trusted path for all sessions. The default is still in memory. The independent ECR example verifies a synthetic Linux OCI manifest, config ID, gzip layer descriptor hashes and sizes against a pinned target and readback. It does not unpack layers, authenticate a registry, or deploy to ECS or EC2. Run python -m unittest discover -s tests. Core pins 0549312f for readback. Requalify any new rollout revision separately.

PR #1 extends OCI readback with in-memory rollout and recovery scenarios for ECS and EC2. Twelve tests passed locally. The model rejects stale decisions, target drift, uncertain health, substituted manifests and unauthorized rollback. No network, host access or infrastructure changes.

## 2026-12-22

Draft reusable workflows `bootstrap-propose.yml` and `bootstrap-execute.yml` plus the offline gate `bootstrap_gate.py` and 13 unit tests. The gate refuses IAM, custom and nested resources, transforms, capabilities, stack names outside the prefix and unapproved replacement or removal. Twenty-five tests pass locally. Workflows are workflow_call only and were not run. No AWS access. See [bootstrap](bootstrap.md).

## 2026-12-23

The bootstrap workflows check out the library from their own repository (`job.workflow_repository`) at `job.workflow_sha` instead of a fixed `flowaxis-dev/cloud-aws`, so they run unchanged from a copy in another organization. Pairs with the `WorkflowOrg` parameter of the access template in `flowaxis-dev/bootstrap`. Not run against AWS.

## 2026-12-25

`lambda-publish.yml` and `lambda_publish.py` publish an ARM64 Lambda ZIP by digest to a versioned bucket. Seven tests with a fake AWS CLI cover the receipt, repeated publication, corrupt readback, an unversioned bucket, denied upload, unexpected packages and a changed build. The checker also accepted a real ZIP built from the `runtime-go` example, and two builds had the same digest. The workflow was not run and nothing was uploaded to AWS.

`lambda-publish.yml` gained the option `attest`, which signs and verifies build provenance before publishing. `bootstrap-propose.yml` now declares its resource types, as the access template requires, and no longer treats every failed read as a missing stack: only "does not exist" creates one, a stack that was only proposed is still a creation, and a denied read stops. The step runs in the tests with a fake AWS CLI. Attestation was not exercised.

KMS key and alias left the types that the bootstrap gate, the guard copy and the change-set declaration accept, matching the removal in `flowaxis-dev/bootstrap`. Unit tests refuse both types. Not run against AWS.

Roles and layers prepared for `v6`, with `bootstrap` `v7`. `roles_gate.py` resolves the template of a change set and decides from the final roles, trusts and policies. `roles_pipeline.py` creates or executes the change set with a review SHA-256. `layer_publish.py` builds a reproducible layer ZIP and creates it once. New workflows `roles-propose.yml`, `roles-execute.yml` and `layer-publish.yml`. The gate needs PyYAML, installed by hash. Tests cover stacks out of scope, roles without the boundary, changes to the pipeline itself, another digest, removal, replacement, adoption of the real `lambda-app.yaml` and repeated publication of the same ZIP. Compared with the real `v6` template, adoption changes the boundary and tags of three roles and two policies, and neither old boundary. Not run against AWS.

## 2026-12-26

Two environments prepared for `v7`, with `bootstrap` `v8`. Every reusable workflow that reaches AWS takes `environment`, `sandbox` or `prod`, and the workflow file separates the roles. A caller can propose and execute in one run, because the change set and its SHA-256 pass between the jobs. `lambda-publish.yml` derives the role and the bucket from `prefix` and publishes under `repository_id:<ID>/`, with the ID from GitHub and not from an input. The offline models use `sandbox` instead of `hom`. `roles-propose.yml` keeps the `bootstrap` `v7` commit, because `lambda-app.yaml` did not change. Unit tests pass locally. The workflows were not run, and nothing was applied to AWS: the central role depends on the custom subject, which is documented by AWS but not confirmed in an account.

The account test of the custom subject was skipped by decision of the owner. The README now says that it is untested and that no state may move before it.

## 2026-12-26 · Release flow

`release-flow.yml` calls the flow of Core `v2.1.0`: it opens the pull requests from a change to `release/X.Y.Z` and from there to `main`, and the merge into `main` creates the tag. People only merge. From here on each version has its own release branch, instead of the fixed `release/0.1.0`. No library code changed.

## 2026-12-27 · Site publication

`site-publish.yml` tests and builds a static site with the packager of `runtime-node`, without credentials, and publishes the ZIP with the role, folder and receipt of `lambda-publish.yml`. `site_publish.py` only adds the rules for the content. Unit tests pass locally with a simulated bucket. The workflow was not run and nothing touched AWS.

## 2026-12-27 · Variables of the site build

`site-publish.yml` takes the optional input `build-env` and hands it to the packager of `runtime-node` `v0.3.0`, which checks the names and gives them to `npm run build` only. Without it nothing changes. Unit tests pass locally. The workflow was not run and nothing touched AWS.

## 2026-12-29 · GitHub App in the release flow

`release-flow.yml` and the review check use Core `v3.0.0`. The pull requests of the flow are opened with a token of the GitHub App in `FLOW_APP_CLIENT_ID` and `FLOW_APP_PRIVATE_KEY` instead of `FLOW_TOKEN`, so their checks start without a click. Without the App the run fails and says what is missing. The tag still uses `GITHUB_TOKEN`.

## 2026-12-29 · No Go cache in the Lambda publication

An optional Go cache for `lambda-publish.yml` was assessed and rejected. The README gives the reasons and the local measurements. No workflow changed. A test now fails if a publication workflow restores a cache. Local tests only, nothing was run in AWS. Remaining: test and build could share compiled objects inside one run, on an ARM64 runner with `-trimpath` in the tests. That needs a change in `runtime-go` and a decision first.

## 2026-12-30 · Choice of the runner

The workflows take `runner`, `ubuntu-24.04` by default or `ubuntu-24.04-arm`, from a closed list. cfn-lint, cfn-guard and the build of the Lambda and site examples ran on both, with identical ZIPs. The unit tests now run on both. Nothing ran against AWS.

## 2026-12-30 · Shared compilation on ARM64

`lambda-publish.yml` uses `runtime-go` `v1.0.2` and passes `--trim-tests` only on the ARM64 runner. The packager was timed on GitHub runners, 71 s on x86-64 and 22 s on ARM64, with identical ZIPs. Without `runner` nothing changes. This workflow was not run and nothing touched AWS.
