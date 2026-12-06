"""Reuse Docker API connections for sandbox exec requests without stdin."""

from __future__ import annotations

import json
import struct
import subprocess
import time
from contextlib import ExitStack
from typing import Protocol, TypedDict, cast

from harness.runtime.docker_env import docker_environment


class _CreatedExec(TypedDict):
    Id: str


class _ExecStatus(TypedDict):
    ExitCode: int | None


class _ExecStream(Protocol):
    def close(self) -> None: ...


class _ExecSocket(Protocol):
    def recv(self, size: int) -> bytes: ...
    def settimeout(self, timeout: float) -> None: ...


class DockerExecClient(Protocol):
    def exec_create(self, container: str, cmd: list[str], *, workdir: str) -> _CreatedExec: ...
    def exec_start(self, exec_id: str, *, socket: bool) -> _ExecStream: ...
    def exec_inspect(self, exec_id: str) -> _ExecStatus: ...
    def close(self) -> None: ...


def open_exec_client() -> DockerExecClient | None:
    env = docker_environment()
    if env.get("SANDBOX_DOCKER_EXEC") == "cli" or any(
        env.get(key) for key in ("DOCKER_TLS", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
    ):
        return None
    try:
        import docker

        host = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
        if not host:
            context = json.loads(subprocess.check_output(
                ["docker", "context", "inspect", "--format", "{{json .}}"],
                env=env, text=True, stderr=subprocess.DEVNULL, timeout=5,
            ))
            if context.get("TLSMaterial"):
                return None
            host = cast(str, context["Endpoints"]["docker"]["Host"])
        if not host.startswith(("tcp://", "unix://")):
            return None
        # These endpoints use the same Engine API for exec on Docker Desktop and WSL2.
        client = docker.APIClient(base_url=host, version="1.44", timeout=10)
        client.trust_env = False
        return cast(DockerExecClient, client)
    except (ImportError, OSError, subprocess.SubprocessError, KeyError, ValueError):
        return None


def exec_output(client: DockerExecClient, exec_id: str, timeout: int, deadline: float) -> tuple[str, str, int]:
    channels = {1: bytearray(), 2: bytearray()}
    with ExitStack() as stack:
        stream = client.exec_start(exec_id, socket=True)
        response = getattr(stream, "_response", None)
        stack.callback(stream.close)
        if response is not None:
            stack.callback(response.close)
        sock = cast(_ExecSocket, getattr(stream, "_sock", stream))
        # The HTTP parser may have prefetched bytes attached to the upgraded response.
        # Read through its buffer so fast commands cannot lose their first output frame.
        buffered = response.raw._fp.fp if response is not None else None
        receive = buffered.read1 if buffered is not None and hasattr(buffered, "read1") else sock.recv

        def read(size: int) -> bytes:
            data = bytearray()
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Docker exec exceeded its client deadline")
                sock.settimeout(remaining)
                chunk = receive(min(64 * 1024, size - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            return bytes(data)

        try:
            while header := read(8):
                if len(header) != 8:
                    raise RuntimeError("Incomplete Docker exec output frame")
                stream_id, size = struct.unpack(">BxxxI", header)
                data = read(size)
                if len(data) != size or stream_id not in channels:
                    raise RuntimeError("Invalid Docker exec output frame")
                channels[stream_id].extend(data)
        except (TimeoutError, OSError) as exc:
            if isinstance(exc, TimeoutError):
                raise subprocess.TimeoutExpired(
                    "Docker SDK exec", timeout + 10, bytes(channels[1]), bytes(channels[2]),
                ) from exc
            raise
    code = client.exec_inspect(exec_id)["ExitCode"]
    if code is None:
        raise RuntimeError("Docker exec exited without a status")
    return (
        channels[1].decode("utf-8", "replace"), channels[2].decode("utf-8", "replace"), code,
    )
