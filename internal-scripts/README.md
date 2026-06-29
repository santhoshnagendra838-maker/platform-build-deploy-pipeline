# upload_to_ssm.py

AWS SSM Parameter Store helper for pushing env/secrets from YAML and listing parameters by app/environment.

## What it does

- `push`: Upload parameters from YAML to SSM Parameter Store
- `list`: Fetch and display parameters from SSM Parameter Store

## Prerequisites

- Python 3.9+
- AWS credentials configured (`aws configure` or env vars)
- IAM permissions for SSM read/write

Install dependencies:

```bash
make install
```

## YAML formats supported

### 1) Multi-service YAML

```yaml
auth-service:
  env:
    LOG_LEVEL: info
    PORT: "8080"
  secrets:
    DB_PASSWORD: supersecret
billing-service:
  env:
    REGION: us-east-2
  secrets:
    API_TOKEN: token123
```

Paths written:

- `/platform/platform-{env}-eks/{app}/{service}/env/{KEY}`
- `/platform/platform-{env}-eks/{app}/{service}/secrets/{KEY}`

### 2) Root-level YAML (single service shape)

```yaml
env:
  LOG_LEVEL: info
  PORT: "8080"
secrets:
  DB_PASSWORD: supersecret
```

Paths written:

- `/platform/platform-{env}-eks/{app}/env/{KEY}`
- `/platform/platform-{env}-eks/{app}/secrets/{KEY}`

## Common commands

From this folder:

```bash
# Syntax compile check
make compile

# Validate YAML only (no AWS writes)
make validate FILE=env.yaml ENV=staging APP=myapp

# Preview what would be written
make dry-run FILE=env.yaml ENV=staging APP=myapp

# Push to SSM
make push FILE=env.yaml ENV=staging APP=myapp

# List parameters
make list ENV=staging APP=myapp

# List + HTML report
make list-html ENV=staging APP=myapp
```

## Direct script usage

```bash
python3 upload_to_ssm.py push -f env.yaml -e staging -a myapp --validate-only
python3 upload_to_ssm.py push -f env.yaml -e staging -a myapp --dry-run
python3 upload_to_ssm.py push -f env.yaml -e staging -a myapp
python3 upload_to_ssm.py list -e staging -a myapp
python3 upload_to_ssm.py list -e staging -a myapp --html
python3 upload_to_ssm.py list -e staging -a myapp --html --show-secrets
```

## Notes

- `-a/--app` is required for both `push` and `list`.
- Use `--show-secrets` only when you explicitly need plaintext output.
- For production pushes, script prompts for confirmation unless `--yes` is provided.
