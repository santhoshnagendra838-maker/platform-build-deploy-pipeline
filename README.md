# platform-actions

Shared GitHub Actions reusable workflows for microservice delivery pipelines.
App repos call the **pipeline orchestration workflows** — they never call low-level workflows directly.

---

## How app repos use this

Each app repo has 4 slim calling workflows that delegate entirely to this repo:

```yaml
# .github/workflows/release-staging.yml
jobs:
  pipeline:
    uses: santhoshnagendra838-maker/platform-build-deploy-pipeline/.github/workflows/pipeline-staging.yml@v2.0.0
    with:
      repo_name:     ${{ github.event.repository.name }}
      ecr_repo_name: ${{ github.event.repository.name }}
      cluster:       platform-staging-eks
      env_file:      .env.staging
      argocd_server: ${{ vars.ARGOCD_SERVER }}
    secrets:
      aws_role_arn:           arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role
      gitops_app_id:          ${{ secrets.PSI_GITOPS_CI_APP_ID }}
      gitops_app_private_key: ${{ secrets.PSI_GITOPS_CI_APP_PRIVATE_KEY }}
      argocd_token:           ${{ secrets.ARGOCD_TOKEN }}
```

All orchestration logic lives here. App repos only provide inputs and secrets. See `examples/` for all 4 workflow templates.

---

## Pipeline orchestration workflows (public API)

These are the only workflows app repos should reference.

### `pipeline-staging.yml`

Full staging pipeline triggered on push to `main` or `workflow_dispatch`.

**Job flow:**
```
discover-services ──▶ build-all (matrix) ──┐
                                            ├──▶ gitops-update ──▶ argocd-sync ──▶ wait-healthy
sync-ssm ──────────────────────────────────┘
```

Always builds **all** services on every run — no change detection. Docker layer caching keeps unchanged service builds fast.

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `repo_name` | ✅ | — | App repo name — used for SSM path and gitops values path |
| `ecr_repo_name` | ✅ | — | ECR repository name |
| `cluster` | ❌ | `platform-staging-eks` | Staging cluster |
| `env_file` | ❌ | `.env.staging` | Env file to sync to SSM |
| `aws_region` | ❌ | `us-east-2` | AWS region |
| `aws_role_arn` | ❌ | `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role` | IAM role for ECR push |
| `argocd_server` | ✅ | — | ArgoCD API server URL |

| Secret | Required | Description |
|--------|----------|-------------|
| `aws_role_arn` | ✅ | IAM role for SSM sync |
| `gitops_app_id` | ✅ | GitHub App ID for gitops-ci |
| `gitops_app_private_key` | ✅ | GitHub App private key for gitops-ci |
| `argocd_token` | ✅ | ArgoCD API token (read + sync) |

---

### `pipeline-feature-branch.yml`

Build-only pipeline for feature branches and hotfixes. Triggered via `workflow_dispatch`.
Builds all services on the specified branch. Does **not** update gitops-manifests or trigger ArgoCD.

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `ecr_repo_name` | ✅ | — | ECR repository name |
| `branch` | ✅ | — | Branch to build (e.g. `feat/my-feature`) |
| `aws_role_arn` | ❌ | `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role` | IAM role for ECR push |
| `reason` | ❌ | — | Optional reason (shows in run history) |

---

### `pipeline-production.yml`

Production promotion pipeline. Triggered via `workflow_dispatch` only.

Syncs `.env.prod` to SSM, then retags the latest staging ECR image with an immutable release tag and opens a PR in gitops-manifests. ArgoCD syncs when the PR is reviewed and merged. No Docker build — promotes the image already built by staging.

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `repo_name` | ✅ | — | App repo name |
| `ecr_repo_name` | ✅ | — | ECR repository name |
| `cluster` | ❌ | `platform-production-eks` | Production cluster |
| `env_file` | ❌ | `.env.prod` | Env file to sync to SSM |
| `aws_role_arn` | ❌ | `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role` | IAM role for ECR retag |

| Secret | Required | Description |
|--------|----------|-------------|
| `aws_role_arn` | ✅ | IAM role for SSM sync |
| `gitops_app_id` | ✅ | GitHub App ID for gitops-ci |
| `gitops_app_private_key` | ✅ | GitHub App private key |

---

### `pipeline-rollback-production.yml`

Emergency production rollback via ArgoCD's native rollback mechanism. Triggered via `workflow_dispatch`.
Immediately restores pods to the previous deployment revision. Does **not** modify gitops-manifests — manual PR required after rollback.

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `app_name` | ✅ | — | ArgoCD app name: `{cluster}-{repo-name}`, e.g. `platform-production-eks-my-app` |
| `cluster` | ❌ | `platform-production-eks` | Target cluster |
| `component` | ❌ | — | Specific component (optional, for guidance output only) |

| Secret | Required | Description |
|--------|----------|-------------|
| `argocd_server` | ✅ | ArgoCD server hostname |
| `argocd_token` | ✅ | ArgoCD auth token with rollback permissions |

---

## Low-level reusable workflows

Called internally by the pipeline orchestration workflows. App repos should not reference these directly.

| Workflow | Purpose |
|---|---|
| `detect-components.yml` | Discovers all Dockerfiles in the repo; returns full service matrix + `short_sha` |
| `ecr-build-push.yml` | Builds a Docker image for one service and pushes to ECR |
| `sync-ssm-params.yml` | Parses `.env.*` files and syncs env vars to AWS SSM as `String` params |
| `gitops-update-batch.yml` | Commits all image tags atomically to gitops-manifests (staging clusters only) |
| `argocd-sync.yml` | Hard-refreshes and triggers ArgoCD sync via API |
| `argocd-wait-healthy.yml` | Polls ArgoCD until `Synced + Healthy`; fast-fails on `Degraded` |
| `release-to-production-retag-pr.yml` | Creates a dated release tag, retags ECR images, opens gitops-manifests PR |
| `rollback.yml` | Executes ArgoCD native rollback to previous revision |

---

## Design decisions

- **Always build all** — staging builds every service on every run. No change detection. Docker layer caching keeps it fast. Eliminates all edge cases around re-runs, env-only changes, and secret-only updates.
- **ArgoCD auto-sync disabled** — every sync is explicitly triggered by the pipeline after gitops-update. This ensures SSM values are always populated before ArgoCD renders Helmfile.
- **ArgoCD app name convention** — `{cluster}-{repo-name}`, e.g. `platform-staging-eks-your-service-name`.
- **Atomic GitOps commits** — all component image tag updates land in one commit to avoid partial ArgoCD reconciliation.
- **GitHub App for gitops writes** — `gitops-update-batch` uses `PSI_GITOPS_CI_APP_ID` + `PSI_GITOPS_CI_APP_PRIVATE_KEY` (not a PAT).
- **Concurrency** — staging allows `cancel-in-progress: true` (interrupt stuck health checks). Production and rollback use `cancel-in-progress: false`.
- **Secrets** — CI syncs only `/env` paths (String type). `/secrets` paths are managed directly in SSM by the team as SecureString params. CI never touches secrets.

---

## Secrets required in app repos

| Secret / Variable | Where | Description |
|---|---|---|
| `AWS_ROLE_ARN` | Org secret or inline | IAM role ARN for SSM sync |
| `PSI_GITOPS_CI_APP_ID` | Org secret | GitHub App ID for gitops-manifests write access |
| `PSI_GITOPS_CI_APP_PRIVATE_KEY` | Org secret | GitHub App private key |
| `ARGOCD_TOKEN` | Org secret | ArgoCD API token (read + sync) |
| `ARGOCD_SERVER` | Org secret | ArgoCD server hostname (rollback only) |
| `ARGOCD_SERVER` | Repo variable (`vars.`) | ArgoCD server URL for staging/production sync |

---

## Versioning

App repos pin to a specific release tag for stability:

```yaml
uses: santhoshnagendra838-maker/platform-build-deploy-pipeline/.github/workflows/pipeline-staging.yml@v2.0.0
```

| Tag | Description |
|---|---|
| `v1.0.0` | Stable baseline — individual reusable workflows, change-detection-based staging pipeline |
| `v2.0.0` | Pipeline orchestration layer — `pipeline-*.yml` public API, always-build-all, explicit ArgoCD sync |

---

## Repository structure

```
platform-actions/
├── .github/
│   └── workflows/
│       ├── pipeline-feature-branch.yml          ← PUBLIC: app repos call this
│       ├── pipeline-staging.yml                 ← PUBLIC: app repos call this
│       ├── pipeline-production.yml              ← PUBLIC: app repos call this
│       ├── pipeline-rollback-production.yml     ← PUBLIC: app repos call this
│       ├── detect-components.yml                ← internal
│       ├── ecr-build-push.yml                   ← internal
│       ├── sync-ssm-params.yml                  ← internal
│       ├── gitops-update-batch.yml              ← internal
│       ├── argocd-sync.yml                      ← internal
│       ├── argocd-wait-healthy.yml              ← internal
│       ├── release-to-production-retag-pr.yml   ← internal
│       └── rollback.yml                         ← internal
└── examples/
    ├── release-staging-pipeline.yaml
    ├── release-feature-branch-pipeline.yaml
    ├── release-production.yml
    └── rollback-production.yml
```

---

## Adding a new reusable workflow

1. Create `.github/workflows/<your-workflow>.yml` with `on: workflow_call`
2. Call it from the appropriate `pipeline-*.yml` orchestration workflow
3. Document inputs, outputs, and secrets in this README
4. Cut a new release tag — app repos must bump their pin to pick up the change
