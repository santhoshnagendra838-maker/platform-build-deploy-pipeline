# Platform Context: CI/CD, GitOps & Secrets Architecture

> **Purpose**: Reusable context for architecture diagrams, design discussions, Claude skill/project creation, and forward-looking design work.
> **Last Updated**: 2026-06-16

---

## 1. Repositories Overview

| Repo | Role | Key Contents |
|---|---|---|
| `platform-actions` | CI/CD reusable workflows (GitHub Actions) | `pipeline-*.yml` orchestration layer + low-level reusable workflows under `.github/workflows/`, examples under `examples/` |
| `gitops-manifests` | GitOps source of truth (ArgoCD) | `clusters/`, `app-of-apps/`, per-cluster/app Helm values + Helmfile templates |
| `your-service-name` | Multi-component app (6 microservices) | Node.js app, each service has its own Dockerfile in a subfolder |
| `your-app-name` | Single-component app | Node.js app with one Dockerfile at repo root |
| `payments` | Multi-component app (2 services: `api`, `ui`) | Payments service |

---

## 2. CI/CD Pipeline — `platform-actions`

App repos call one of 4 **pipeline orchestration workflows**. All orchestration logic lives in `platform-actions` — app repos only pass inputs and secrets.

### Pipeline workflows (public API for app repos)

| Workflow | Trigger | Purpose |
|---|---|---|
| `pipeline-staging.yml` | push to `main`, `workflow_dispatch` | Full staging deploy — discover, build all, SSM sync, gitops update, ArgoCD sync |
| `pipeline-feature-branch.yml` | `workflow_dispatch` | Build-only — discover + build all on the specified branch, no deploy |
| `pipeline-production.yml` | `workflow_dispatch` | Production promotion — SSM sync + ECR retag + gitops-manifests PR |
| `pipeline-rollback-production.yml` | `workflow_dispatch` | Emergency rollback via ArgoCD native rollback mechanism |

### Staging pipeline job flow

```
discover-services ──▶ build-all (matrix) ──┐
                                            ├──▶ gitops-update ──▶ argocd-sync ──▶ wait-healthy
sync-ssm ──────────────────────────────────┘
```

### Step 1 — Discover Services
- Workflow: `detect-components.yml`
- Scans repo for all folders containing a `Dockerfile`
- Returns **all discovered services** — no change detection, no git diff
- Outputs: `matrix` (all services), `short_sha`, `has_components`

### Step 2 — Build & Push to ECR + Sync SSM (parallel)
- **Build**: `ecr-build-push.yml` — one parallel job per service (matrix fan-out). Always builds all services on every run.
- **SSM sync**: `sync-ssm-params.yml` — parses `.env.staging` and syncs env vars to SSM. Runs in parallel with the build.
- ECR repo: `<AWS_ACCOUNT_ID>.dkr.ecr.us-east-2.amazonaws.com/<ecr_repo_name>`
- IAM Role: `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role`

### Step 3 — GitOps Update
- Workflow: `gitops-update-batch.yml`
- Waits for both build-all and sync-ssm to succeed
- Updates `image.tag` in `clusters/{cluster}/apps/{repo-name}/values_{service}.yaml`
- Commits all tags in a **single atomic commit** to gitops-manifests
- Uses GitHub App credentials: `PSI_GITOPS_CI_APP_ID` + `PSI_GITOPS_CI_APP_PRIVATE_KEY`
- Staging clusters only (`platform-staging-eks`, `eu-platform-staging-eks`) — production clusters are blocked

### Step 4 — ArgoCD Sync
- Workflow: `argocd-sync.yml`
- Triggers after gitops-update succeeds
- Hard-refreshes the ArgoCD app then initiates sync
- ArgoCD auto-sync is **disabled** — this is the only way pods pick up new images or fresh SSM values
- ArgoCD app name convention: `{cluster}-{repo-name}` (e.g. `platform-staging-eks-your-service-name`)

### Step 5 — Wait for Healthy
- Workflow: `argocd-wait-healthy.yml`
- Polls until `Synced + Healthy`
- Fast-fails on `Degraded` — pipeline turns red immediately if pods fail

### Pipeline Concurrency
- **Staging**: `cancel-in-progress: true` — allows interrupting stuck health checks; next push cancels in-flight run
- **Production / Rollback**: `cancel-in-progress: false` — never interrupt a production operation
- Concurrency group: `${{ github.workflow }}-${{ github.ref }}` (feature-branch uses `${{ github.workflow }}-${{ inputs.branch }}`)

---

## 3. GitOps Deployment — `gitops-manifests`

### Cluster Structure
```
clusters/
  platform-staging-eks/
    apps/
      your-service-name/     ← multi-component
        helmfile.yaml.gotmpl
        values_user-api.yaml
        values_data-sync-worker.yaml
        values_region-a-sync-worker.yaml
        values_queue-worker.yaml
        values_auth-token-service.yaml
        values_region-b-sync-worker.yaml
      your-app-name/         ← single-component
        helmfile.yaml.gotmpl
        values_your-app-name.yaml
    infra/
  platform-production-eks/
    apps/  (same structure)
    infra/
  platform-prod-use1-eks-01/   (US East 1 production)
  eu-platform-staging-eks/
  eu-platform-production-eks/
  internal-platform-monitoring-eks/
app-of-apps/
  applicationset.yaml
  apps-manager.yaml
  infra-appset.yaml
  root-app.yaml
```

### App-of-Apps Pattern
ArgoCD uses an App-of-Apps pattern. `root-app.yaml` bootstraps the entire cluster state. `applicationset.yaml` dynamically generates ArgoCD Application objects for each app folder discovered under `clusters/{cluster}/apps/`.

### Per-App values files
Each `values_{service}.yaml` contains cluster-specific overrides:
- `replicaCount`
- `image.repository_url`, `image.repository_name`, `image.tag` (updated by CI)
- Ingress config (hostname, ALB annotations, certificate ARN)
- Resource requests/limits
- `namespace`, `nameOverride`, `set_repo`
- `git_commit`, `buildNumber`
- Helm chart: `platform/apiDeployment` (stored in S3: `s3://platform-helm/charts/`)
  - Multi-component apps use chart version `0.4.0`
  - Single-component apps use chart version `0.5.0`

---

## 4. Secrets & Environment Management

### Model

| | Env vars | Secrets |
|---|---|---|
| Source | `.env.staging` / `.env.prod` in app repo | AWS SSM Parameter Store (put directly by team) |
| Git | ✅ Committed (no sensitive data) | ❌ Never in git |
| CI role | CI syncs `/env` keys to SSM | Not involved — team writes directly to SSM |
| At deploy | Helmfile reads `/env` from SSM | Helmfile reads `/secrets` from SSM |

**No SOPS. No file encryption. No secrets in `.env` files.**

### SSM Path Convention

**Multi-component:**
```
/platform/{cluster}/{repo}/{component}/env/{KEY}       → String params
/platform/{cluster}/{repo}/{component}/secrets/{KEY}   → SecureString params
```

**Single-component:**
```
/platform/{cluster}/{repo}/env/{KEY}       → String params
/platform/{cluster}/{repo}/secrets/{KEY}   → SecureString params
```

### Environment Separation
| Environment | SSM Prefix | Cluster |
|---|---|---|
| Staging (US) | `platform/platform-staging-eks/{app}` | `platform-staging-eks` |
| Production (US) | `platform/platform-production-eks/{app}` | `platform-production-eks` |
| Production (US East 1) | `platform/platform-prod-use1-eks-01/{app}` | `platform-prod-use1-eks-01` |
| Staging (EU) | `platform/eu-platform-staging-eks/{app}` | `eu-platform-staging-eks` |
| Production (EU) | `platform/eu-platform-production-eks/{app}` | `eu-platform-production-eks` |

---

## 5. Application Repos

### `your-service-name` — Multi-component (6 services)

| Component | Description |
|---|---|
| `user-api` | API for agent lookups |
| `data-sync-worker` | Background data sync worker |
| `region-a-sync-worker` | Agent sync for India region |
| `region-b-sync-worker` | Agent sync for US region |
| `queue-worker` | Queue management worker |
| `auth-token-service` | Token management service |

- ECR repository: `your-service-name`
- Helm chart version: `platform/apiDeployment` `0.4.0`

### `your-app-name` — Single-component

- One Dockerfile at repo root
- ECR repository: `your-app-name`
- Helm chart version: `platform/apiDeployment` `0.5.0`

### `payments` — Multi-component (2 services)

| Component |
|---|
| `api` |
| `ui` |

- ECR repository: `payments`
- Helm chart version: `platform/apiDeployment` `0.4.0`

---

## 6. IAM & AWS Setup

| Resource | Value |
|---|---|
| AWS Account ID | `<AWS_ACCOUNT_ID>` |
| AWS Region (primary) | `us-east-2` |
| GitHub CI IAM Role | `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role` |
| ECR Registry | `<AWS_ACCOUNT_ID>.dkr.ecr.us-east-2.amazonaws.com` |
| Helm Chart S3 Bucket | `s3://platform-helm/charts/` |
| Helm Chart (multi-component) | `platform/apiDeployment` v`0.4.0` |
| Helm Chart (single-component) | `platform/apiDeployment` v`0.5.0` |

---

## 7. Key Design Decisions & Constraints

- **Pipeline orchestration layer**: App repos call `pipeline-*.yml` only. All job wiring, dependencies, and logic live in `platform-actions`. Future changes to pipeline behavior require only a platform-actions update + version bump.
- **Always build all**: Staging builds every service on every pipeline run. No change detection. Eliminates edge cases around re-runs, env-only changes, and secret-only updates. Docker layer caching keeps unchanged service builds fast.
- **ArgoCD auto-sync disabled**: Every sync is explicitly triggered by the pipeline. Ensures SSM values are populated before Helmfile renders. Env-only and secret-only changes still get an ArgoCD sync because the pipeline always runs after every push.
- **Atomic GitOps commits**: All component image tag updates land in one commit to avoid partial ArgoCD reconciliation.
- **GitHub App for gitops writes**: `gitops-update-batch` uses `PSI_GITOPS_CI_APP_ID` + `PSI_GITOPS_CI_APP_PRIVATE_KEY`. Not a PAT.
- **ArgoCD app name convention**: `{cluster}-{repo-name}` (e.g. `platform-staging-eks-your-service-name`).
- **Staging cancellable**: `cancel-in-progress: true` for staging — operators can interrupt stuck health checks by pushing a fix or re-running. Production and rollback are `cancel-in-progress: false`.
- **SSM path hierarchy**: Two shapes — multi-component includes `/{component}/` level; single-component goes directly to `/{repo}/env|secrets`.
- **Single Helm chart for all services**: `platform/apiDeployment` is shared — all per-service customization via `values_{service}.yaml`.
- **Versioned releases**: App repos pin to a release tag (e.g. `@v2.0.0`) for stability. Platform changes require a new tag and explicit bump in app repos.

---

## 8. Open Questions / Forward-Looking Topics

### Completed
- [x] **Developer-facing env file format** — `.env.staging` / `.env.prod` YAML format defined (see `ENV_SECRETS_GUIDE.md`)
- [x] **CI/CD sync pipeline (`sync-ssm-params.yml`)** — parses `.env.*` files and syncs env keys to SSM as String params. Handles single- and multi-component path shapes.
- [x] **Pipeline orchestration layer** — `pipeline-*.yml` workflows centralise all logic; app repos reduced to ~20-line calling workflows
- [x] **Always-build-all design** — change detection removed from staging pipeline; eliminates all re-run and env-only edge cases

### Pending Design
- [ ] Secret rotation strategy and how it propagates to running pods
- [ ] Drift detection between SSM actual values and what's running in cluster
- [ ] Cross-environment secret promotion workflow (staging → prod)
- [ ] External Secrets Operator (ESO) vs. Helmfile-at-deploy-time tradeoffs
- [ ] Secret versioning and rollback capability
- [ ] Observability: who changed what secret and when
- [ ] Multi-region secret replication (US vs. EU)
