"""Verify the pinned BrowserGym registry and its required local files."""

from hashlib import sha256
from pathlib import Path

from ._miniwob_tasks import MINIWOB_REVISION, TASKS
from .browser import _read_local_fixture
from .miniwob import MiniWoBSuite, _runtime_versions
from .model import fingerprint


def _registered_classes():
    from browsergym.miniwob import ALL_MINIWOB_TASKS

    names = {}
    for task in ALL_MINIWOB_TASKS:
        identifier = task.get_task_id()
        name = identifier.removeprefix("miniwob.")
        if identifier == name or not name or name in names:
            raise ValueError(f"Invalid or duplicate MiniWoB registration {identifier!r}")
        names[name] = task.__name__
    return names


def _required_files(name):
    suite = MiniWoBSuite.from_dict(
        {
            "schema_version": 1,
            "name": "fixture inspection",
            "cases": [
                {
                    "id": name,
                    "task": name,
                    "seed": 0,
                    "max_actions": 1,
                    "timeout_ms": 1000,
                    "policy": {"type": "reference"},
                }
            ],
        }
    )
    return suite.assets


def _file_status(root, name, expected):
    try:
        data = _read_local_fixture(root, name)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unreadable"
    return "verified" if sha256(data).hexdigest() == expected else "digest_mismatch"


def audit_miniwob_registry(assets: Path | None = None) -> dict:
    """Inspect the installed official task catalog and optionally verify fixture files.

    Args:
        assets: Root containing the pinned MiniWoB HTML and shared assets.

    Returns:
        Registered classes, adapter support, fixture readiness, and a report digest.

    Raises:
        ValueError: The runtime, task catalog, or supplied asset root is invalid.
    """
    runtime = _runtime_versions()
    registered = _registered_classes()
    for name, config in TASKS.items():
        if registered.get(name) != config.class_name:
            raise ValueError(f"MiniWoB adapter class differs from the registered task {name!r}")
    root = None if assets is None else Path(assets).resolve()
    if root is not None and not root.is_dir():
        raise ValueError("MiniWoB asset root must be a directory")

    files, tasks = {}, {}
    for name, class_name in sorted(registered.items()):
        required = _required_files(name) if name in TASKS else {}
        issues = []
        for path, digest in required.items():
            existing = files.get(path)
            if existing is None:
                status = None if root is None else _file_status(root, path, digest)
                files[path] = {"sha256": digest, "status": status}
            else:
                if existing["sha256"] != digest:
                    raise ValueError(f"MiniWoB adapters disagree on the digest of {path!r}")
                status = existing["status"]
            if status not in (None, "verified"):
                issues.append(path)
        tasks[name] = {
            "class": class_name,
            "supported": name in TASKS,
            "fixture_files": len(required),
            "ready": None if root is None else name in TASKS and not issues,
            "fixture_issues": issues,
        }

    report = {
        "schema_version": 1,
        "miniwob_revision": MINIWOB_REVISION,
        "runtime": runtime,
        "registry_classes": len(registered),
        "supported_classes": len(TASKS),
        "ready_classes": (
            None if root is None else sum(bool(task["ready"]) for task in tasks.values())
        ),
        "tasks": tasks,
        "files": dict(sorted(files.items())),
    }
    return {**report, "registry_report_id": fingerprint(report)}
