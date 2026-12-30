# cloud-aws
AWS cloud provider workflows

Run `python -m unittest discover -s tests` and `python -m examples.publish` from this directory.
This in-memory model compares a synthetic identity with an independent target and verifies a versioned receipt.
There is no AWS client, real trust validation or deployment. Consumers will supply existing OIDC roles for publish, plan, apply and deploy separately in each enabled environment. Keep runtime roles separate.

## Offline delivery model

Run python -m unittest discover -s tests -v. MockOIDC compares synthetic claims with an independent caller, role map, clock and destination. Supply a unique nonce per stage. The returned account and role identify a simulated session. This is a policy fixture with no JWT or STS validation.

MockPublisher verifies the stored bytes. MockLambda requires explicit approval before changing the alias and checks the version afterward. Use a fresh operation ID for rollback. Only the previous version qualifies. A failed readback consumes the operation ID, so inspect state before any new decision. Process restart loses cloud mock history. Core coordinates these objects with the simulated saved plan.

Offline follow-up in PR #1. MockOIDC optionally records nonce hashes in a dedicated SQLite file outside the checkout. Reuse the same trusted path for all sessions. The default is still in memory. The independent ECR example verifies a synthetic Linux OCI manifest, config ID, gzip layer descriptor hashes and sizes against a pinned target and readback. It does not unpack layers, authenticate a registry, or deploy to ECS or EC2. Run python -m unittest discover -s tests. Core pins 0549312f for readback. Requalify any new rollout revision separately.

## Container recovery rehearsal

MockRollout models a single writer for one ECS cluster, service and container or one EC2 deployment group. A trusted fixture supplies the target, identity and expiring decision. Stage checks the reviewed manifest reference, platform, config and compressed blobs with verify_image. A consumed operation cannot be retried. Until a healthy, exact-target observation arrives, all further changes are blocked. A healthy observation of the old version resolves an unchanged deployment. Use a new rollback decision for the immediately previous verified digest.

Run python -m unittest discover -s tests -v. The tests use synthetic observations and identities. History is in memory. This model does not render a task definition, update instances, authenticate to ECR, or infer a host transport.

## Lambda publication

> **Not tested in AWS.** The separation by `repository_id:<ID>` is documented by AWS and was only modelled offline here. Do not migrate any state to the new key before confirming, in a real account, that a repository reaches its own key and is refused on the key of another.

`.github/workflows/lambda-publish.yml` publishes a real ZIP. The `build` job tests and builds a Go module for ARM64 with the `runtime-go` packager and has no credentials. The `publish` job never runs application code. It checks the build digest and the binary, creates `repository_id:<ID>/<sha256>.zip` without overwriting and reads the checksum and version back.

The output `artifact` is a JSON receipt for the variable `artifact` of the `iac-opentofu` deploy workflow. The role `<prefix>-publish` and the bucket come from the `<prefix>-access` stack in `flowaxis-dev/bootstrap`, so the caller passes only `prefix`, account and region. The role can write only under the ID of the repository that runs, which GitHub puts in the token. The job uses the environment `sandbox`, from `release/**`, or `prod`, from `main`. The repository must ask GitHub for the subject `repository_id:<ID>` first: see the setup in `flowaxis-dev/core`, `docs/pipeline-v2.md`. With `enabled: false` no job runs.

With `attest: true` the workflow also signs build provenance for the ZIP and verifies it before publishing. If signing or verification fails, nothing is published. GitHub offers attestations for public repositories, and for private ones only on Enterprise Cloud. Elsewhere leave it `false`: the SHA-256 check still applies, but there is no signed provenance. Callers grant `attestations: write`, `contents: read` and `id-token: write` in both cases, because GitHub checks the permissions of skipped jobs too.

### No Go cache

The build does not restore a Go cache and has no input to turn one on. A cache would let another workflow run change the published binary:

- Only the compile cache saves time. In a local measurement with the AWS SDK, on two CPUs, test and build took 80 s without a cache, 82 s with only the modules cached and 6 s with compiled objects cached. Downloading the modules took 1 s.
- Go does not check compiled objects against the source. In a local test one changed entry in that cache reached the ZIP, while `go mod verify` and the packager passed.
- Caching only the modules is not safe either. `actions/cache` extracts with `tar -P`, so a changed archive can write outside the cache folder, including over the Go toolchain, before any check runs.
- GitHub keeps the caches of pull requests and of other branches away from `main` and `release/**`. However, any job with cache write access on the same branch, or on `main`, can save an entry that this build would restore. This workflow cannot check who saved it, and `attest: true` would sign the result.

### Faster build on ARM64

With `runner: ubuntu-24.04-arm` the build reuses the dependencies that the tests compiled in the same job, and nothing is kept between runs. One run each on GitHub runners with four CPUs, with the AWS SDK, took 71 s on x86-64 and 22 s on ARM64, with identical ZIPs. For this the tests run with `-trimpath`, so a test that finds its files with `runtime.Caller` can fail there. The default runner behaves as before.

## Site publication

`.github/workflows/site-publish.yml` does the same for a static site, such as an Angular application. The `build` job runs `npm ci` from the lockfile without install scripts, then the scripts `test` and `build` of `package.json`, with the packager of `runtime-node` and Node.js 24.24.0. The `publish` job checks the digest and the file names, and publishes with the same role, folder and receipt. It takes two more inputs: `output-directory`, the directory that the build creates, and the optional `build-env`, a JSON object with variables `PUBLIC_*` that only `npm run build` gets. They end up in public files, so never pass a secret.

It does not put files in the bucket of the site: only `deploy.yml` of `iac-opentofu` does, with the receipt. It needs `bootstrap` `v8.4`, where the trust of `<prefix>-publish` accepts this file. Not tested in AWS.

## Runner

Every workflow takes `runner`, `ubuntu-24.04` by default or `ubuntu-24.04-arm`, for all its jobs. Any other value fails before a job starts, so no job with credentials goes to a self-hosted machine. On ARM there is no Google Chrome for the tests of a site. See [what works on ARM](https://github.com/flowaxis-dev/core/blob/main/docs/runners.md).

## Roles and layers

`roles-propose.yml` and `roles-execute.yml` show and apply, in one run, stacks with IAM roles under fixed permissions boundaries. `layer-publish.yml` builds a checked, reproducible layer ZIP from a public file and publishes it by digest. See [roles and layers](docs/roles.md) for use, limits and migration.
