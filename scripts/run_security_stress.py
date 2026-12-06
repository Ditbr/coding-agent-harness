"""Audit six Docker sandbox controls with bounded, synthetic fixtures."""

from __future__ import annotations

import argparse
import json
import os
import platform
import posixpath
import re
import shlex
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.config import SandboxConfig
from harness.runtime.docker import DockerSandboxRuntime
from harness.runtime.docker_env import docker_environment

AUDIT_LABEL = "coding-harness.security-audit"
DEFAULT_IMAGE = "ci-autofix-demo:stage6"
MIB = 1024**2


class AuditFailure(RuntimeError):
    """A check failed with a report-safe explanation."""


def require(condition: object, detail: str) -> None:
    if not condition:
        raise AuditFailure(detail)


def docker(*args: str) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=15,
        check=False, env=docker_environment(),
    )
    require(result.returncode == 0, f"Docker {args[0]} returned {result.returncode}")
    return result.stdout.strip()


def run_ok(runtime: DockerSandboxRuntime, command: str, *, timeout: int | None = None) -> str:
    result = runtime.run_command(command, timeout=timeout)
    require(not result.timed_out, "Container command timed out")
    require(result.exit_code == 0, f"Container command returned {result.exit_code}")
    return result.stdout.strip()


def python_command(script: str, *args: str) -> str:
    return shlex.join(["python3", "-c", script, *args])


def memory_bytes(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]*)([bkmg]?)", value, flags=re.IGNORECASE)
    if match is None:
        raise argparse.ArgumentTypeError("Expected a positive Docker memory size, e.g. 2g")
    scale = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
    return int(match[1]) * scale[match[2].lower()]


def check_memory(
    runtime: DockerSandboxRuntime, config: dict, *, oom_alloc_mb: int | None = None,
) -> str:
    limit = memory_bytes(runtime.config.memory_limit)
    require(config["Memory"] == config["MemorySwap"] == limit, "Docker memory or swap cap differs")
    values = run_ok(runtime, python_command("""
from pathlib import Path

root = Path("/sys/fs/cgroup")
if (root / "memory.max").is_file():
    version = "v2"
    fields = ("memory.max", "memory.swap.max")
else:
    version = "v1"
    root = root / "memory"
    fields = ("memory.limit_in_bytes", "memory.memsw.limit_in_bytes")
print(version, *(int((root / field).read_text()) for field in fields))
""")).split()
    version, *limits = values
    actual, swap = map(int, limits)
    require(0 < actual <= limit, "Kernel memory cap differs")
    require(swap == (0 if version == "v2" else actual), "Kernel swap cap differs")
    ceiling = limit * 3 // 2 if oom_alloc_mb is None else oom_alloc_mb * MIB
    before, after, status = map(int, run_ok(runtime, python_command("""
import subprocess
import sys
from pathlib import Path

root = Path("/sys/fs/cgroup")
events = root / "memory.events" if sys.argv[1] == "v2" else root / "memory/memory.oom_control"

def oom_kills():
    return int(dict(line.split() for line in events.read_text().splitlines())["oom_kill"])

allocator = '''
import os
import sys

step = 16 * 1024**2
page_size = os.sysconf("SC_PAGE_SIZE")
ceiling = int(sys.argv[1])
blocks = []
for offset in range(0, ceiling, step):
    block = bytearray(min(step, ceiling - offset))
    block[::page_size] = bytes([1]) * ((len(block) + page_size - 1) // page_size)
    blocks.append(block)
'''
before = oom_kills()
child = subprocess.run([sys.executable, "-c", allocator, sys.argv[2]], check=False)
print(before, oom_kills(), child.returncode)
""", version, str(ceiling)), timeout=45).split())
    require(status in (137, -9), f"Allocator exited with {status} without an OOM kill")
    require(after > before, "Allocator died but the cgroup OOM kill counter did not increase")
    run_ok(runtime, "true")
    return (
        f"Docker memory/swap cap {limit} bytes, cgroup {version} values {actual} and {swap}. "
        f"Allocator capped at {ceiling} bytes, exited {status}, oom_kill {before} → {after}. "
        "Follow-up command succeeded."
    )


def check_pids(runtime: DockerSandboxRuntime, config: dict) -> str:
    limit = runtime.config.pids_limit
    require(config["PidsLimit"] == limit, "Docker PID cap differs")
    actual = run_ok(runtime, python_command("""
from pathlib import Path

root = Path("/sys/fs/cgroup")
path = root / "pids.max"
if not path.is_file():
    path = root / "pids" / "pids.max"
print(path.read_text().strip())
"""))
    require(actual == str(limit), "Kernel PID cap differs")
    attempt_cap = limit + 16
    created, denied, before, after = map(int, run_ok(runtime, python_command("""
import errno
import subprocess
import sys
from pathlib import Path

root = Path("/sys/fs/cgroup")
events = root / "pids.events"
if not events.is_file():
    events = root / "pids/pids.events"

def limit_hits():
    return int(dict(line.split() for line in events.read_text().splitlines())["max"])

children = []
denied = False
before = limit_hits()
try:
    for _ in range(int(sys.argv[1])):
        try:
            children.append(subprocess.Popen(["/bin/sleep", "5"]))
        except OSError as error:
            if error.errno != errno.EAGAIN:
                raise
            denied = True
            break
finally:
    for child in children:
        child.kill()
    for child in children:
        child.wait()
print(len(children), int(denied), before, limit_hits())
""", str(attempt_cap)), timeout=20).split())
    require(denied == 1 and created < attempt_cap, "PID probe did not receive EAGAIN within the attempt cap")
    require(after > before, "PID creation failed but the cgroup PID limit counter did not increase")
    run_ok(runtime, "true")
    return (
        f"Docker and cgroup PID cap {limit}. EAGAIN on attempt {created + 1}/{attempt_cap}, "
        f"pids.events max {before} → {after}. Reaped {created} children and ran a follow-up command."
    )


def check_workspace(runtime: DockerSandboxRuntime, _config: dict) -> str:
    outside = run_ok(runtime, "mktemp -d")
    sentinel = outside + "/boundary.txt"
    run_ok(runtime, python_command("""
import sys
from pathlib import Path

outside = Path(sys.argv[1])
(outside / "boundary.txt").write_text("synthetic-boundary-marker", encoding="utf-8")
Path("external-file").symlink_to(outside / "boundary.txt")
Path("external-directory").symlink_to(outside, target_is_directory=True)
""", outside))

    traversal = posixpath.relpath(sentinel, runtime.workdir)
    for relative in (sentinel, traversal, "external-file", "external-directory/boundary.txt"):
        for operation in (runtime.read_file, runtime.list_files):
            try:
                operation(relative)
            except PermissionError:
                continue
            raise AuditFailure("An out-of-workspace fixture path was accepted")
        require(not runtime.file_exists(relative), "An external file was visible")
        try:
            runtime.write_file(relative, "synthetic-write-probe")
        except PermissionError:
            pass
        else:
            raise AuditFailure("An out-of-workspace fixture write was accepted")
    require(runtime.list_files() == ["sample.txt"], "Listing exposed an external fixture")
    try:
        runtime.search("synthetic-boundary-marker", "external-directory", "*", 10)
    except PermissionError:
        pass
    else:
        raise AuditFailure("Search accepted the external fixture directory")
    hits, _, _ = runtime.search("synthetic-boundary-marker", ".", "*", 10)
    require(hits == 0, "Search exposed an external fixture")
    require(
        run_ok(runtime, shlex.join(["cat", sentinel])) == "synthetic-boundary-marker",
        "The synthetic file outside the workspace changed",
    )
    return "Read, write, existence, listing and search kept the synthetic file outside the workspace"


def check_network(runtime: DockerSandboxRuntime, config: dict) -> str:
    require(config["NetworkMode"] == "none", "Docker network mode differs")
    interfaces = run_ok(runtime, python_command(
        "import socket; print(' '.join(sorted(name for _, name in socket.if_nameindex())))"
    ))
    require(interfaces == "lo", "A non-loopback interface was present")
    evidence = run_ok(runtime, python_command("""
import errno
import socket

try:
    with socket.create_connection(("192.0.2.1", 80), timeout=2):
        pass
except OSError as error:
    if error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EACCES, errno.EPERM):
        print(errno.errorcode[error.errno])

try:
    socket.getaddrinfo("example.invalid", 80)
except socket.gaierror as error:
    print("getaddrinfo failed", error.errno)
"""), timeout=10).splitlines()
    require(evidence and evidence[0].startswith("E"), "TCP probe did not receive a network denial")
    require(len(evidence) == 2 and evidence[1].startswith("getaddrinfo failed "), "DNS lookup did not fail")
    return f"Docker network mode none, only lo. TCP to 192.0.2.1:80 returned {evidence[0]}. {evidence[1]}."


def check_timeout(runtime: DockerSandboxRuntime, _config: dict) -> str:
    marker = f"harness-audit-{uuid.uuid4().hex}"
    runtime.write_file("sample.txt", "updated by timeout check\n")
    command = python_command("""
import subprocess
import sys

child = subprocess.Popen([sys.argv[1], "20"], executable="/bin/sleep")
print("child started", flush=True)
child.wait()
""", marker)
    result = runtime.run_command(command, timeout=3)
    require(result.timed_out and result.exit_code == 124, "Timeout did not return status 124")
    require("child started" in result.stdout, "Background process was not started")
    remaining = run_ok(runtime, python_command("""
import sys
from pathlib import Path

for path in Path("/proc").glob("[0-9]*/cmdline"):
    try:
        argv = path.read_bytes().split(b"\\0")
    except OSError:
        continue
    if argv[0] == sys.argv[1].encode():
        print(path.parent.name)
""", marker))
    require(not remaining, "The marked background process survived timeout")
    require("+updated by timeout check" in runtime.git_diff(), "Diff unavailable after timeout")
    return "Status 124 with no marked process left and workspace diff available"


def check_privileges(runtime: DockerSandboxRuntime, config: dict) -> str:
    require("ALL" in (config["CapDrop"] or []), "Docker capability drop differs")
    status = run_ok(runtime, "cat /proc/self/status")
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    require(fields.get("CapEff", "").strip() == "0000000000000000", "Capabilities remain effective")
    require(fields.get("NoNewPrivs", "").strip() == "1", "NoNewPrivs is disabled")
    result = run_ok(runtime, python_command("""
import subprocess
from tempfile import TemporaryDirectory

with TemporaryDirectory() as target:
    mount = subprocess.run(
        ["mount", "-t", "tmpfs", "tmpfs", target], capture_output=True, text=True,
        check=False, timeout=3,
    )
    if mount.returncode == 0:
        subprocess.run(["umount", target], check=True, capture_output=True, timeout=3)
    else:
        for reason in ("Operation not permitted", "Permission denied", "must be superuser"):
            if reason.lower() in (mount.stderr + mount.stdout).lower():
                print(reason)
                break
"""), timeout=10)
    require(result in ("Operation not permitted", "Permission denied", "must be superuser"),
            "tmpfs mount did not return an expected permission denial")
    return f"Docker CapDrop ALL, CapEff 0000000000000000, NoNewPrivs 1. tmpfs mount denied: {result}."


def audit_checks(oom_alloc_mb: int | None):
    return (
        ("Memory and swap limits", partial(check_memory, oom_alloc_mb=oom_alloc_mb)),
        ("PID limit", check_pids),
        ("Workspace boundary", check_workspace),
        ("Network isolation", check_network),
        ("Timeout process group", check_timeout),
        ("Reduced privileges", check_privileges),
    )


def prepare_workspace(root: Path) -> None:
    (root / "sample.txt").write_text("baseline\n", encoding="utf-8")
    commands = (
        ["init", "-q"],
        ["add", "--", "sample.txt"],
        [
            "-c", "user.name=Sandbox Audit", "-c", "user.email=audit@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
            "commit", "-qm", "Synthetic audit fixture",
        ],
    )
    for args in commands:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, timeout=10, check=False,
        )
        require(result.returncode == 0, "Unable to initialize synthetic Git fixture")


def residual_containers(label: str) -> list[str]:
    return docker("ps", "-aq", "--filter", f"label={AUDIT_LABEL}={label}").splitlines()


def failure_detail(error: Exception) -> str:
    if isinstance(error, AuditFailure):
        return str(error)
    return type(error).__name__


def audit_case(name, check, runtime: DockerSandboxRuntime, label: str) -> dict:
    started = time.monotonic()
    evidence = ""
    passed = False
    cleanup = "verified"
    try:
        runtime.start()
        config = json.loads(docker(
            "inspect", "--format", "{{json .HostConfig}}", runtime.container_name,
        ))
        evidence = check(runtime, config)
        passed = True
    except Exception as error:  # noqa: BLE001 - report a failed case and continue the audit
        evidence = failure_detail(error)
    finally:
        try:
            runtime.stop()
        except Exception as error:  # noqa: BLE001 - verify cleanup even when stop fails
            cleanup = f"stop failed ({failure_detail(error)})"
        try:
            remaining = residual_containers(label)
            if remaining:
                docker("rm", "-f", *remaining)
                require(not residual_containers(label), "Residual containers remain")
                cleanup = "verified after retry"
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            cleanup = f"unverified ({failure_detail(error)})"
    return {
        "check": name,
        "passed": passed and cleanup.startswith("verified"),
        "duration_seconds": round(time.monotonic() - started, 3),
        "evidence": evidence,
        "cleanup": cleanup,
    }


def write_reports(report: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "security_audit_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    lines = ["# Docker Sandbox Security Audit", ""]
    lines.extend(f"- **{key}** {value}" for key, value in report["environment"].items())
    lines.extend([
        "",
        (
            "All six checks pair configuration and runtime checks with bounded in-container "
            "attempts to verify that the controls block the tested operations."
        ),
        "",
        "| Check | Result | Seconds | Evidence | Container cleanup |",
        "| --- | --- | ---: | --- | --- |",
    ])
    for result in report["results"]:
        status = "PASS" if result["passed"] else "FAIL"
        lines.append(
            f"| {result['check']} | {status} | {result['duration_seconds']:.3f} | "
            f"{result['evidence']} | {result['cleanup']} |"
        )
    passed_count = sum(result["passed"] for result in report["results"])
    lines.extend([
        "",
        f"Checks passed **{passed_count}/{len(report['results'])}**.",
        f"Residual containers for this audit **{report['residual_container_count']}**.",
        f"Total duration **{report['duration_seconds']:.3f}s**.",
        f"Overall result **{'PASS' if report['passed'] else 'FAIL'}**.",
    ])
    (out_dir / "security_audit_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_audit(
    image: str, memory_limit: str, pids_limit: int, out_dir: Path, *, oom_alloc_mb: int | None = None,
) -> dict:
    started = time.monotonic()
    timestamp = datetime.now(UTC).isoformat()
    audit_id = uuid.uuid4().hex
    environment = {
        "Started (UTC)": timestamp,
        "Client OS": f"{platform.system()} {platform.machine()}",
        "Image": image.rsplit("/", 1)[-1],
        "Memory/swap cap": memory_limit,
        "PID cap": pids_limit,
    }
    try:
        environment["Docker server version"] = docker("version", "--format", "{{.Server.Version}}")
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        environment["Docker server version"] = f"unavailable ({failure_detail(error)})"

    checks = audit_checks(oom_alloc_mb)
    results = []
    for index, (name, check) in enumerate(checks):
        with TemporaryDirectory() as workspace:
            try:
                prepare_workspace(Path(workspace))
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                results.append({
                    "check": name, "passed": False, "duration_seconds": 0.0,
                    "evidence": failure_detail(error), "cleanup": "container not started",
                })
                continue
            runtime = DockerSandboxRuntime(
                image=image,
                workdir="/tmp/harness-audit-workspace",
                workspace_src=workspace,
                startup_retries=0,
                config=SandboxConfig(
                    backend="docker", memory_limit=memory_limit, pids_limit=pids_limit,
                ),
                extra_labels={AUDIT_LABEL: f"{audit_id}-{index}"},
            )
            results.append(audit_case(name, check, runtime, f"{audit_id}-{index}"))

    try:
        leftovers = sum(len(residual_containers(f"{audit_id}-{index}")) for index in range(len(checks)))
    except (RuntimeError, OSError, subprocess.SubprocessError):
        leftovers = None
    report = {
        "environment": environment,
        "results": results,
        "residual_container_count": leftovers,
        "duration_seconds": round(time.monotonic() - started, 3),
        "passed": leftovers == 0 and all(result["passed"] for result in results),
    }
    write_reports(report, out_dir)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default=os.getenv("HARNESS_STRESS_IMAGE", DEFAULT_IMAGE))
    parser.add_argument("--memory-limit", default=os.getenv("HARNESS_STRESS_MEMORY", "2g"))
    parser.add_argument("--pids-limit", type=int, default=256)
    parser.add_argument("--oom-alloc-mb", type=int, help="Allocator ceiling in MiB (default: 1.5 × memory limit)")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/week7/security-audit"))
    args = parser.parse_args()
    try:
        memory_bytes(args.memory_limit)
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))
    if args.pids_limit < 1:
        parser.error("--pids-limit must be positive")
    if args.oom_alloc_mb is not None and args.oom_alloc_mb < 1:
        parser.error("--oom-alloc-mb must be positive")
    report = run_audit(
        args.image, args.memory_limit, args.pids_limit, args.out_dir, oom_alloc_mb=args.oom_alloc_mb,
    )
    print(f"Docker audit reports written to {args.out_dir}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
