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
    assert env_vars["AG_UI_GEAP_LOG_LEVEL"] == "INFO"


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
