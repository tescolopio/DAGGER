"""Persistent workspace selection for the local standalone service and CLI."""

from __future__ import annotations

import fcntl
import hashlib
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, Field

from dagger import paths


class Workspace(BaseModel):
    id: str
    path: Path

    def validate_root(self) -> None:
        if not self.available():
            raise ValueError("Workspace directory is missing or has changed")

    def available(self) -> bool:
        """Reject a saved root redirected to another board by a symlink."""
        return self.path.is_dir() and self.path.resolve() == self.path

    @property
    def state_dir(self) -> Path:
        # A single-project override must never collapse several boards into one.
        if os.getenv(paths.ENV_DATA_DIR):
            return paths.dagger_home() / "projects" / self.id
        return paths.project_state_dir(self.path)


class Boards(BaseModel):
    active_id: str | None = None
    workspaces: list[Workspace] = Field(default_factory=list)

    def get(self, key: str | None = None) -> Workspace:
        for workspace in self.workspaces:
            if workspace.id == (key if key is not None else self.active_id):
                return workspace
        raise KeyError(key)


class WorkspaceStore:
    def __init__(self):
        self.path = paths.dagger_home() / "workspaces.json"

    def read(self) -> Boards:
        try:
            return Boards.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return Boards()

    @contextmanager
    def _edit(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            boards = self.read()
            yield boards
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                try:
                    tmp.write(boards.model_dump_json(indent=2).encode())
                    tmp.flush()
                    os.replace(tmp.name, self.path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)

    def add(self, project: str | Path, *, activate: bool = False) -> Workspace:
        root = paths.resolve_project(project)
        key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
        with self._edit() as boards:
            workspace = Workspace(id=key, path=root)
            if workspace not in boards.workspaces:
                boards.workspaces.append(workspace)
            if activate or boards.active_id is None:
                boards.active_id = key
        return workspace

    def switch(self, key: str) -> Workspace:
        with self._edit() as boards:
            workspace = boards.get(key)
            workspace.validate_root()
            boards.active_id = key
        return workspace
