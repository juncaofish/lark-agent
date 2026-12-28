import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _prepare_workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    workspace = tmp_path / "gateway"
    scripts_dir = workspace / "scripts"
    bin_dir = tmp_path / "fake-bin"
    log_file = tmp_path / "commands.log"
    workspace.mkdir()
    bin_dir.mkdir()
    shutil.copytree(PROJECT_ROOT / "scripts", scripts_dir)
    return workspace, bin_dir, log_file


def test_scripts_delegate_to_systemd_when_working_directory_matches(tmp_path: Path) -> None:
    workspace, bin_dir, log_file = _prepare_workspace(tmp_path)
    _write_executable(
        bin_dir / "systemctl",
        f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{log_file}"
case "$*" in
  *"show-environment"*) exit 0 ;;
  *"is-enabled lark-gateway.target"*) exit 0 ;;
  *"show -p WorkingDirectory --value lark-gateway-api.service"*)
    echo "{workspace.resolve()}"
    exit 0
    ;;
  *"is-active --quiet lark-gateway-"*) exit 0 ;;
  *"show -p MainPID --value lark-gateway-"*) echo "4242"; exit 0 ;;
  *) exit 0 ;;
esac
""",
    )
    _write_executable(
        bin_dir / "uv",
        f"""#!/usr/bin/env bash
echo "uv $*" >> "{log_file}"
exit 0
""",
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    env.pop("GATEWAY_NO_SYSTEMD", None)

    start = subprocess.run(
        [str(workspace / "scripts/start.sh")],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "gateway started" in start.stdout

    status_out = subprocess.run(
        [str(workspace / "scripts/status.sh")],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "api: running (pid 4242, systemd)" in status_out.stdout
    assert "worker: running (pid 4242, systemd)" in status_out.stdout
    assert "memory: running (pid 4242, systemd)" in status_out.stdout
    assert "updater: stopped" in status_out.stdout

    stop = subprocess.run(
        [str(workspace / "scripts/stop.sh")],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "gateway stopped" in stop.stdout

    calls = log_file.read_text(encoding="utf-8")
    assert "systemctl --user start lark-gateway.target" in calls
    assert "systemctl --user stop lark-gateway.target" in calls
    assert "uv run" not in calls


def test_scripts_fallback_when_systemd_points_to_other_checkout(tmp_path: Path) -> None:
    workspace, bin_dir, log_file = _prepare_workspace(tmp_path)
    other_dir = tmp_path / "other-checkout"
    other_dir.mkdir()
    _write_executable(
        bin_dir / "systemctl",
        f"""#!/usr/bin/env bash
echo "systemctl $*" >> "{log_file}"
case "$*" in
  *"show-environment"*) exit 0 ;;
  *"is-enabled lark-gateway.target"*) exit 0 ;;
  *"show -p WorkingDirectory --value lark-gateway-api.service"*)
    echo "{other_dir.resolve()}"
    exit 0
    ;;
  *) exit 0 ;;
esac
""",
    )
    _write_executable(
        bin_dir / "uv",
        f"""#!/usr/bin/env bash
echo "uv $*" >> "{log_file}"
sleep 0.2
""",
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    env.pop("GATEWAY_NO_SYSTEMD", None)

    subprocess.run(
        [str(workspace / "scripts/start.sh")],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    deadline = time.monotonic() + 3.0
    calls = ""
    while time.monotonic() < deadline:
        calls = log_file.read_text(encoding="utf-8")
        if "uv run --no-sync uvicorn app.main:app" in calls:
            break
        time.sleep(0.05)
    assert "systemctl --user start" not in calls
    assert "uv run --no-sync uvicorn app.main:app" in calls
    assert (workspace / "run/api.pid").exists()


def test_restart_and_notify_detaches_from_service_cgroup_via_systemd_run(
    tmp_path: Path,
) -> None:
    workspace, bin_dir, log_file = _prepare_workspace(tmp_path)
    _write_executable(
        bin_dir / "systemctl",
        f"""#!/usr/bin/env bash
case "$*" in
  *"show-environment"*) exit 0 ;;
  *"is-enabled lark-gateway.target"*) exit 0 ;;
  *"show -p WorkingDirectory --value lark-gateway-api.service"*)
    echo "{workspace.resolve()}"
    exit 0
    ;;
  *) echo "systemctl $*" >> "{log_file}"; exit 0 ;;
esac
""",
    )
    _write_executable(
        bin_dir / "systemd-run",
        f"""#!/usr/bin/env bash
echo "systemd-run $*" >> "{log_file}"
exit 0
""",
    )
    _write_executable(
        bin_dir / "curl",
        f"""#!/usr/bin/env bash
echo "curl $*" >> "{log_file}"
exit 0
""",
    )
    _write_executable(
        bin_dir / "lark-cli",
        f"""#!/usr/bin/env bash
echo "lark-cli $*" >> "{log_file}"
exit 0
""",
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    env.pop("GATEWAY_NO_SYSTEMD", None)
    env.pop("GATEWAY_RESTART_DETACHED", None)

    # First call (from inside gateway API service) detaches via systemd-run --no-block
    subprocess.run(
        [str(workspace / "scripts/restart-and-notify.sh"), "ou_user1", "evt_1", "lark-gateway"],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    first_calls = log_file.read_text(encoding="utf-8")
    assert "systemd-run --user --no-block --collect" in first_calls
    assert "--setenv=GATEWAY_RESTART_DETACHED=1" in first_calls

    # Detached call executes stop -> start -> readyz check -> lark-cli notification
    log_file.write_text("", encoding="utf-8")
    detached_env = {**env, "GATEWAY_RESTART_DETACHED": "1"}
    subprocess.run(
        [str(workspace / "scripts/restart-and-notify.sh"), "ou_user1", "evt_1", "lark-gateway"],
        cwd=workspace,
        env=detached_env,
        capture_output=True,
        text=True,
        check=True,
    )
    second_calls = log_file.read_text(encoding="utf-8")
    assert "systemctl --user stop lark-gateway.target" in second_calls
    assert "systemctl --user start lark-gateway.target" in second_calls
    assert "curl -fsS --noproxy * http://127.0.0.1:20020/readyz" in second_calls
    assert "lark-cli im +messages-send --user-id ou_user1" in second_calls
