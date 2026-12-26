# Bootstrap workflows (draft)

Two reusable workflows run CloudFormation change sets for a small, reviewed set of resource types. They have no triggers of their own and create no stacks directly. Call them by immutable tag, for example `flowaxis-dev/cloud-aws/.github/workflows/bootstrap-propose.yml@v7`. They work from a copy in your own organization or consumed by tag from another one: the library checkout uses the workflow's own repository and commit (`job.workflow_repository` and `job.workflow_sha`), so nothing is fixed to `flowaxis-dev` and nothing runs in the organization that publishes them.

| Workflow | Environment | AWS role | What it does |
|---|---|---|---|
| `bootstrap-propose.yml` | `sandbox` or `prod` | `<prefix>-workflow-proposer` | Checks the stack name and the template, runs cfn-lint and cfn-guard, publishes the template to `stacks/<sha256>/` and creates a change set without capabilities. Prints a summary. Does not execute. |
| `bootstrap-execute.yml` | `sandbox` or `prod` | `<prefix>-workflow-executor` | Re-checks the change set and the template stored in it, then executes it and waits for a complete status. Never deletes a stack. |

Both use the environment of the account, and the workflow file keeps their roles apart. One run does both:

```yaml
jobs:
  propose:
    permissions: {contents: read, id-token: write}
    uses: flowaxis-dev/cloud-aws/.github/workflows/bootstrap-propose.yml@v7
    with: {environment: prod, prefix: fx, account-id: '222222222222', region: us-east-1, template-bucket: fx-templates-222222222222-us-east-1,
      stack: fx-bootstrap-logs, template: cfn/stacks/log-group.yaml}
  execute:
    needs: propose
    permissions: {contents: read, id-token: write}
    uses: flowaxis-dev/cloud-aws/.github/workflows/bootstrap-execute.yml@v7
    with: {environment: prod, prefix: fx, account-id: '222222222222', region: us-east-1, stack: fx-bootstrap-logs,
      change-set: '${{ needs.propose.outputs.change-set }}'}
```

A replacement or a removal still stops at `propose` or `execute`, unless the caller passes the option for it.

`bootstrap_gate.py` is the shared offline check. It refuses any IAM resource, custom resource, nested stack or transform, any type outside Lambda layer version, SSM parameter and log group, stack names outside `<prefix>-bootstrap-*`, capabilities, imports, and replacements or removals unless the caller passes `allow-replace` or `allow-remove`. `guard/bootstrap-stacks.guard` is a copy of the rules in `flowaxis-dev/bootstrap` (`cfn/guard`); change both together.

The roles, the trust on `job_workflow_ref` at `refs/tags/<tag>` and the environment subjects come from the access template in `flowaxis-dev/bootstrap` (`cfn/access`). The workflow tag in that trust must match the tag the caller uses. An access stack from `bootstrap` `v5` accepts only `v5` or later of these workflows, because `v4` still declares the KMS types. An access stack from `bootstrap` `v7` needs `v6`, and one from `v8` needs `v7`. Stacks with IAM roles and layer archives use other workflows: see [roles](roles.md).

## Validation done

Unit tests for the gate cover allowed and refused templates, stack names and change sets, including an IAM role in a template and in a change set. `actionlint` passes except that it does not know `job.workflow_sha`, which core already uses. Workflows were not run and nothing was applied to AWS.

## Limits

Needs a real account to confirm the OIDC `job_workflow_ref` condition, `cloudformation:*` condition keys and the template stored with a change set. Termination protection and the two environments are set by hand. Launching the access stack and the first run need separate authorization.
