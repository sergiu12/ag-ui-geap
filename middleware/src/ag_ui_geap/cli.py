"""Command-line interface for running and deploying `ag-ui-geap` middleware."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from ag_ui_geap import __version__

_STORE_EXTRAS: dict[str, str] = {
    "firestore": "firestore",
    "gcs": "gcs",
    "redis": "redis",
}

_IAM_SA_DOMAIN = ".iam.gserviceaccount.com"


def normalize_build_service_account(build_service_account: str, default_project: str) -> str:
    """Normalize `--build-service-account` to the resource name required by `gcloud run deploy`.

    Accepts either:
    - A full resource name: ``projects/<project>/serviceAccounts/<email>`` (optional leading ``/``),
    - A user-managed SA email: ``<name>@<sa-project>.iam.gserviceaccount.com`` (extracts
      ``<sa-project>`` from the domain so both same-project and cross-project build SAs work), or
    - Another bare SA email (e.g. ``<project-number>-compute@developer.gserviceaccount.com``),
      falling back to ``default_project`` as the resource project.
    """
    raw = build_service_account.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError(
            "--build-service-account must be a service account email or "
            "'projects/<project>/serviceAccounts/<email>'."
        )

    candidate = raw.lstrip("/")
    if candidate.startswith("projects/"):
        parts = candidate.split("/")
        if (
            len(parts) != 4
            or parts[0] != "projects"
            or not parts[1]
            or parts[2] != "serviceAccounts"
            or "@" not in parts[3]
            or parts[3].startswith("@")
            or parts[3].endswith("@")
        ):
            raise ValueError(
                f"Invalid --build-service-account resource name '{build_service_account}'; "
                "expected 'projects/<project>/serviceAccounts/<email>'."
            )
        return candidate

    if "@" not in raw or "/" in raw:
        raise ValueError(
            f"Invalid --build-service-account '{build_service_account}'; "
            "expected a service account email or 'projects/<project>/serviceAccounts/<email>'."
        )

    local_part, domain = raw.split("@", 1)
    if not local_part or not domain or "@" in domain:
        raise ValueError(
            f"Invalid --build-service-account email '{build_service_account}'; "
            "expected '<name>@<domain>'."
        )

    if ":" in local_part:
        raise ValueError(
            f"Invalid --build-service-account '{build_service_account}'; "
            "omit any IAM member prefix (such as 'serviceAccount:') and pass either "
            "the email or 'projects/<project>/serviceAccounts/<email>'."
        )

    if domain.lower().endswith(_IAM_SA_DOMAIN):
        sa_project = domain[: -len(_IAM_SA_DOMAIN)]
        if not sa_project or "." in sa_project:
            raise ValueError(
                f"Cannot infer project ID from '--build-service-account={build_service_account}'; "
                "pass the full resource name 'projects/<project>/serviceAccounts/<email>'."
            )
        return f"projects/{sa_project}/serviceAccounts/{raw}"

    project = default_project.strip()
    if not project:
        raise ValueError(
            "--project is required to resolve a non-.iam.gserviceaccount.com "
            "--build-service-account email."
        )
    return f"projects/{project}/serviceAccounts/{raw}"


def resolve_package_spec(session_store: str, package_spec: str | None = None) -> str:
    """Resolve the pip requirement installed in the generated Cloud Run Dockerfile."""
    if package_spec:
        return package_spec
    extra = _STORE_EXTRAS.get(session_store)
    if extra:
        return f"ag-ui-geap[{extra}]=={__version__}"
    return f"ag-ui-geap=={__version__}"


def render_dockerfile(package_spec: str, python_image: str = "python:3.12-slim") -> str:
    """Render a minimal Cloud Run Dockerfile that installs and runs `ag-ui-geap`."""
    return (
        f"FROM {python_image}\n\n"
        "WORKDIR /app\n\n"
        f'RUN pip install --no-cache-dir "{package_spec}"\n\n'
        "ENV PORT=8080\n"
        "EXPOSE 8080\n\n"
        'CMD ["sh", "-c", "ag-ui-geap serve --host 0.0.0.0 --port ${PORT}"]\n'
    )


def build_middleware_env(args: argparse.Namespace) -> dict[str, str]:
    """Build the `AG_UI_GEAP_*` environment map for Cloud Run deployment."""
    env: dict[str, str] = {
        "AG_UI_GEAP_MODE": args.mode,
        "AG_UI_GEAP_SESSION_STORE": args.session_store,
    }
    if args.mode == "geap":
        if not args.resource_name:
            raise ValueError("--resource-name is required when --mode=geap.")
        env["AG_UI_GEAP_RESOURCE_NAME"] = args.resource_name
    elif args.resource_name:
        env["AG_UI_GEAP_RESOURCE_NAME"] = args.resource_name

    if args.session_store == "firestore":
        env["AG_UI_GEAP_SESSION_FIRESTORE_PROJECT"] = args.firestore_project or args.project
        env["AG_UI_GEAP_SESSION_FIRESTORE_DATABASE"] = args.firestore_database
        env["AG_UI_GEAP_SESSION_FIRESTORE_COLLECTION"] = args.firestore_collection
    elif args.session_store == "gcs":
        if not args.gcs_bucket:
            raise ValueError("--gcs-bucket is required when --session-store=gcs.")
        env["AG_UI_GEAP_SESSION_GCS_BUCKET"] = args.gcs_bucket
        env["AG_UI_GEAP_SESSION_GCS_PREFIX"] = args.gcs_prefix
    elif args.session_store == "redis":
        if not args.redis_url:
            raise ValueError("--redis-url is required when --session-store=redis.")
        env["AG_UI_GEAP_SESSION_REDIS_URL"] = args.redis_url
    elif args.session_store == "stateless" and args.stateless_secret:
        env["AG_UI_GEAP_SESSION_STATELESS_SECRET"] = args.stateless_secret

    for item in args.env or []:
        if "=" not in item:
            raise ValueError(f"Invalid --env entry '{item}'; expected KEY=VALUE.")
        key, value = item.split("=", 1)
        if not key.strip():
            raise ValueError(f"Invalid --env entry '{item}'; empty key.")
        env[key.strip()] = value

    return env


def _format_gcloud_env_vars(env_vars: dict[str, str]) -> str:
    """Format `gcloud --set-env-vars`, switching to a custom delimiter if any value has commas."""
    pairs = [f"{k}={v}" for k, v in env_vars.items()]
    if not any("," in pair for pair in pairs):
        return ",".join(pairs)
    for delim in ("@", "|", ";", ":", "~"):
        if not any(delim in pair for pair in pairs):
            return f"^{delim}^{delim.join(pairs)}"
    raise ValueError(
        "Cannot encode --env values for gcloud --set-env-vars because they contain all "
        "supported delimiter characters (',', '@', '|', ';', ':', '~')."
    )


def build_deploy_command(
    args: argparse.Namespace,
    source_dir: Path,
    env_vars: dict[str, str],
) -> list[str]:
    """Build the `gcloud run deploy` command list."""
    env_arg = _format_gcloud_env_vars(env_vars)
    cmd = [
        "gcloud",
        "run",
        "deploy",
        args.service,
        f"--project={args.project}",
        f"--region={args.region}",
        f"--source={source_dir}",
        "--allow-unauthenticated" if args.allow_unauthenticated else "--no-allow-unauthenticated",
        f"--set-env-vars={env_arg}",
        "--quiet",
    ]
    if args.service_account:
        cmd.append(f"--service-account={args.service_account}")
    if args.build_service_account:
        normalized_build_sa = normalize_build_service_account(
            args.build_service_account,
            default_project=args.project,
        )
        cmd.append(f"--build-service-account={normalized_build_sa}")
    return cmd


def _cmd_serve(args: argparse.Namespace) -> int:
    if args.mode:
        os.environ["AG_UI_GEAP_MODE"] = args.mode
    if args.resource_name:
        os.environ["AG_UI_GEAP_RESOURCE_NAME"] = args.resource_name
    if args.session_store:
        os.environ["AG_UI_GEAP_SESSION_STORE"] = args.session_store

    port = args.port if args.port is not None else int(os.environ.get("PORT", "8080"))
    uvicorn.run(
        "ag_ui_geap.app:create_app",
        factory=True,
        host=args.host,
        port=port,
        reload=args.reload,
    )
    return 0


def _cmd_deploy(args: argparse.Namespace) -> int:
    env_vars = build_middleware_env(args)
    package_spec = resolve_package_spec(args.session_store, args.package_spec)
    dockerfile_text = render_dockerfile(package_spec, python_image=args.python_image)

    if args.dry_run:
        fake_source = Path("<temp-build-dir>")
        deploy_cmd = build_deploy_command(args, fake_source, env_vars)
        print("# Generated Dockerfile:")
        print(dockerfile_text.rstrip())
        print("\n# Command:")
        print(" ".join(deploy_cmd))
        if args.invoker_sa:
            invoker_cmd = [
                "gcloud",
                "run",
                "services",
                "add-iam-policy-binding",
                args.service,
                f"--project={args.project}",
                f"--region={args.region}",
                f"--member=serviceAccount:{args.invoker_sa}",
                "--role=roles/run.invoker",
                "--quiet",
            ]
            print(" ".join(invoker_cmd))
        return 0

    if shutil.which("gcloud") is None:
        raise RuntimeError(
            "`gcloud` CLI was not found on PATH. Install Google Cloud SDK to deploy."
        )

    with tempfile.TemporaryDirectory(prefix="ag-ui-geap-deploy-") as tmp:
        source_dir = Path(tmp)
        (source_dir / "Dockerfile").write_text(dockerfile_text, encoding="utf-8")
        deploy_cmd = build_deploy_command(args, source_dir, env_vars)
        subprocess.run(deploy_cmd, check=True)

    if args.invoker_sa:
        subprocess.run(
            [
                "gcloud",
                "run",
                "services",
                "add-iam-policy-binding",
                args.service,
                f"--project={args.project}",
                f"--region={args.region}",
                f"--member=serviceAccount:{args.invoker_sa}",
                "--role=roles/run.invoker",
                "--quiet",
            ],
            check=True,
        )

    url_proc = subprocess.run(
        [
            "gcloud",
            "run",
            "services",
            "describe",
            args.service,
            f"--project={args.project}",
            f"--region={args.region}",
            "--format=value(status.url)",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    service_url = url_proc.stdout.strip()
    if service_url:
        print(f"Deployed {args.service}: {service_url}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level `ag-ui-geap` CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="ag-ui-geap",
        description=(
            "Run or deploy the ag-ui-geap AG-UI middleware for Google Cloud "
            "Gemini Platform Agent Runtime."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_p = subparsers.add_parser(
        "serve",
        help="Run the AG-UI middleware locally with uvicorn.",
    )
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port (default: $PORT or 8080).",
    )
    serve_p.add_argument(
        "--mode",
        choices=["geap", "mock"],
        default=None,
        help="Runtime mode override (AG_UI_GEAP_MODE).",
    )
    serve_p.add_argument(
        "--resource-name",
        default=None,
        help="Agent Runtime ReasoningEngine resource name (AG_UI_GEAP_RESOURCE_NAME).",
    )
    serve_p.add_argument(
        "--session-store",
        choices=["memory", "firestore", "gcs", "redis", "stateless"],
        default=None,
        help="Session store backend override (AG_UI_GEAP_SESSION_STORE).",
    )
    serve_p.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for local development.",
    )
    serve_p.set_defaults(func=_cmd_serve)

    deploy_p = subparsers.add_parser(
        "deploy",
        help="Deploy ag-ui-geap directly to Google Cloud Run (no Dockerfile needed).",
    )
    deploy_p.add_argument("--project", required=True, help="Google Cloud project ID.")
    deploy_p.add_argument(
        "--region",
        default="us-central1",
        help="Cloud Run region (default: us-central1).",
    )
    deploy_p.add_argument(
        "--service",
        default="ag-ui-geap-middleware",
        help="Cloud Run service name (default: ag-ui-geap-middleware).",
    )
    deploy_p.add_argument(
        "--mode",
        choices=["geap", "mock"],
        default="geap",
        help="Middleware runtime mode (default: geap).",
    )
    deploy_p.add_argument(
        "--resource-name",
        default=None,
        help="Full Agent Runtime ReasoningEngine resource name (required when --mode=geap).",
    )
    deploy_p.add_argument(
        "--session-store",
        choices=["firestore", "gcs", "redis", "stateless", "memory"],
        default="firestore",
        help="Session mapping store backend (default: firestore).",
    )
    deploy_p.add_argument(
        "--firestore-project",
        default=None,
        help="Firestore Google Cloud project ID (defaults to --project).",
    )
    deploy_p.add_argument(
        "--firestore-database",
        default="(default)",
        help="Firestore database ID (default: (default)).",
    )
    deploy_p.add_argument(
        "--firestore-collection",
        default="ag_ui_geap_sessions",
        help="Firestore collection name (default: ag_ui_geap_sessions).",
    )
    deploy_p.add_argument("--gcs-bucket", default=None, help="GCS bucket for --session-store=gcs.")
    deploy_p.add_argument(
        "--gcs-prefix",
        default="sessions",
        help="GCS key prefix for --session-store=gcs (default: sessions).",
    )
    deploy_p.add_argument("--redis-url", default=None, help="Redis URL for --session-store=redis.")
    deploy_p.add_argument(
        "--stateless-secret",
        default=None,
        help="Optional HMAC secret for --session-store=stateless.",
    )
    deploy_p.add_argument(
        "--service-account",
        default=None,
        help="Runtime service account email for the Cloud Run service.",
    )
    deploy_p.add_argument(
        "--build-service-account",
        default=None,
        help=(
            "Cloud Build service account for `gcloud run deploy --source` "
            "(either a bare email or 'projects/<project>/serviceAccounts/<email>')."
        ),
    )
    deploy_p.add_argument(
        "--invoker-sa",
        default=None,
        help="Grant roles/run.invoker on the deployed service to this service account email.",
    )
    deploy_p.add_argument(
        "--package-spec",
        default=None,
        help="Override pip requirement installed in the Cloud Run container.",
    )
    deploy_p.add_argument(
        "--python-image",
        default="python:3.12-slim",
        help="Base Python Docker image (default: python:3.12-slim).",
    )
    deploy_p.add_argument(
        "--env",
        action="append",
        default=[],
        help="Extra environment variable as KEY=VALUE (repeatable).",
    )
    deploy_p.add_argument(
        "--allow-unauthenticated",
        action="store_true",
        help="Allow unauthenticated Cloud Run invocations (default: IAM-authenticated).",
    )
    deploy_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated Dockerfile and gcloud command without deploying.",
    )
    deploy_p.set_defaults(func=_cmd_deploy)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint for the `ag-ui-geap` console script."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
