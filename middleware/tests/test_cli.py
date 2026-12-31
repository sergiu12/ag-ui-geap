"""Unit tests for the `ag-ui-geap` CLI (`serve` and `deploy`)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ag_ui_geap import __version__
from ag_ui_geap.cli import (
    build_deploy_command,
    build_middleware_env,
    build_parser,
    main,
    normalize_build_service_account,
    render_dockerfile,
    resolve_package_spec,
)


def test_resolve_package_spec_maps_store_extras() -> None:
    assert resolve_package_spec("firestore") == f"ag-ui-geap[firestore]=={__version__}"
    assert resolve_package_spec("gcs") == f"ag-ui-geap[gcs]=={__version__}"
    assert resolve_package_spec("redis") == f"ag-ui-geap[redis]=={__version__}"
    assert resolve_package_spec("memory") == f"ag-ui-geap=={__version__}"
    assert resolve_package_spec("stateless") == f"ag-ui-geap=={__version__}"
    assert resolve_package_spec("firestore", "ag-ui-geap[all-stores]>=0.5.0") == (
        "ag-ui-geap[all-stores]>=0.5.0"
    )


def test_render_dockerfile_uses_cli_serve() -> None:
    dockerfile = render_dockerfile("ag-ui-geap[firestore]==0.5.0")
    assert "FROM python:3.12-slim" in dockerfile
    assert 'RUN pip install --no-cache-dir "ag-ui-geap[firestore]==0.5.0"' in dockerfile
    assert "ag-ui-geap serve --host 0.0.0.0 --port ${PORT}" in dockerfile


def test_deploy_dry_run_prints_dockerfile_and_gcloud_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--region",
            "us-central1",
            "--service",
            "sgb7000-middleware",
            "--resource-name",
            "projects/123/locations/us-central1/reasoningEngines/456",
            "--firestore-collection",
            "sgb7000_sessions",
            "--invoker-sa",
            "frontend@my-gcp-project.iam.gserviceaccount.com",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "FROM python:3.12-slim" in out
    assert "gcloud run deploy sgb7000-middleware" in out
    assert "--no-allow-unauthenticated" in out
    assert "AG_UI_GEAP_SESSION_FIRESTORE_COLLECTION=sgb7000_sessions" in out
    assert "serviceAccount:frontend@my-gcp-project.iam.gserviceaccount.com" in out


def test_deploy_requires_resource_name_in_geap_mode(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["deploy", "--project", "my-gcp-project", "--dry-run"])
    assert rc == 2
    assert "--resource-name is required" in capsys.readouterr().err


def test_deploy_gcs_requires_bucket() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--mode",
            "mock",
            "--session-store",
            "gcs",
        ]
    )
    with pytest.raises(ValueError, match="--gcs-bucket is required"):
        build_middleware_env(args)


def test_build_deploy_command_respects_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--region",
            "europe-west1",
            "--service",
            "my-mw",
            "--mode",
            "mock",
            "--session-store",
            "memory",
            "--service-account",
            "mw@my-gcp-project.iam.gserviceaccount.com",
            "--env",
            "AG_UI_GEAP_LOG_LEVEL=INFO",
        ]
    )
    env_vars = build_middleware_env(args)
    cmd = build_deploy_command(args, Path("/tmp/src"), env_vars)
    assert "--project=my-gcp-project" in cmd
    assert "--region=europe-west1" in cmd
    assert "--no-allow-unauthenticated" in cmd
    assert "--service-account=mw@my-gcp-project.iam.gserviceaccount.com" in cmd
    assert not any(arg.startswith("--build-service-account=") for arg in cmd)
    assert env_vars["AG_UI_GEAP_LOG_LEVEL"] == "INFO"


def test_normalize_build_service_account_accepts_full_resource_and_emails() -> None:
    # Full resource name passes through unchanged (including stripping optional leading slash).
    full = "projects/shared-ci/serviceAccounts/builder@shared-ci.iam.gserviceaccount.com"
    assert normalize_build_service_account(full, default_project="target-proj") == full
    assert normalize_build_service_account(f"/{full}", default_project="target-proj") == full

    # Same-project bare user-managed SA email.
    assert normalize_build_service_account(
        "sgb7000-builder@my-gcp-project.iam.gserviceaccount.com",
        default_project="my-gcp-project",
    ) == (
        "projects/my-gcp-project/serviceAccounts/"
        "sgb7000-builder@my-gcp-project.iam.gserviceaccount.com"
    )

    # Cross-project bare user-managed SA email extracts the SA's own project ID.
    assert normalize_build_service_account(
        "ci-builder@shared-ci-proj.iam.gserviceaccount.com",
        default_project="app-target-proj",
    ) == (
        "projects/shared-ci-proj/serviceAccounts/ci-builder@shared-ci-proj.iam.gserviceaccount.com"
    )

    # Non-.iam.gserviceaccount.com bare email falls back to --project.
    assert normalize_build_service_account(
        "123456789012-compute@developer.gserviceaccount.com",
        default_project="my-gcp-project",
    ) == (
        "projects/my-gcp-project/serviceAccounts/123456789012-compute@developer.gserviceaccount.com"
    )


@pytest.mark.parametrize(
    "bad_value",
    [
        "",
        "   ",
        "not-an-email",
        "serviceAccount:builder@my-proj.iam.gserviceaccount.com",
        "projects/my-proj/serviceAccounts/",
        "projects//serviceAccounts/builder@my-proj.iam.gserviceaccount.com",
        "projects/my-proj/locations/us-central1/foo",
        "builder@sub.example.com.iam.gserviceaccount.com",
        "builder@my-proj.iam.gserviceaccount.com --extra",
    ],
)
def test_normalize_build_service_account_rejects_invalid_values(bad_value: str) -> None:
    with pytest.raises(ValueError):
        normalize_build_service_account(bad_value, default_project="my-proj")


def test_build_deploy_command_forwards_build_service_account_bare_and_full() -> None:
    parser = build_parser()
    base_argv = [
        "deploy",
        "--project",
        "target-proj",
        "--mode",
        "mock",
        "--session-store",
        "memory",
    ]

    args_same = parser.parse_args(
        [*base_argv, "--build-service-account", "builder@target-proj.iam.gserviceaccount.com"]
    )
    cmd_same = build_deploy_command(args_same, Path("/tmp/src"), build_middleware_env(args_same))
    assert (
        "--build-service-account=projects/target-proj/serviceAccounts/"
        "builder@target-proj.iam.gserviceaccount.com"
    ) in cmd_same

    args_cross = parser.parse_args(
        [*base_argv, "--build-service-account", "builder@shared-ci.iam.gserviceaccount.com"]
    )
    cmd_cross = build_deploy_command(args_cross, Path("/tmp/src"), build_middleware_env(args_cross))
    assert (
        "--build-service-account=projects/shared-ci/serviceAccounts/"
        "builder@shared-ci.iam.gserviceaccount.com"
    ) in cmd_cross

    full = "projects/shared-ci/serviceAccounts/builder@shared-ci.iam.gserviceaccount.com"
    args_full = parser.parse_args([*base_argv, "--build-service-account", full])
    cmd_full = build_deploy_command(args_full, Path("/tmp/src"), build_middleware_env(args_full))
    assert f"--build-service-account={full}" in cmd_full


def test_deploy_dry_run_includes_normalized_build_service_account(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--region",
            "us-central1",
            "--service",
            "sgb7000-middleware",
            "--mode",
            "mock",
            "--session-store",
            "memory",
            "--build-service-account",
            "sgb7000-builder@my-gcp-project.iam.gserviceaccount.com",
            "--dry-run",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert (
        "--build-service-account=projects/my-gcp-project/serviceAccounts/"
        "sgb7000-builder@my-gcp-project.iam.gserviceaccount.com"
    ) in out


def test_deploy_rejects_invalid_build_service_account(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--mode",
            "mock",
            "--session-store",
            "memory",
            "--build-service-account",
            "not-a-valid-sa",
            "--dry-run",
        ]
    )
    assert rc == 2
    assert "Invalid --build-service-account" in capsys.readouterr().err


def test_serve_invokes_uvicorn_factory() -> None:
    with patch("ag_ui_geap.cli.uvicorn.run") as mock_run:
        rc = main(["serve", "--mode", "mock", "--port", "9090", "--host", "0.0.0.0"])
    assert rc == 0
    mock_run.assert_called_once_with(
        "ag_ui_geap.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=9090,
        reload=False,
    )


def test_deploy_executes_gcloud_and_prints_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    describe_result = MagicMock(stdout="https://my-mw-abc-uc.a.run.app\n")
    with (
        patch("ag_ui_geap.cli.shutil.which", return_value="/usr/bin/gcloud"),
        patch("ag_ui_geap.cli.subprocess.run", side_effect=[MagicMock(), describe_result]) as run_m,
    ):
        rc = main(
            [
                "deploy",
                "--project",
                "my-gcp-project",
                "--service",
                "my-mw",
                "--mode",
                "mock",
                "--session-store",
                "memory",
            ]
        )
    assert rc == 0
    assert run_m.call_count == 2
    assert "Deployed my-mw: https://my-mw-abc-uc.a.run.app" in capsys.readouterr().out


def test_deploy_firestore_database_and_comma_safe_env_vars() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "deploy",
            "--project",
            "my-gcp-project",
            "--mode",
            "mock",
            "--session-store",
            "firestore",
            "--firestore-database",
            "ag-ui-sessions-db",
            "--env",
            'AG_UI_GEAP_CORS_ALLOW_ORIGINS=["https://a.example","https://b.example"]',
        ]
    )
    env_vars = build_middleware_env(args)
    assert env_vars["AG_UI_GEAP_SESSION_FIRESTORE_DATABASE"] == "ag-ui-sessions-db"
    cmd = build_deploy_command(args, Path("/tmp/src"), env_vars)
    env_flag = next(a for a in cmd if a.startswith("--set-env-vars="))
    assert env_flag.startswith("--set-env-vars=^@^")
    assert "AG_UI_GEAP_SESSION_FIRESTORE_DATABASE=ag-ui-sessions-db" in env_flag
    assert 'AG_UI_GEAP_CORS_ALLOW_ORIGINS=["https://a.example","https://b.example"]' in env_flag
