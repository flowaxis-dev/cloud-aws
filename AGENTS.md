# Engineering rules

Read roadmap.md and docs/progress.md before changes. Follow the FlowAxis Core contract.
Keep tests offline with synthetic identifiers. Never commit credentials, plans or state.
Use feature branches and reviewed PRs into release branches. Preserve protections.
Real operations, permissions changes and publication need separate authorization.
Update progress and roadmap with test scope and outstanding risks.
Test synthetic identity claims and alias readback without tokens, SDK clients or network calls. Keep rollback separately authorized.
Preserve the flowaxis-merge result check and the read-only review workflow. Pin shared cross-repository workflows by commit.

Offline follow-up in PR #1. MockOIDC optionally records nonce hashes in a dedicated SQLite file outside the checkout. Reuse the same trusted path for all sessions. The default is still in memory. The independent ECR example verifies a synthetic Linux OCI manifest, config ID, gzip layer descriptor hashes and sizes against a pinned target and readback. It does not unpack layers, authenticate a registry, or deploy to ECS or EC2. Run python -m unittest discover -s tests. Core pins 0549312f for readback. Requalify any new rollout revision separately.

Keep container rollout synthetic. Require one exact target, role, generation, manifest digest, immutable decision and verified health. Require a separate decision for recovery. Never infer SSH, SSM or a registry connection.
