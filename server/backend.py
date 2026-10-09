"""Pinned iPhone-use adapter; hold its operation lock across guard + action.

Session-cache/locking behavior adapted from iPhone-use Runtime.call.
Copyright (c) 2026 ZHONG XIN; MIT notice in THIRD_PARTY_NOTICES.md.
"""
import contextlib
import fcntl
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from errors import WatchError, reject

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class IPhoneBackend:
    def __init__(self, source_root=None, state_directory=None, url=None):
        self.source_root = Path(source_root or os.environ.get(
            "IPHONE_USE_ROOT", PROJECT_ROOT / "vendor/iphone-use")).expanduser().resolve()
        self.state_directory = state_directory
        self.url = url
        self.runtime = None
        self.module = None
        self.in_transaction = False

    def load(self):
        if self.runtime is not None:
            return
        entrypoint = self.source_root / "server/iphone_use.py"
        if not entrypoint.is_file():
            reject("dependency_missing", "Initialize vendor/iphone-use with git submodule update --init --recursive, or set IPHONE_USE_ROOT.")
        sys.path.insert(0, str(entrypoint.parent))
        self.module = importlib.import_module("iphone_use")
        if Path(self.module.__file__).resolve() != entrypoint:
            reject("dependency_conflict", "Another iPhone-use module is loaded; restart this MCP process.")
        self.runtime = self.module.Runtime(self.state_directory, self.url)

    @contextlib.contextmanager
    def transaction(self):
        self.load()
        if self.in_transaction:
            reject("nested_transaction", "Phone transactions cannot be nested.")
        lock_path = self.runtime.state_dir / "operation.lock"
        cache_path = self.runtime.state_dir / "session.json"
        with lock_path.open("a") as lock:
            lock_path.chmod(0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                reject("device_busy", "Another iPhone-use operation holds this device. No action was sent.")
            self.in_transaction = True
            try:
                if cache_path.is_file():
                    try:
                        cached = json.loads(cache_path.read_text())
                        session_id = cached.get("session_id", "")
                        if cached.get("url") == self.runtime.base_url and isinstance(session_id, str) and re.fullmatch(r"[A-Za-z0-9-]{1,128}", session_id):
                            self.runtime.client.session_id = session_id
                    except (ValueError, OSError, AttributeError):
                        pass
                yield
            finally:
                try:
                    session_id = self.runtime.client.session_id
                    if session_id:
                        descriptor, temporary = tempfile.mkstemp(prefix="session-", suffix=".tmp", dir=self.runtime.state_dir)
                        try:
                            with os.fdopen(descriptor, "w") as stream:
                                json.dump({"url": self.runtime.base_url, "session_id": session_id}, stream)
                            os.replace(temporary, cache_path)
                        finally:
                            Path(temporary).unlink(missing_ok=True)
                    elif cache_path.exists():
                        cache_path.unlink()
                finally:
                    self.in_transaction = False
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def call(self, name, arguments):
        if not self.in_transaction:
            reject("transaction_required", "Device calls require the shared operation lock.")
        operation = name[4:] if name.startswith("pua_") else ""
        if operation not in self.module.SCHEMAS:
            reject("unknown_upstream_tool", "Unknown iPhone-use operation.")
        try:
            self.module.validate(arguments, self.module.SCHEMAS[operation])
            self.module.validate_semantics(operation, arguments)
            # The caller holds Runtime.call's lock and synchronizes its session cache.
            # Retain upstream action validation, lock-screen checks and fault semantics.
            return self.runtime._call(name, arguments)
        except self.module.WDAError as error:
            data = error.as_dict()
            code, message = data.pop("code"), data.pop("message")
            raise WatchError(code, message, **data) from error

    def fingerprint(self):
        self.load()
        device_id = self.runtime.setup_manager.config.get("udid")
        if not isinstance(device_id, str) or not device_id:
            reject("device_unconfigured", "Configure the watch's paired iPhone in iPhone-use before calibration.")
        identity = [device_id, self.runtime.base_url, str(self.runtime.state_dir)]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]

    def close(self):
        if self.runtime is not None:
            self.runtime.close()
