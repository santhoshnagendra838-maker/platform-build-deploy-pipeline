# Platform — Onboarding Checklist

---

## Single-Component — `your-app-name`

One Dockerfile at repo root. Service name : repo name, everywhere.

### App Repo

- [ ] `Dockerfile` at repo root
- [ ] `.env.staging` — top-level key **must** equal the repo name:
  ```yaml
  your-app-name:
    env:
      - PORT:3000
      - DB_HOST:...
  ```
- [ ] `.env.prod` — same structure, production values
- [ ] `.github/workflows/release-staging.yml` added (use `${{ github.event.repository.name }}` for `repo_name` — never hardcode it)
- [ ] `GITOPS_TOKEN` secret set in repo settings

### AWS

- [ ] Secrets seeded in SSM as `SecureString`:
  - `/platform/platform-staging-eks/your-app-name/secrets/{KEY}`
  - `/platform/platform-production-eks/your-app-name/secrets/{KEY}`

### gitops-manifests (PR)

- [ ] Folder: `clusters/platform-staging-eks/apps/your-app-name/`
- [ ] Values file: `values_your-app-name.yaml`
  - `nameOverride: "your-app-name"`
  - `repository_name: your-app-name`
  - Chart version: `0.5.0`
- [ ] `helmfile.yaml.gotmpl` — `paramStorePath: "platform/platform-staging-eks/your-app-name"`
- [ ] Repeat folder + files for each production cluster

### Verify

- [ ] Run workflow → check SSM sync logs show `/platform/platform-staging-eks/your-app-name/env/...`
- [ ] ArgoCD Application syncs healthy
- [ ] Pod up, health endpoint responds

---

## Multi-Component — `your-service-name`

One Dockerfile per component subfolder. Component name must be **identical** in all 5 places below.

### The Component Name Contract

| Where | Must equal |
|---|---|
| Subfolder in repo | `auth-token-service/` |
| Key in `.env.staging` | `auth-token-service:` |
| Entry in `$components` list (helmfile) | `"auth-token-service"` |
| Values filename in gitops-manifests | `values_auth-token-service.yaml` |
| `nameOverride` in that values file | `"auth-token-service"` |

### App Repo

- [ ] Each component has a subfolder with a `Dockerfile`
- [ ] `.env.staging` — one block per component, keys matching subfolder names:
  ```yaml
  auth-token-service:
    env:
      - REDIS_HOST:...
  user-api:
    env:
      - PGHOST:...
  ```
- [ ] `.env.prod` — same structure, all components present
- [ ] `.github/workflows/release-staging.yml` added (use `${{ github.event.repository.name }}` for `repo_name`)
- [ ] `GITOPS_TOKEN` secret set in repo settings

### AWS

- [ ] Secrets seeded per component:
  - `/platform/platform-staging-eks/your-service-name/{component}/secrets/{KEY}`

### gitops-manifests (PR)

- [ ] Folder: `clusters/platform-staging-eks/apps/your-service-name/`
- [ ] One values file per component: `values_{component}.yaml`
  - `nameOverride: "{component}"` (component name, not repo name)
  - `repository_name: your-service-name` (always the repo name)
  - Chart version: `0.4.0`
- [ ] `helmfile.yaml.gotmpl`:
  - `$components` list contains every component name (must match subfolder names)
  - `paramStorePath: "platform/platform-staging-eks/your-service-name"`
- [ ] Repeat for each production cluster

### Verify

- [ ] Run workflow → SSM logs show per-component paths: `.../auth-token-service/env/...`
- [ ] gitops-update commits one atomic update across all changed `values_{component}.yaml` files
- [ ] All ArgoCD Applications sync healthy

---

> **ECR repositories** are created automatically by the `ecr-build-push` workflow on first run — no manual setup needed.

## Common Mistakes

| Mistake | Effect |
|---|---|
| `.env` top-level key ≠ repo name (single) | SSM writes to wrong path |
| `.env` key ≠ subfolder name (multi) | SSM writes to wrong component path |
| `values_` filename doesn't match component name | Helmfile can't load it; gitops update targets wrong file |
| Component missing from `$components` in helmfile | No env/secrets injected for that component |
| `repository_name` set to component name (multi) | ECR pull fails |
| Hardcoded `repo_name` in workflow | Typo → gitops update hits wrong app folder |
| Secrets in `.env` file | CI rejects the file |
| gitops-manifests merged before SSM secrets seeded | Pod crashes on startup |
