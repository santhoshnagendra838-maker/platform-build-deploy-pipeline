#!/usr/bin/env python3
"""
AWS SSM Parameter Store Onboarding Tool
----------------------------------------
Two commands:

  push  — Upload env vars / secrets from a YAML file into SSM
  list  — Fetch & display all parameters for an app/env in one consolidated view

Path structure (always):
  env vars : /platform/platform-{env}-eks/{app}/{service}/env/{KEY}      (String)
  secrets  : /platform/platform-{env}-eks/{app}/{service}/secrets/{KEY}  (SecureString)

For single-service YAML (root-level or named), paths are:
  env vars : /platform/platform-{env}-eks/{app}/env/{KEY}                (String)
  secrets  : /platform/platform-{env}-eks/{app}/secrets/{KEY}            (SecureString)

Quick start:
  pip install pyyaml boto3

    What this tool expects:
    - You always pass app with -a/--app.
    - For push, YAML supports three shapes:
            1) Root-level env/secrets (single-service at top)
            2) Named single-service (app as wrapper with direct env/secrets)
            3) Multi-service container (app wrapper with service subkeys)

    Root-level YAML example (env.yaml):
        env:
            LOG_LEVEL: info
            PORT: "8080"
        secrets:
            DB_PASSWORD: supersecret

    Named single-service YAML example (env.yaml):
        waste-management-api:
            env:
                LOG_LEVEL: info
                PORT: "8080"
            secrets:
                DB_PASSWORD: supersecret

    Multi-service YAML example (env.yaml):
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

    Push examples:
    - Validate only:
            python upload_to_ssm.py push -f env.yaml -e staging -a myapp --validate-only
    - Preview without writing to SSM:
            python upload_to_ssm.py push -f env.yaml -e staging -a myapp --dry-run
        - Push any of the three YAML formats:
            python upload_to_ssm.py push -f env.yaml -e staging -a myapp

    List examples:
    - List all parameters for app/env:
            python upload_to_ssm.py list -e staging -a myapp
    - Filter to one service component:
            python upload_to_ssm.py list -e staging -a myapp --service api
    - Generate HTML report:
            python upload_to_ssm.py list -e staging -a myapp --html
    - Generate HTML report with real secret values:
            python upload_to_ssm.py list -e staging -a myapp --html --show-secrets
"""

import argparse
import re
import sys
import os
import json
import datetime
from typing import Dict, List, Optional, Tuple

try:
    import yaml
except ImportError:
    print("ERROR: pyyaml is not installed. Run: pip install pyyaml boto3")
    sys.exit(1)


# ──────────────────────────────────────────────────────────────
# Terminal colours
# ──────────────────────────────────────────────────────────────
class C:
    GREEN   = "\033[92m"
    YELLOW  = "\033[93m"
    RED     = "\033[91m"
    BLUE    = "\033[94m"
    CYAN    = "\033[96m"
    BOLD    = "\033[1m"
    DIM     = "\033[2m"
    RESET   = "\033[0m"

    @staticmethod
    def disable():
        for attr in ("GREEN","YELLOW","RED","BLUE","CYAN","BOLD","DIM","RESET"):
            setattr(C, attr, "")


def hr(char="─", width=64):  print(C.DIM + char * width + C.RESET)
def header(t):
    print(); hr("═"); print(f"{C.BOLD}{C.BLUE}  {t}{C.RESET}"); hr("═"); print()
def ok(m):   print(f"{C.GREEN}  ✓ {m}{C.RESET}")
def warn(m): print(f"{C.YELLOW}  ⚠ {m}{C.RESET}")
def err(m):  print(f"{C.RED}  ✗ {m}{C.RESET}")
def info(m): print(f"{C.CYAN}  ℹ {m}{C.RESET}")


# ──────────────────────────────────────────────────────────────
# Shared helpers
# ──────────────────────────────────────────────────────────────
VALID_KEY_RE  = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
VALID_NAME_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]*$')


def _require_boto3():
    try:
        import boto3
        return boto3
    except ImportError:
        err("boto3 is not installed. Run: pip install boto3")
        sys.exit(1)


def _ssm_client(region: str):
    boto3 = _require_boto3()
    try:
        return boto3.client("ssm", region_name=region)
    except Exception as exc:
        err(f"Failed to create SSM client: {exc}")
        sys.exit(1)


def _mask(v: str) -> str:
    if len(v) <= 6:
        return "****"
    return v[:3] + "****" + v[-2:]


# ──────────────────────────────────────────────────────────────
# PUSH — validation & upload
# ──────────────────────────────────────────────────────────────

def parse_kv(entry: str) -> Tuple[bool, str, str]:
    if not isinstance(entry, str):
        return False, "", f"Entry must be a string, got {type(entry).__name__}: {entry!r}"
    if "=" not in entry:
        return False, "", f"Missing '=' in entry: {entry!r}"
    key, _, value = entry.partition("=")
    if not key:
        return False, "", f"Empty key in entry: {entry!r}"
    if not VALID_KEY_RE.match(key):
        return False, "", (
            f"Invalid key {key!r} — must start with letter/underscore, "
            f"contain only letters/digits/underscores"
        )
    return True, key, value


def normalize_yaml_structure(data) -> Tuple[dict, bool]:
    """
    Support three YAML shapes for push:
    1) Root-level single-service:
         env: {...}
         secrets: {...}
    2) Named single-service (app as wrapper with direct env/secrets):
         waste-management-api:
           env: {...}
           secrets: {...}
    3) Multi-service container (app with service subkeys):
         waste-management-api:
           service_1:
             env: {...}
             secrets: {...}
           service_2:
             env: {...}
             secrets: {...}

    Returns a normalized multi-service mapping and whether single-service root-level mode was used.
    """
    if isinstance(data, dict):
        keys = set(data.keys())
        
        # Shape 1: Root-level env/secrets (single-service at root)
        if keys and keys.issubset({"env", "secrets"}):
            return {"root": data}, True
        
        # Check for single outer wrapper (could be shape 2 or 3)
        if len(keys) == 1:
            outer_key = list(keys)[0]
            outer_val = data[outer_key]
            if isinstance(outer_val, dict) and outer_val:
                outer_val_keys = set(outer_val.keys())
                
                # Shape 2: Named single-service (outer value has only env/secrets keys)
                if outer_val_keys.issubset({"env", "secrets"}):
                    return {outer_key: outer_val}, True
                
                # Shape 3: Multi-service container (each value is dict with env/secrets)
                is_multi_service = all(
                    isinstance(v, dict) and any(k in v for k in ["env", "secrets"])
                    for v in outer_val.values()
                )
                if is_multi_service:
                    return outer_val, False
    
    return data, False


def validate_yaml(data) -> List[str]:
    errors: List[str] = []
    if not isinstance(data, dict):
        return ["Root element must be a YAML mapping of service components"]
    if not data:
        return ["File contains no service components"]

    for svc, sd in data.items():
        svc = str(svc); pfx = f"[{svc}]"
        if not VALID_NAME_RE.match(svc):
            errors.append(f"{pfx} Invalid name — letters, digits, hyphens, underscores only")
        if sd is None:
            errors.append(f"{pfx} Empty (null) section"); continue
        if not isinstance(sd, dict):
            errors.append(f"{pfx} Must be a mapping with 'env' and/or 'secrets'"); continue
        extra = set(sd) - {"env", "secrets"}
        if extra:
            errors.append(f"{pfx} Unexpected keys: {sorted(extra)}")
        if "env" not in sd and "secrets" not in sd:
            errors.append(f"{pfx} Must have at least one of 'env' or 'secrets'"); continue
        for section in ("env", "secrets"):
            entries = sd.get(section)
            if entries is None:
                continue

            # Supported formats:
            # 1) list of KEY=VALUE strings
            # 2) mapping of KEY: VALUE
            if isinstance(entries, dict):
                seen: set = set()
                for key in entries.keys():
                    if not isinstance(key, str) or not VALID_KEY_RE.match(key):
                        errors.append(
                            f"{pfx}[{section}] Invalid key {key!r} — must start with letter/underscore, "
                            f"contain only letters/digits/underscores"
                        )
                        continue
                    if key in seen:
                        errors.append(f"{pfx}[{section}] Duplicate key: {key!r}")
                    seen.add(key)
                continue

            if not isinstance(entries, list):
                errors.append(f"{pfx}[{section}] Must be either a mapping (KEY: VALUE) or list of KEY=VALUE strings")
                continue

            seen: set = set()
            for entry in entries:
                flag, key, msg = parse_kv(entry)
                if not flag:
                    errors.append(f"{pfx}[{section}] {msg}")
                else:
                    if key in seen:
                        errors.append(f"{pfx}[{section}] Duplicate key: {key!r}")
                    seen.add(key)
    return errors


def build_params(data: dict, env: str, app: str, root_level: bool = False) -> List[Dict]:
    out = []
    base = f"/platform/platform-{env}-eks/{app}"
    for svc, sd in data.items():
        if not sd:
            continue
        for section in ("env", "secrets"):
            entries = sd.get(section) or []

            if isinstance(entries, dict):
                for key, value in entries.items():
                    path = f"{base}/{section}/{key}" if root_level else f"{base}/{svc}/{section}/{key}"
                    out.append({
                        "path":    path,
                        "key":     key,
                        "value":   str(value),
                        "type":    "SecureString" if section == "secrets" else "String",
                        "service": "(root)" if root_level else svc,
                        "section": section,
                    })
                continue

            for entry in entries:
                flag, key, value = parse_kv(entry)
                if not flag:
                    continue
                path = f"{base}/{section}/{key}" if root_level else f"{base}/{svc}/{section}/{key}"
                out.append({
                    "path":    path,
                    "key":     key,
                    "value":   value,
                    "type":    "SecureString" if section == "secrets" else "String",
                    "service": "(root)" if root_level else svc,
                    "section": section,
                })
    return out


def print_preview(params: List[Dict], env: str, app: str):
    header(f"DRY RUN — {len(params)} parameters · nothing pushed")
    info(f"Environment : {C.BOLD}{env}{C.RESET}")
    info(f"Application : {C.BOLD}{app}{C.RESET}")
    info(f"Base path   : {C.BOLD}/platform/platform-{env}-eks/{app}{C.RESET}")
    print()
    by_svc: Dict[str, Dict] = {}
    for p in params:
        by_svc.setdefault(p["service"], {"env": [], "secrets": []})
        by_svc[p["service"]][p["section"]].append(p)
    for svc, sections in by_svc.items():
        print(f"  {C.BOLD}📦  {svc}{C.RESET}")
        if sections["env"]:
            print(f"    {C.GREEN}env  ({len(sections['env'])} vars){C.RESET}")
            for p in sections["env"]:
                v = p["value"][:60] + "…" if len(p["value"]) > 60 else p["value"]
                print(f"      {C.DIM}{p['path']}{C.RESET}\n        = {v}")
        if sections["secrets"]:
            print(f"    {C.RED}secrets  ({len(sections['secrets'])} vars)  [SecureString]{C.RESET}")
            for p in sections["secrets"]:
                print(f"      {C.DIM}{p['path']}{C.RESET}\n        = {_mask(p['value'])}")
        print()


def do_push(params: List[Dict], region: str, overwrite: bool) -> Tuple[int, int]:
    from botocore.exceptions import ClientError  # type: ignore
    ssm = _ssm_client(region)
    ok_n = fail_n = 0
    for p in params:
        try:
            ssm.put_parameter(Name=p["path"], Value=p["value"],
                              Type=p["type"], Overwrite=overwrite, Tier="Standard")
            ok(p["path"]); ok_n += 1
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            msg  = exc.response["Error"]["Message"]
            err(f"{p['path']}\n    [{code}] {msg}"); fail_n += 1
        except Exception as exc:
            err(f"{p['path']}\n    {exc}"); fail_n += 1
    return ok_n, fail_n


# ──────────────────────────────────────────────────────────────
# LIST — fetch from SSM and display
# ──────────────────────────────────────────────────────────────

def fetch_from_ssm(env: str, app: str, region: str,
                   service_filter: Optional[str] = None,
                   show_secrets: bool = False) -> List[Dict]:
    """
    Pull all parameters under /platform/platform-{env}-eks/{app} and return structured list.
    Path segments: /platform / platform-{env}-eks / {app} / {service} / {section} / {key}
    """
    from botocore.exceptions import ClientError  # type: ignore
    ssm   = _ssm_client(region)
    base  = f"/platform/platform-{env}-eks/{app}"
    items = []

    paginator = ssm.get_paginator("get_parameters_by_path")
    pages = paginator.paginate(
        Path=base,
        Recursive=True,
        WithDecryption=show_secrets,
        PaginationConfig={"PageSize": 10},
    )

    try:
        for page in pages:
            for p in page["Parameters"]:
                name = p["Name"]
                # strip base prefix and leading slash → service/section/key
                tail = name[len(base):].lstrip("/")
                parts = tail.split("/")
                if len(parts) == 2:
                    section, key = parts
                    svc = "(root)"
                    if service_filter and svc != service_filter:
                        continue
                    items.append({
                        "path":     name,
                        "service":  svc,
                        "section":  section,
                        "key":      key,
                        "value":    p["Value"],
                        "type":     p["Type"],
                        "version":  p.get("Version", "-"),
                        "last_modified": str(p.get("LastModifiedDate", ""))[:19],
                    })
                    continue
                if len(parts) != 3:
                    # unexpected path shape — include as-is
                    items.append({
                        "path": name, "service": "(unknown)",
                        "section": "(unknown)", "key": tail,
                        "value": p["Value"], "type": p["Type"],
                        "version": p.get("Version", "-"),
                        "last_modified": str(p.get("LastModifiedDate", "")),
                    })
                    continue
                svc, section, key = parts
                if service_filter and svc != service_filter:
                    continue
                items.append({
                    "path":     name,
                    "service":  svc,
                    "section":  section,
                    "key":      key,
                    "value":    p["Value"],
                    "type":     p["Type"],
                    "version":  p.get("Version", "-"),
                    "last_modified": str(p.get("LastModifiedDate", ""))[:19],
                })
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "AccessDeniedException":
            err("Access denied — check your AWS IAM permissions for ssm:GetParametersByPath")
        else:
            err(f"AWS error [{code}]: {exc.response['Error']['Message']}")
        sys.exit(1)

    return items


def print_list(items: List[Dict], env: str, app: str, show_secrets: bool):
    """Print consolidated terminal view grouped by service → section."""
    if not items:
        warn("No parameters found under this path. Has anything been pushed yet?")
        return

    header(f"Parameter Store — {env} / {app}  ({len(items)} parameters)")
    info(f"Base path : {C.BOLD}/platform/platform-{env}-eks/{app}{C.RESET}")
    if not show_secrets:
        info("Secret values are masked. Use --show-secrets to reveal them.")
    print()

    # Group by service → section
    by_svc: Dict[str, Dict[str, List]] = {}
    for p in items:
        by_svc.setdefault(p["service"], {"env": [], "secrets": []})
        sect = p["section"] if p["section"] in ("env", "secrets") else "env"
        by_svc[p["service"]][sect].append(p)

    col_w = 36  # key column width

    for svc in sorted(by_svc):
        sections = by_svc[svc]
        n_env = len(sections["env"])
        n_sec = len(sections["secrets"])
        print(f"  {C.BOLD}📦  {svc}{C.RESET}  "
              f"{C.DIM}({n_env} env · {n_sec} secrets){C.RESET}")
        hr("─", 62)

        if sections["env"]:
            print(f"  {C.GREEN}{C.BOLD}  ENV VARS{C.RESET}")
            print(f"  {C.DIM}  {'KEY':<{col_w}}  VALUE{C.RESET}")
            for p in sorted(sections["env"], key=lambda x: x["key"]):
                v = p["value"][:80] + "…" if len(p["value"]) > 80 else p["value"]
                print(f"     {p['key']:<{col_w}}  {v}")

        if sections["secrets"]:
            print(f"  {C.RED}{C.BOLD}  SECRETS  [SecureString]{C.RESET}")
            print(f"  {C.DIM}  {'KEY':<{col_w}}  VALUE{C.RESET}")
            for p in sorted(sections["secrets"], key=lambda x: x["key"]):
                display = p["value"] if show_secrets else _mask(p["value"])
                print(f"     {p['key']:<{col_w}}  {display}")
        print()


# ──────────────────────────────────────────────────────────────
# HTML report generator
# ──────────────────────────────────────────────────────────────

def generate_html(items: List[Dict], env: str, app: str, show_secrets: bool) -> str:
    by_svc: Dict[str, Dict[str, List]] = {}
    for p in items:
        by_svc.setdefault(p["service"], {"env": [], "secrets": []})
        sect = p["section"] if p["section"] in ("env", "secrets") else "env"
        by_svc[p["service"]][sect].append(p)

    total_env     = sum(len(v["env"])     for v in by_svc.values())
    total_secrets = sum(len(v["secrets"]) for v in by_svc.values())
    generated_at  = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def rows(params, is_secret):
        html = ""
        for p in sorted(params, key=lambda x: x["key"]):
            raw   = p["value"]
            disp  = raw if (not is_secret or show_secrets) else _mask(raw)
            # data-raw only populated when masking is active (for JS toggle)
            data  = f' data-raw="{raw}" data-masked="{_mask(raw)}"' if is_secret else ""
            cls   = "secret-val" if is_secret else ""
            ver   = p.get("version", "")
            lm    = p.get("last_modified", "")[:10]
            html += (
                f'<tr>'
                f'<td class="key-cell">{p["key"]}</td>'
                f'<td class="val-cell {cls}"{data}>{disp}</td>'
                f'<td class="meta-cell">v{ver}</td>'
                f'<td class="meta-cell">{lm}</td>'
                f'</tr>\n'
            )
        return html

    service_cards = ""
    for svc in sorted(by_svc):
        sections  = by_svc[svc]
        n_env     = len(sections["env"])
        n_secrets = len(sections["secrets"])

        env_table = ""
        if sections["env"]:
            env_table = f"""
            <div class="section-label env-label">ENV VARS <span class="badge">{n_env}</span></div>
            <table>
              <thead><tr>
                <th>Key</th><th>Value</th><th>Ver</th><th>Modified</th>
              </tr></thead>
              <tbody>
                {rows(sections["env"], False)}
              </tbody>
            </table>"""

        secret_table = ""
        if sections["secrets"]:
            toggle_btn = (
                '<button class="toggle-btn" onclick="toggleSecrets(this)">👁 Show</button>'
                if not show_secrets else
                '<button class="toggle-btn revealed" onclick="toggleSecrets(this)">🙈 Hide</button>'
            )
            secret_table = f"""
            <div class="section-label secret-label">
              SECRETS {toggle_btn}
              <span class="badge secret-badge">{n_secrets}</span>
            </div>
            <table>
              <thead><tr>
                <th>Key</th><th>Value</th><th>Ver</th><th>Modified</th>
              </tr></thead>
              <tbody>
                {rows(sections["secrets"], True)}
              </tbody>
            </table>"""

        service_cards += f"""
        <div class="service-card">
          <div class="service-header">
            <span class="service-name">📦 {svc}</span>
            <span class="service-meta">{n_env} env · {n_secrets} secrets</span>
          </div>
          <div class="service-body">
            {env_table}
            {secret_table}
          </div>
        </div>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>SSM Params — {app} / {env}</title>
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace;
      background: #0f1117; color: #e2e8f0; min-height: 100vh;
    }}
    /* ── header ── */
    .top-bar {{
      background: linear-gradient(135deg, #1a1f2e 0%, #0d1117 100%);
      border-bottom: 1px solid #2d3748; padding: 20px 32px;
      display: flex; align-items: center; justify-content: space-between;
    }}
    .top-bar h1 {{ font-size: 1.3rem; color: #63b3ed; letter-spacing: .02em; }}
    .top-bar h1 span {{ color: #f6ad55; }}
    .top-bar .meta {{ font-size: .78rem; color: #718096; }}

    /* ── stat chips ── */
    .stats {{ display: flex; gap: 12px; padding: 20px 32px 4px; flex-wrap: wrap; }}
    .stat-chip {{
      background: #1a202c; border: 1px solid #2d3748; border-radius: 8px;
      padding: 10px 18px; font-size: .82rem; color: #a0aec0;
    }}
    .stat-chip strong {{ color: #e2e8f0; font-size: 1.1rem; margin-right: 4px; }}

    /* ── search ── */
    .search-bar {{ padding: 16px 32px; }}
    .search-bar input {{
      width: 100%; max-width: 480px; background: #1a202c;
      border: 1px solid #2d3748; border-radius: 8px; padding: 9px 14px;
      color: #e2e8f0; font-size: .9rem; outline: none;
    }}
    .search-bar input:focus {{ border-color: #4299e1; }}

    /* ── grid ── */
    .grid {{ display: grid; gap: 20px; padding: 8px 32px 40px;
             grid-template-columns: repeat(auto-fill, minmax(700px, 1fr)); }}

    /* ── service card ── */
    .service-card {{
      background: #1a202c; border: 1px solid #2d3748; border-radius: 12px;
      overflow: hidden;
    }}
    .service-header {{
      display: flex; align-items: center; justify-content: space-between;
      padding: 14px 20px; background: #171d2b; border-bottom: 1px solid #2d3748;
    }}
    .service-name {{ font-weight: 700; font-size: 1rem; color: #63b3ed; }}
    .service-meta  {{ font-size: .75rem; color: #718096; }}
    .service-body  {{ padding: 16px 20px; }}

    /* ── section labels ── */
    .section-label {{
      font-size: .7rem; font-weight: 700; letter-spacing: .08em;
      text-transform: uppercase; margin: 8px 0 6px;
      display: flex; align-items: center; gap: 8px;
    }}
    .env-label    {{ color: #68d391; }}
    .secret-label {{ color: #fc8181; }}

    /* ── table ── */
    table {{ width: 100%; border-collapse: collapse; font-size: .82rem; margin-bottom: 14px; }}
    thead tr {{ background: #111827; }}
    th {{ text-align: left; padding: 7px 10px; color: #718096;
          font-weight: 600; font-size: .72rem; letter-spacing: .06em;
          text-transform: uppercase; border-bottom: 1px solid #2d3748; }}
    td {{ padding: 6px 10px; border-bottom: 1px solid #1e2737; vertical-align: top; }}
    tr:last-child td {{ border-bottom: none; }}
    tr:hover td {{ background: #1e2737; }}
    .key-cell  {{ color: #e2e8f0; font-family: monospace; white-space: nowrap; min-width: 200px; }}
    .val-cell  {{ color: #a0aec0; font-family: monospace; word-break: break-all; }}
    .meta-cell {{ color: #4a5568; font-size: .72rem; white-space: nowrap; }}

    /* ── secret masking ── */
    .secret-val {{ color: #fc8181; font-family: monospace; }}

    /* ── badges ── */
    .badge        {{ background: #2d3748; color: #a0aec0; border-radius: 4px;
                    padding: 1px 6px; font-size: .7rem; }}
    .secret-badge {{ background: #2d1515; color: #fc8181; }}

    /* ── toggle button ── */
    .toggle-btn {{
      background: #2d1515; color: #fc8181; border: 1px solid #742a2a;
      border-radius: 4px; padding: 1px 8px; font-size: .68rem; cursor: pointer;
    }}
    .toggle-btn.revealed {{ background: #1a202c; color: #68d391; border-color: #276749; }}
    .toggle-btn:hover {{ opacity: .85; }}

    /* ── filter hidden ── */
    .hidden {{ display: none !important; }}
  </style>
</head>
<body>

<div class="top-bar">
  <h1>SSM Parameter Store &nbsp;·&nbsp; <span>{app}</span> / {env}</h1>
  <div class="meta">Generated {generated_at} &nbsp;·&nbsp; {len(items)} total parameters</div>
</div>

<div class="stats">
  <div class="stat-chip"><strong>{len(by_svc)}</strong> services</div>
  <div class="stat-chip"><strong>{total_env}</strong> env vars</div>
  <div class="stat-chip"><strong>{total_secrets}</strong> secrets</div>
  <div class="stat-chip"><strong>/platform/platform-{env}-eks/{app}</strong></div>
</div>

<div class="search-bar">
  <input type="text" id="search" placeholder="Filter by key or value…" oninput="filterCards()">
</div>

<div class="grid" id="grid">
  {service_cards}
</div>

<script>
function toggleSecrets(btn) {{
  const card = btn.closest('.service-card');
  const cells = card.querySelectorAll('.secret-val');
  const revealing = btn.classList.contains('revealed');
  cells.forEach(cell => {{
    cell.textContent = revealing ? cell.dataset.masked : cell.dataset.raw;
  }});
  if (revealing) {{
    btn.classList.remove('revealed');
    btn.textContent = '👁 Show';
  }} else {{
    btn.classList.add('revealed');
    btn.textContent = '🙈 Hide';
  }}
}}

function filterCards() {{
  const q = document.getElementById('search').value.toLowerCase();
  document.querySelectorAll('tr[role], tbody tr').forEach(row => {{
    if (!row.querySelector('td')) return;
    row.classList.toggle('hidden', q && !row.textContent.toLowerCase().includes(q));
  }});
  // hide whole cards when all their rows are hidden
  document.querySelectorAll('.service-card').forEach(card => {{
    const rows = card.querySelectorAll('tbody tr');
    const allHidden = [...rows].every(r => r.classList.contains('hidden'));
    card.classList.toggle('hidden', q.length > 0 && allHidden);
  }});
}}
</script>
</body>
</html>"""


# ──────────────────────────────────────────────────────────────
# CLI — subcommands
# ──────────────────────────────────────────────────────────────

def cmd_push(args):
    if args.no_color: C.disable()

    if not VALID_NAME_RE.match(args.env):
        err(f"Invalid environment name: {args.env!r}"); sys.exit(1)
    if not VALID_NAME_RE.match(args.app):
        err(f"Invalid app name: {args.app!r}"); sys.exit(1)

    header("AWS SSM Parameter Store · Push")
    info(f"Loading file: {args.file}")

    try:
        with open(args.file, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
    except FileNotFoundError:
        err(f"File not found: {args.file}"); sys.exit(1)
    except yaml.YAMLError as exc:
        err(f"Invalid YAML: {exc}"); sys.exit(1)

    normalized, used_root_level = normalize_yaml_structure(raw)

    errors = validate_yaml(normalized)
    if errors:
        print(f"\n{C.RED}{C.BOLD}  Validation failed — {len(errors)} error(s):{C.RESET}")
        for e in errors: err(e)
        print(); sys.exit(1)

    ok(f"File valid — {len(normalized)} service component(s): {', '.join(normalized.keys())}")
    if used_root_level:
        fmt = "root-level (env/secrets at top)" if "root" in normalized else "named single-service"
        info(f"Detected {fmt} format; writing paths without service segment")

    if args.validate_only:
        print(); ok("Validation passed. Nothing pushed (--validate-only)."); sys.exit(0)

    params = build_params(normalized, args.env, args.app, root_level=used_root_level)
    if not params:
        warn("No parameters found. Nothing to push."); sys.exit(0)

    n_env = sum(1 for p in params if p["section"] == "env")
    n_sec = sum(1 for p in params if p["section"] == "secrets")
    info(f"Total : {len(params)} parameters  ({n_env} env vars, {n_sec} secrets)")

    if args.dry_run:
        print_preview(params, args.env, args.app)
        info("Dry run complete. Remove --dry-run to push."); sys.exit(0)

    if args.env == "production" and not args.yes:
        print()
        print(f"{C.RED}{C.BOLD}  ⚠  WARNING — pushing {len(params)} parameter(s) to PRODUCTION{C.RESET}")
        print(f"  Base path: {C.BOLD}/platform/platform-production-eks/{args.app}{C.RESET}")
        print()
        if input("  Type 'yes' to confirm: ").strip().lower() != "yes":
            info("Aborted."); sys.exit(0)

    header(f"Pushing {len(params)} parameter(s) → {args.env} / {args.region}")
    ok_n, fail_n = do_push(params, args.region, not args.no_overwrite)

    print(); hr()
    print(f"  {C.BOLD}Summary{C.RESET}")
    ok(f"{ok_n} pushed successfully")
    if fail_n: err(f"{fail_n} failed")
    hr(); print()
    sys.exit(1 if fail_n else 0)


def cmd_list(args):
    if args.no_color: C.disable()

    if not VALID_NAME_RE.match(args.env):
        err(f"Invalid environment name: {args.env!r}"); sys.exit(1)
    if not VALID_NAME_RE.match(args.app):
        err(f"Invalid app name: {args.app!r}"); sys.exit(1)

    header(f"AWS SSM Parameter Store · List — {args.env} / {args.app}")
    info(f"Fetching from region: {args.region}")
    if args.service:
        info(f"Filtering to service: {args.service}")
    print()

    items = fetch_from_ssm(args.env, args.app, args.region,
                           service_filter=args.service,
                           show_secrets=args.show_secrets)

    if not items:
        warn("No parameters found. Has anything been pushed yet?")
        sys.exit(0)

    # ── terminal output ──────────────────────────────────────
    print_list(items, args.env, args.app, args.show_secrets)

    # ── HTML report ──────────────────────────────────────────
    if args.html is not None:
        suffix  = f"-{args.service}" if args.service else ""
        outfile = args.html if (isinstance(args.html, str) and args.html != "__auto__") \
                  else f"ssm-{args.env}-{args.app}{suffix}.html"
        html = generate_html(items, args.env, args.app, args.show_secrets)
        with open(outfile, "w", encoding="utf-8") as fh:
            fh.write(html)
        print()
        ok(f"HTML report saved: {outfile}")
        info("Open it in your browser for a fully searchable, interactive view.")


# ──────────────────────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="upload_to_ssm",
        description="AWS SSM Parameter Store onboarding tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--no-color", action="store_true", help="Disable colours")

    sub = parser.add_subparsers(dest="command", required=True)

    # ── push ────────────────────────────────────────────────
    p_push = sub.add_parser("push", help="Upload parameters from a YAML file",
                             formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog="""
Examples:
  python upload_to_ssm.py push -f env.yaml -e staging    -a myapp --validate-only
  python upload_to_ssm.py push -f env.yaml -e staging    -a myapp --dry-run
  python upload_to_ssm.py push -f env.yaml -e staging    -a myapp
  python upload_to_ssm.py push -f env.yaml -e production -a myapp
  python upload_to_ssm.py push -f env.yaml -e staging    -a myapp --no-overwrite
""")
    p_push.add_argument("-f", "--file",    required=True, help="Path to YAML env file")
    p_push.add_argument("-e", "--env",     required=True, help="Environment (e.g. staging)")
    p_push.add_argument("-a", "--app",     required=True, help="Application name")
    p_push.add_argument("-r", "--region",  default="us-east-2", help="AWS region")
    p_push.add_argument("--dry-run",       action="store_true", help="Preview without pushing")
    p_push.add_argument("--validate-only", action="store_true", help="Validate YAML only")
    p_push.add_argument("--no-overwrite",  action="store_true", help="Skip existing params")
    p_push.add_argument("--yes",           action="store_true", help="Skip production prompt")
    p_push.add_argument("--no-color",      action="store_true", help="Disable colours")

    # ── list ────────────────────────────────────────────────
    p_list = sub.add_parser("list", help="Fetch & display all parameters consolidated",
                             formatter_class=argparse.RawDescriptionHelpFormatter,
                             epilog="""
Examples:
  # Show all services for this app/env
  python upload_to_ssm.py list -e staging -a myapp

  # Filter to a single service
  python upload_to_ssm.py list -e staging -a myapp --service auth-token-service

  # Generate an HTML report (opens nicely in any browser)
  python upload_to_ssm.py list -e staging -a myapp --html

  # HTML report with custom filename
  python upload_to_ssm.py list -e staging -a myapp --html my-report.html

  # Show actual secret values (use with care!)
  python upload_to_ssm.py list -e staging -a myapp --html --show-secrets
""")
    p_list.add_argument("-e", "--env",          required=True, help="Environment")
    p_list.add_argument("-a", "--app",          required=True, help="Application name")
    p_list.add_argument("-r", "--region",       default="us-east-2", help="AWS region")
    p_list.add_argument("-s", "--service",      default=None,
                        help="Filter to a single service component")
    p_list.add_argument("--html",               nargs="?", const="__auto__", metavar="FILE",
                        help="Generate HTML report (optional: specify output filename)")
    p_list.add_argument("--show-secrets",       action="store_true",
                        help="Decrypt and display actual secret values")
    p_list.add_argument("--no-color",           action="store_true", help="Disable colours")

    args = parser.parse_args()

    if args.command == "push":
        cmd_push(args)
    elif args.command == "list":
        cmd_list(args)


if __name__ == "__main__":
    main()
