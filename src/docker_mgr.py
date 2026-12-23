"""Docker container discovery, control, and battery-mode policy manager."""

import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from config import load_state, save_state

CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")


def is_valid_container_name(name: str) -> bool:
    return bool(name) and len(name) <= 128 and bool(CONTAINER_NAME_RE.match(name))


def is_docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        res = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def list_containers() -> Tuple[List[Dict[str, str]], Optional[str]]:
    if not shutil.which("docker"):
        return [], "Docker is not installed."
    try:
        res = subprocess.run(
            [
                "docker",
                "ps",
                "-a",
                "--format",
                '{{.ID}}|{{.Names}}|{{.State}}|{{.Status}}|{{.Image}}|{{.Label "com.docker.compose.project"}}',
            ],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
        )
        if res.returncode != 0:
            return [], (res.stderr.strip() or "Failed to query Docker.")

        items: List[Dict[str, str]] = []
        for line in res.stdout.splitlines():
            parts = line.split("|")
            if len(parts) < 5:
                continue
            cid, name, state, status, image = parts[0], parts[1], parts[2], parts[3], parts[4]
            project = parts[5] if len(parts) >= 6 else ""
            items.append(
                {
                    "id": cid,
                    "name": name,
                    "state": state.lower(),
                    "status": status,
                    "image": image,
                    "project": project,
                }
            )
        items.sort(key=lambda c: (c["project"] == "", c["project"].lower(), c["name"].lower()))
        return items, None
    except (OSError, subprocess.SubprocessError) as exc:
        return [], str(exc)


def get_container_stats() -> Dict[str, Dict[str, str]]:
    stats: Dict[str, Dict[str, str]] = {}
    if not shutil.which("docker"):
        return stats
    try:
        res = subprocess.run(
            [
                "docker",
                "stats",
                "--no-stream",
                "--format",
                "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            shell=False,
        )
        if res.returncode != 0:
            return stats
        for line in res.stdout.splitlines():
            parts = line.split("|")
            if len(parts) == 3:
                stats[parts[0]] = {"cpu": parts[1].strip(), "mem": parts[2].strip()}
    except (OSError, subprocess.SubprocessError):
        pass
    return stats


def _run_container_cmd(subcmd: str, name: str, timeout: int = 20) -> Tuple[bool, str]:
    if subcmd not in ("start", "stop", "pause", "unpause"):
        return False, "Invalid action"
    if not is_valid_container_name(name):
        return False, f"Invalid container name: {name}"
    try:
        res = subprocess.run(
            ["docker", subcmd, name],
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
        if res.returncode != 0:
            return False, res.stderr.strip() or f"Error running docker {subcmd} {name}"
        return True, res.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def start_container(name: str) -> Tuple[bool, str]:
    return _run_container_cmd("start", name)


def stop_container(name: str) -> Tuple[bool, str]:
    return _run_container_cmd("stop", name, timeout=25)


def pause_container(name: str) -> Tuple[bool, str]:
    return _run_container_cmd("pause", name)


def unpause_container(name: str) -> Tuple[bool, str]:
    return _run_container_cmd("unpause", name)


def apply_battery_policy(
    action: str,
    excluded_names: List[str],
    state_path: Optional[str] = None,
) -> List[str]:
    if action not in ("stop", "pause"):
        action = "stop"
    excluded = set(excluded_names or [])
    containers, err = list_containers()
    if err:
        return []

    targets = [
        c["name"]
        for c in containers
        if c["state"] == "running" and c["name"] not in excluded and is_valid_container_name(c["name"])
    ]
    if not targets:
        return []

    affected: List[str] = []
    for name in targets:
        ok, _ = _run_container_cmd(action, name, timeout=25)
        if ok:
            affected.append(name)

    if affected:
        st = load_state(state_path) if state_path else load_state()
        existing = list(st.get("auto_managed_containers") or [])
        merged = sorted(set(existing) | set(affected))
        st["auto_managed_containers"] = merged
        st["auto_managed_docker_action"] = action
        save_state(st, state_path) if state_path else save_state(st)

    return affected


def restore_managed_containers(state_path: Optional[str] = None) -> List[str]:
    st = load_state(state_path) if state_path else load_state()
    names = [n for n in (st.get("auto_managed_containers") or []) if is_valid_container_name(n)]
    if not names:
        return []

    containers, err = list_containers()
    if err:
        return []
    state_map = {c["name"]: c["state"] for c in containers}

    restored: List[str] = []
    for name in names:
        cstate = state_map.get(name)
        if cstate == "paused":
            ok, _ = unpause_container(name)
            if ok:
                restored.append(name)
        elif cstate in ("exited", "created"):
            ok, _ = start_container(name)
            if ok:
                restored.append(name)

    st["auto_managed_containers"] = []
    st["auto_managed_docker_action"] = None
    save_state(st, state_path) if state_path else save_state(st)
    return restored
