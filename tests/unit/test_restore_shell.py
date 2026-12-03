"""Offline restore wrapper failure tests using a fake SFTP store and SSH binary."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine

from opportunities.database.snapshots import create_snapshot
from opportunities.utils.paths import find_project_root
from tests.shell_helpers import offline_shell_environment

ROOT = find_project_root(Path(__file__))
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="VPS restore runs on Linux Bash")


def run_restore(
    tmp_path: Path,
    *,
    local: bytes | None,
    snapshot: bool,
    ssh_status: int,
    bootstrap: bytes | None = None,
    dangling_symlink: bool = False,
    use_ssh_override: bool = True,
    home: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Stub remote handoffs while exercising the real wrapper and local validation."""
    scripts = tmp_path / "scripts" / "database"
    scripts.mkdir(parents=True)
    (scripts / "canonical_state_store.sh").write_text(
        '#!/bin/bash\nset -e\nif [ "$FAKE_SNAPSHOT" = yes ]; then '
        'mkdir -p "$CANONICAL_STATE_WORK_DIR"; '
        'printf "manifest" > "$CANONICAL_STATE_WORK_DIR/latest.json"; '
        'printf "invalid snapshot" > "$CANONICAL_STATE_DATABASE"; fi\n',
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "ssh").write_text('#!/bin/bash\nexit "$FAKE_SSH_STATUS"\n', encoding="utf-8")
    (fake_bin / "ssh").chmod(0o755)
    database = tmp_path / "state/opportunities.db"
    database.parent.mkdir()
    if local is not None:
        database.write_bytes(local)
    if dangling_symlink:
        database.symlink_to("missing-canonical-state.db")
    if bootstrap is not None:
        (tmp_path / "state/opportunities.db.bootstrap-123").write_bytes(bootstrap)
    base_environment = offline_shell_environment(tmp_path)
    env = {
        **base_environment,
        "PATH": f"{fake_bin}{os.pathsep}{base_environment['PATH']}",
        "VPS_BACKUP_SSH_PRIVATE_KEY": "test-placeholder",
        "VPS_SSH_KNOWN_HOSTS": "test-placeholder",
        "VPS_BACKUP_HOST": "test.invalid",
        "VPS_HOST": "test.invalid",
        "VPS_USER": "test-user",
        "VPS_SSH_PRIVATE_KEY": "test-placeholder",
        "CANONICAL_STATE_DATABASE": str(database),
        "CANONICAL_STATE_WORK_DIR": str(tmp_path / "snapshot-work"),
        "FAKE_SNAPSHOT": "yes" if snapshot else "no",
        "FAKE_SSH_STATUS": str(ssh_status),
        "GITHUB_RUN_ID": "123",
        "PYTHONPATH": str(ROOT / "src"),
    }
    env.pop("CANONICAL_STATE_SSH_DIR", None)
    if use_ssh_override:
        env["CANONICAL_STATE_SSH_DIR"] = str(tmp_path / "ssh-credentials")
    if home is not None:
        env["HOME"] = str(home)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/database/restore_canonical_state.sh")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr
    return result


def test_unreferenced_local_state_is_preserved_without_snapshot(tmp_path: Path) -> None:
    local = b"corrupt"
    result = run_restore(tmp_path, local=local, snapshot=False, ssh_status=0)
    assert result.returncode != 0
    assert "Local state without a durable snapshot" in result.stderr
    assert (tmp_path / "state/opportunities.db").read_bytes() == local


def test_unreferenced_dangling_symlink_is_preserved_without_snapshot(tmp_path: Path) -> None:
    result = run_restore(tmp_path, local=None, snapshot=False, ssh_status=0, dangling_symlink=True)
    database = tmp_path / "state/opportunities.db"
    assert result.returncode != 0
    assert "Local state without a durable snapshot" in result.stderr
    assert database.is_symlink()
    assert database.readlink() == Path("missing-canonical-state.db")


def test_default_ssh_directory_preserves_existing_home_credentials(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    credentials = {
        "id_backup_ed25519": b"existing backup key",
        "id_ed25519": b"existing deployment key",
        "known_hosts": b"existing hosts",
    }
    for name, content in credentials.items():
        (ssh / name).write_bytes(content)

    result = run_restore(
        tmp_path,
        local=b"unreferenced local state",
        snapshot=False,
        ssh_status=0,
        use_ssh_override=False,
        home=home,
    )
    assert result.returncode != 0
    for name, content in credentials.items():
        assert (ssh / name).read_bytes() == content


def test_preexisting_bootstrap_candidate_is_not_deleted(tmp_path: Path) -> None:
    result = run_restore(
        tmp_path, local=None, snapshot=False, ssh_status=0, bootstrap=b"previous candidate"
    )
    assert result.returncode != 0
    assert "Bootstrap staging already exists" in result.stderr
    assert (tmp_path / "state/opportunities.db.bootstrap-123").read_bytes() == b"previous candidate"


def test_invalid_restored_candidate_stops_without_bootstrap(tmp_path: Path) -> None:
    result = run_restore(tmp_path, local=None, snapshot=True, ssh_status=0)
    assert result.returncode != 0
    assert "invalid" in result.stderr.lower()
    assert (tmp_path / "state/opportunities.db").read_bytes() == b"invalid snapshot"


def test_no_snapshot_and_no_local_state_must_pass_legacy_guard(tmp_path: Path) -> None:
    # An existing release pointer or SSH failure prevents fallback to stale fixed paths.
    result = run_restore(tmp_path, local=None, snapshot=False, ssh_status=1)
    assert result.returncode != 0
    assert "Cannot bootstrap from legacy state" in result.stderr
    assert not (tmp_path / "state/opportunities.db").exists()


@pytest.mark.parametrize("recovery", ["snapshot", "bootstrap"])
@pytest.mark.parametrize(
    "claim", ["preexisting", "none", "file", "directory", "-wal", "-shm", "-journal"]
)
def test_restore_preserves_state_claimed_before_or_during_transfer(
    tmp_path: Path, engine: Engine, recovery: str, claim: str
) -> None:
    source_path = engine.url.database
    assert source_path is not None
    source = Path(source_path)
    original = source.read_bytes()
    snapshot = tmp_path / "snapshot.db"
    manifest_path = tmp_path / "snapshot.json"
    manifest = create_snapshot(
        source,
        snapshot,
        manifest_path,
        key_prefix="canonical-state",
        retention_days=365,
        repository="example/opportunities",
        run_id="123",
        run_attempt=1,
        created_at=datetime(2026, 7, 20, tzinfo=UTC),
    )
    workspace = tmp_path / "recovery"
    scripts = workspace / "scripts/database"
    scripts.mkdir(parents=True)
    for name in (
        "canonical_state_store.sh",
        "canonical_snapshot.py",
        "sftp_publication.sh",
        "bootstrap_sqlite.py",
    ):
        shutil.copyfile(ROOT / "scripts/database" / name, scripts / name)
    database = workspace / "opportunities.db"
    foreign = b"unsnapshotted canonical state"
    if claim == "preexisting":
        database.write_bytes(foreign)
    fake_bin = workspace / "bin"
    fake_bin.mkdir()
    # Only transport is faked. Both recovery paths verify genuine migrated SQLite
    # bytes; the competing claim happens after download, before final promotion.
    transport = (
        f"#!{sys.executable}\n"
        + r"""
import os
import shlex
import shutil
import sys
from pathlib import Path

log = Path(os.environ["FAKE_TRANSPORT_LOG"])
database = Path(os.environ["CANONICAL_STATE_DATABASE"])
snapshot = Path(os.environ["FAKE_SNAPSHOT_DATABASE"])

def claim_target():
    claim = os.environ["FAKE_CLAIM"]
    if claim == "file":
        database.write_bytes(b"unsnapshotted canonical state")
    elif claim == "directory":
        database.mkdir()
        (database / "evidence").write_bytes(b"preserve this directory")
    elif claim.startswith("-"):
        Path(f"{database}{claim}").write_bytes(b"preserve late SQLite state")

if Path(sys.argv[0]).name == "sftp":
    for line in sys.stdin:
        command = shlex.split(line)
        with log.open("a") as stream:
            stream.write(" ".join(command) + "\n")
        if command == ["ls", "-1", "/state"]:
            if os.environ["FAKE_RECOVERY"] == "snapshot":
                print("/state/canonical-state")
        elif command == ["ls", "-1", "/state/canonical-state"]:
            print("/state/canonical-state/latest.json")
        elif command[0] == "get":
            is_manifest = command[1].endswith("latest.json")
            shutil.copyfile(os.environ["FAKE_SNAPSHOT_MANIFEST"] if is_manifest else snapshot,
                            command[2])
            if not is_manifest:
                claim_target()
        elif command[0] != "cd":
            raise SystemExit(9)
else:
    with log.open("a") as stream:
        stream.write("ssh\n")
    if "python3" in sys.argv:
        sys.stdin.buffer.read()
        sys.stdout.buffer.write(snapshot.read_bytes())
        sys.stdout.buffer.flush()
        claim_target()
"""
    )
    for name in ("sftp", "ssh"):
        executable = fake_bin / name
        executable.write_text(transport, encoding="utf-8")
        executable.chmod(0o755)
    log = workspace / "transport.log"
    base_environment = offline_shell_environment(tmp_path)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/database/restore_canonical_state.sh")],
        cwd=workspace,
        env={
            **base_environment,
            "PATH": f"{fake_bin}{os.pathsep}{base_environment['PATH']}",
            "VPS_BACKUP_HOST": "test.invalid",
            "VPS_BACKUP_SSH_PRIVATE_KEY": "test-placeholder",
            "VPS_SSH_KNOWN_HOSTS": "test-placeholder",
            "VPS_HOST": "test.invalid",
            "VPS_USER": "test-user",
            "VPS_SSH_PRIVATE_KEY": "test-placeholder",
            "CANONICAL_STATE_DATABASE": str(database),
            "CANONICAL_STATE_WORK_DIR": str(workspace / "work"),
            "CANONICAL_STATE_SSH_DIR": str(workspace / "credentials"),
            "GITHUB_RUN_ID": "123",
            "PYTHONPATH": str(ROOT / "src"),
            "FAKE_TRANSPORT_LOG": str(log),
            "FAKE_SNAPSHOT_DATABASE": str(snapshot),
            "FAKE_SNAPSHOT_MANIFEST": str(manifest_path),
            "FAKE_RECOVERY": recovery,
            "FAKE_CLAIM": claim,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr
    assert source.read_bytes() == original
    assert (result.returncode == 0) == (claim == "none"), result.stderr
    candidate = Path(f"{database}.{'sftp-restore' if recovery == 'snapshot' else 'bootstrap'}-123")
    if claim == "none":
        assert database.read_bytes() == snapshot.read_bytes()
        assert not candidate.exists()
    elif claim == "preexisting":
        assert database.read_bytes() == foreign
        assert not candidate.exists()
        assert manifest.database_key not in log.read_text(encoding="utf-8")
    else:
        assert candidate.read_bytes() == snapshot.read_bytes()
        if claim == "file":
            assert database.read_bytes() == foreign
        elif claim == "directory":
            assert list(database.iterdir()) == [database / "evidence"]
            assert (database / "evidence").read_bytes() == b"preserve this directory"
        else:
            assert not database.exists()
            assert Path(f"{database}{claim}").read_bytes() == b"preserve late SQLite state"
    if recovery == "snapshot" or claim == "preexisting":
        assert "ssh\n" not in log.read_text(encoding="utf-8")
    assert not list((workspace / "credentials").iterdir())


@pytest.mark.parametrize("operation", ["restore", "publish"])
def test_snapshot_store_rejects_sidecars_before_transfer(tmp_path: Path, operation: str) -> None:
    database = tmp_path / "opportunities.db"
    sidecar = tmp_path / "opportunities.db-wal"
    database.write_bytes(b"untouched")
    sidecar.write_bytes(b"committed WAL must not be lost")
    key = tmp_path / "key"
    hosts = tmp_path / "known_hosts"
    key.write_text("placeholder", encoding="utf-8")
    hosts.write_text("placeholder", encoding="utf-8")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sftp = fake_bin / "sftp"
    sftp.write_text('#!/bin/sh\nprintf called > "$FAKE_SFTP_LOG"\nexit 9\n', encoding="utf-8")
    sftp.chmod(0o755)
    sftp_log = tmp_path / "sftp-called"
    base_environment = offline_shell_environment(tmp_path)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/database/canonical_state_store.sh"), operation],
        cwd=tmp_path,
        env={
            **base_environment,
            "PATH": f"{fake_bin}{os.pathsep}{base_environment['PATH']}",
            "FAKE_SFTP_LOG": str(sftp_log),
            "VPS_BACKUP_HOST": "test.invalid",
            "VPS_BACKUP_SSH_KEY": str(key),
            "VPS_BACKUP_KNOWN_HOSTS": str(hosts),
            "CANONICAL_STATE_DATABASE": str(database),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert not (tmp_path / "blocked-network.log").exists(), result.stderr
    assert result.returncode != 0
    assert "sidecar exists" in result.stderr
    assert database.read_bytes() == b"untouched"
    assert sidecar.read_bytes() == b"committed WAL must not be lost"
    assert not sftp_log.exists()
