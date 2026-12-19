# cloud-aws
AWS cloud provider workflows

Run `python -m unittest discover -s tests` and `python -m examples.publish` from this directory.
This in-memory model compares a synthetic identity with an independent target and verifies a versioned receipt.
There is no AWS client, real trust validation or deployment. Consumers will supply existing OIDC roles for publish, plan, apply and deploy separately in each enabled environment. Keep runtime roles separate.

## Offline delivery model

Run python -m unittest discover -s tests -v. MockOIDC compares synthetic claims with an independent caller, role map, clock and destination. Supply a unique nonce per stage. The returned account and role identify a simulated session. This is a policy fixture with no JWT or STS validation.

MockPublisher verifies the stored bytes. MockLambda requires explicit approval before changing the alias and checks the version afterward. Use a fresh operation ID for rollback. Only the previous version qualifies. A failed readback consumes the operation ID, so inspect state before any new decision. Process restart loses cloud mock history. Core coordinates these objects with the simulated saved plan.

Offline follow-up in PR #1. MockOIDC optionally records nonce hashes in a dedicated SQLite file outside the checkout. Reuse the same trusted path for all sessions. The default is still in memory. The independent ECR example verifies a synthetic Linux OCI manifest, config ID, gzip layer descriptor hashes and sizes against a pinned target and readback. It does not unpack layers, authenticate a registry, or deploy to ECS or EC2. Run python -m unittest discover -s tests. Core retains the earlier adapter until separately requalified.
