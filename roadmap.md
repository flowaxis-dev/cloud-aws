# Roadmap

- F5 in review — caller and role binding, expiring sessions, immutable publication, Lambda promotion and explicit alias rollback.
- Next — qualify cross-process identity and deployment evidence before any pilot. Core integrates the offline models.
- Real IAM, storage and service operations require separate approval.
- F7 in review — validate the exact merge candidate and secret scan before enabling required checks.

Offline follow-up in PR #1. MockOIDC optionally records nonce hashes in a dedicated SQLite file outside the checkout. Reuse the same trusted path for all sessions. The default is still in memory. The independent ECR example verifies a synthetic Linux OCI manifest, config ID, gzip layer descriptor hashes and sizes against a pinned target and readback. It does not unpack layers, authenticate a registry, or deploy to ECS or EC2. Run python -m unittest discover -s tests. Core pins 0549312f for readback. Requalify any new rollout revision separately.

- ECS and EC2 digest rollout and recovery under offline review. Durable service state, deployment mechanisms and operational approval remain open.
- In review — Bootstrap change-set workflows. Next: run them once against a disposable account after the access stack is authorized.
- In review — real Lambda publication by digest. Next: tag as `v4` after merge, then publish once in a real account with authorization.
- In review — KMS types removed from the bootstrap workflows. Next: tag as `v5` after merge, together with `bootstrap` `v5`.
- In review — Roles and layer archives through the pipeline. `roles-propose.yml` and `check.yml` use the `bootstrap` `v7` commit. Tagged as `v6`.
- In review — Two environments, `sandbox` and `prod`, and the central publish role. Next: tag as `v7` after `bootstrap` `v8`, then confirm the subject `repository_id:<ID>` with one publication in a real account.

- Release flow in use: pull requests and tags are created by Core `flow.yml`. Next: confirm the first automatic tag of this repository.
- In review — Publication of static sites. Next: after `bootstrap` `v8.4`, publish one site from a sandbox release.
- In review — `build-env` of `site-publish.yml`. Next: merge `runtime-node` `v0.3.0` first, whose commit it pins, then tag `v7.2.0`.
- In review — No Go cache in `lambda-publish.yml`, with a test that keeps it out. The build on the ARM64 runner saves time without one. Next: publish one function from that runner.
