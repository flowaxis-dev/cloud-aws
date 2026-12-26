# Roles and layers through the pipeline

After the first manual launch of `<prefix>-access`, stacks with IAM roles and layer archives no longer need a person with AWS credentials. Three reusable workflows do it, with their own roles from `flowaxis-dev/bootstrap` `v8`.

| Workflow | Environment | AWS role | What it does |
|---|---|---|---|
| `roles-propose.yml` | `sandbox` or `prod` | `<prefix>-iam-proposer` | Creates a change set and prints every role, trust and policy in full, with the difference from the running stack and a review SHA-256. Never executes. |
| `roles-execute.yml` | `sandbox` or `prod` | `<prefix>-iam-executor` | Repeats the review on the change set in AWS and executes only with the same SHA-256. |
| `layer-publish.yml` | `sandbox` or `prod` | `<prefix>-layer-publisher` | Builds a checked, reproducible ZIP and creates `layers/<sha256>.zip`. |

`<prefix>-cfn-exec` and the `bootstrap-*` workflows stay without IAM.

## Stacks with roles

| Stack | Template | Content |
|---|---|---|
| `<prefix>-app-<app>` | `cfn/access/lambda-app.yaml` of `flowaxis-dev/bootstrap`, at the commit fixed in `roles-propose.yml` | publish, plan and apply roles of one application. Older model: new repositories use the central roles of `<prefix>-access` |
| `<prefix>-roles-<name>` | a YAML file of the calling repository | roles and policies `<prefix>-roles-<name>` or `<prefix>-roles-<name>-*` |

```yaml
name: Roles
on:
  workflow_dispatch:
    inputs:
      stack: {type: string, required: true}
      template: {type: string, default: ''}
      parameters: {type: string, default: '[]'}
      execute: {type: boolean, default: true, description: Turn off to see the review only}
      allow-remove: {type: boolean, default: false}
permissions: {}
jobs:
  propose:
    permissions: {contents: read, id-token: write}
    uses: flowaxis-dev/cloud-aws/.github/workflows/roles-propose.yml@v7
    with:
      environment: prod
      prefix: fx
      account-id: '222222222222'
      region: us-east-1
      stack: ${{ inputs.stack }}
      template: ${{ inputs.template }}
      parameters: ${{ inputs.parameters }}
  execute:
    needs: propose
    if: inputs.execute
    permissions: {contents: read, id-token: write}
    uses: flowaxis-dev/cloud-aws/.github/workflows/roles-execute.yml@v7
    with:
      environment: prod
      prefix: fx
      account-id: '222222222222'
      region: us-east-1
      stack: ${{ inputs.stack }}
      change-set: ${{ needs.propose.outputs.change-set }}
      review-sha256: ${{ needs.propose.outputs.review-sha256 }}
      allow-remove: ${{ inputs.allow-remove }}
```

One run proposes and executes. The SHA-256 passes from one job to the other, so what runs is what the first job printed. The environment is that of the account: `prod` runs from `main` and `sandbox` from `release/**`.

Always send every parameter that differs from its default. A parameter that is left out goes back to the default, and the review shows it.

### What is refused

- A stack outside the two scopes, before any call to AWS.
- Any type other than `AWS::IAM::Role` and `AWS::IAM::ManagedPolicy`, imports, nested stacks, transforms and dynamic references.
- A role without the exact boundary, or with a name outside the stack. `<prefix>-app-*` uses `<prefix>-delivery-ceiling` and `<prefix>-roles-*` uses `<prefix>-roles-ceiling`.
- A trust other than Lambda, Scheduler, EventBridge and Step Functions, or GitHub with exact audience, subject with IDs, branch and workflow tag of the calling organization or of the workflow organization.
- A policy from outside the template on a role, so that nothing is attached without being shown.
- A change to a boundary.
- A template that differs from the reviewed file, or a result in CloudFormation that differs from the resolved template.
- `Remove` and `Replacement`, unless `roles-execute.yml` receives `allow-remove` or `allow-replace`.
- Another change set, or the same one with other content: the SHA-256 changes.

IAM repeats the rules about scope, names, boundary and execution role. The content of trusts and policies, and the relation between a tag and an application, are checked only here, and by whoever reads the review.

The review replaces the account ID with `<account>`. CloudFormation may cut long values. Then the review shows a warning and its content comes only from the template.

## Layer archives

```yaml
    uses: flowaxis-dev/cloud-aws/.github/workflows/layer-publish.yml@v7
    with:
      environment: prod
      prefix: fx
      account-id: ${{ vars.AWS_ACCOUNT_ID }}
      region: us-east-1
      url: https://example.com/tool-1.0.0-linux-arm64.tar.gz
      sha256: <SHA-256 of the download>
      files: '[{"path": "tool/bin/tool", "sha256": "<SHA-256 of the binary>", "target": "bin/tool"}]'
      zip-sha256: <SHA-256 of the layer ZIP>
```

The `build` job has no credentials. It accepts only `https`, checks the download and each file, and builds a ZIP without compression, with fixed order, dates and modes, so the same files always give the same bytes. For the first run, use 64 zeros in `zip-sha256`: the job stops and prints the computed digest.

The ZIP differs from one made by hand, so its digest differs too. A layer that already exists keeps working and needs no new version.

The `publish` job can only create a new object. When `layers/<sha256>.zip` exists, the run ends well and changes nothing. The layer version still goes through `bootstrap-propose.yml` and `bootstrap-execute.yml`, with the output `key`.

## Migrate from `v6`

1. Tags: `bootstrap` `v8`, `cloud-aws` `v7` and `iac-opentofu` `v3`. Follow [Migrate to v8](https://github.com/flowaxis-dev/bootstrap/blob/main/cfn/README.md#migrate-to-v8) in `bootstrap`.
2. Every workflow for infrastructure gained the required input `environment`, `sandbox` or `prod`. The environments `<prefix>-bootstrap-*`, `<prefix>-iam-*` and `<prefix>-layer-publish` are no longer used.
3. `lambda-publish.yml` takes `prefix` instead of `publish-role` and `artifact-bucket`. It assumes `<prefix>-publish` in the environment `sandbox` or `prod`, and publishes to `repository_id:<ID>/`. A caller that still uses roles of `<prefix>-app-<app>` stays on the version in its `PublishTag`.

## Migrate from `v5`

1. Tags: `bootstrap` `v7` and `cloud-aws` `v6`. `iac-opentofu` stays on `v2`.
2. Follow [Migrate to v7](https://github.com/flowaxis-dev/bootstrap/blob/main/cfn/README.md#migrate-to-v7) in `bootstrap`. The stack `<prefix>-access` needs one last manual update, and only `WorkflowTag` changes, from `v5` to `v6`.
3. Pin every caller of the `bootstrap-*` workflows to `v6` right after that update, because the trust accepts one tag. The inputs of these workflows did not change.
4. `lambda-publish.yml` did not change. Each application keeps its `PublishTag` until you choose to move it, now through `roles-propose.yml`.

## Limits

Tests use a fake AWS CLI and the real `lambda-app.yaml`. The workflows were not run, and nothing was applied to AWS. The format of `AfterContext` in a real change set is the least certain part: if it differs, the proposal is refused and nothing changes. The template and the review do not see changes made outside CloudFormation. The two environments and their branch rule are set by hand.
