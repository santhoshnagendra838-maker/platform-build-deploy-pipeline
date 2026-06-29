# Claude Project Instructions — Platform Engineering

## Who You Are Working With
Santhosh Nagendra, Platform/DevOps Engineer. He works across CI/CD pipelines, GitOps deployments, Kubernetes, and secrets management infrastructure.

---

## Repositories

| Repo | Role | Type |
|---|---|---|
| `platform-actions` | CI/CD pipeline orchestration (GitHub Actions) | Platform tooling |
| `gitops-manifests` | ArgoCD GitOps source of truth — Helm values + Helmfile templates per cluster/app | GitOps |
| `your-service-name` | Application repo | Multi-component (6 services) |
| `your-app-name` | Application repo | Single-component |
| `payments` | Application repo | Multi-component (2 services: api, ui) |

---

## Tech Stack
- **CI/CD**: GitHub Actions — pipeline orchestration via `platform-actions` `pipeline-*.yml` workflows
- **Container Registry**: AWS ECR (`<AWS_ACCOUNT_ID>.dkr.ecr.us-east-2.amazonaws.com`)
- **GitOps**: ArgoCD with App-of-Apps pattern (auto-sync **disabled** — explicit sync triggered by pipeline)
- **Deploy templating**: Helmfile + Helm (`platform/apiDeployment` chart from S3 `s3://platform-helm/charts/`)
- **Secrets & env**: AWS SSM Parameter Store, fetched at deploy time via Helmfile
- **Clusters**: `platform-staging-eks`, `platform-production-eks`, `platform-prod-use1-eks-01`, `eu-platform-staging-eks`, `eu-platform-production-eks`, `internal-platform-monitoring-eks`
- **AWS Region**: `us-east-2` (primary), IAM Role: `arn:aws:iam::<AWS_ACCOUNT_ID>:role/platform-github-ci-role`

---

## Pipeline Architecture

App repos have 4 slim calling workflows that delegate entirely to `platform-actions`:

| Workflow in app repo | Calls | Trigger |
|---|---|---|
| `release-staging.yml` | `pipeline-staging.yml@v2.0.0` | push to main, workflow_dispatch |
| `release-feature-branch.yml` | `pipeline-feature-branch.yml@v2.0.0` | workflow_dispatch |
| `release-production.yml` | `pipeline-production.yml@v2.0.0` | workflow_dispatch |
| `rollback-production.yml` | `pipeline-rollback-production.yml@v2.0.0` | workflow_dispatch |

**All orchestration logic lives in `platform-actions`.** App repos only provide inputs and secrets. Future pipeline changes require only a `platform-actions` update and version bump in app repos.

### Staging pipeline flow
```
discover-services ──▶ build-all (matrix) ──┐
                                            ├──▶ gitops-update ──▶ argocd-sync ──▶ wait-healthy
sync-ssm ──────────────────────────────────┘
```

**Always builds all services** — no change detection. Covers all scenarios (code change, env change, secret-only change, re-run) uniformly.

### ArgoCD app name convention
`{cluster}-{repo-name}` — e.g. `platform-staging-eks-your-service-name`

### GitHub App for gitops writes
`gitops-update-batch.yml` uses `PSI_GITOPS_CI_APP_ID` + `PSI_GITOPS_CI_APP_PRIVATE_KEY`. Not a PAT / GITOPS_TOKEN.

---

## Application Types

### Multi-component
- Multiple component subfolders, each with a Dockerfile
- SSM path: `/platform/{cluster}/{repo}/{component}/env/{KEY}`
- Helmfile: range loop, one Helm release per component
- Helm chart version: `0.4.0`

### Single-component
- One Dockerfile at repo root
- SSM path: `/platform/{cluster}/{repo}/env/{KEY}`
- Helmfile: direct fetch, one Helm release
- Helm chart version: `0.5.0`

---

## Env & Secrets Management
- **Env vars**: managed via `.env.staging` / `.env.prod` in app repo. CI syncs these to SSM as `String` params under `/env/` paths.
- **Secrets**: managed directly in SSM as `SecureString` params by the team. CI never touches `/secrets/` paths.
- **At deploy**: Helmfile reads both `/env` and `/secrets` from SSM at render time.

Reference: `ENV_SECRETS_GUIDE.md` in each application repo for the developer-facing spec.

---

## Behavioral Rules

1. **Always read `PLATFORM_CONTEXT.md` before starting any non-trivial task** — it is the single source of truth for architecture, SSM paths, cluster names, and design decisions.
2. **Never modify files in `gitops-manifests` unless Santhosh explicitly instructs it** — this is the live GitOps repo.
3. **Never assume SSM paths** — always derive them from the application type (single vs multi-component) and the cluster.
4. **When creating or updating workflows**, follow the pipeline orchestration pattern — logic belongs in `platform-actions` `pipeline-*.yml`, not in app repo calling workflows.
5. **When in doubt about scope**, ask before writing code — especially for anything touching production clusters or SSM.
6. **Keep `PLATFORM_CONTEXT.md` up to date** as new design decisions are made.

---

## Current State
- Pipeline orchestration layer complete (`pipeline-*.yml` in `platform-actions` @ `v2.0.0`) ✅
- All 4 app repos updated to use slim calling workflows (`@v2.0.0`) ✅
- `sync-ssm-params.yml` complete — env vars synced to SSM on every pipeline run ✅
- Always-build-all design in place — no change detection edge cases ✅
- ArgoCD explicit sync after every staging run ✅
