"""Identity-based deletion state using the pruning snapshot's scope and file records."""

import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO, Collection, Iterable

from icloudpd.prune import FileRecord, SidecarIndex, file_record, lock_file
from icloudpd.xmp_sidecar import InvalidXMPError


class AutoDeleteLockError(OSError):
    """Another run holds the destination lock, or the lock is inaccessible."""


class AutoDeleteManifest:
    """Track exact files and complete generations independently of orphan pruning."""

    VERSION = 2
    filename = ".icloudpd-autodelete.json"
    lock_filename = ".icloudpd-autodelete.lock"
    retention_generations = 30

    def __init__(
        self,
        root: Path,
        scope: str,
        files: dict[str, dict[str, FileRecord]] | None = None,
        previous_active_ids: set[str] | None = None,
        generation: int = 0,
        *,
        additional_roots: Iterable[Path] = (),
        temp_suffix: str = ".part",
    ) -> None:
        self._input_root = Path(os.path.abspath(root))
        self.root = root.resolve()
        self._roots = {
            Path(os.path.abspath(directory)): directory.resolve() for directory in additional_roots
        }
        self._roots[self._input_root] = self.root
        self._resolved_roots = set(self._roots.values())
        self.path = self.root / self.filename
        self._xmp_log = self.root / ".icloudpd-autodelete-xmp.jsonl"
        self._xmp_log_file: BinaryIO | None = None
        self.scope = scope
        self.temp_suffix = temp_suffix
        self.files = files or {}
        self._sidecars = SidecarIndex()
        self.previous_active_ids = previous_active_ids
        self.generation = generation
        self.active_ids: set[str] = set()
        self.absent_since: dict[str, int] = {}
        self.protected_ids: set[str] = set()
        self._unverified_sidecars: dict[str, set[str]] = {}
        self.pending_deletions: set[str] = set()
        self._locks = ExitStack()
        self._path_owners: dict[str, str | None] | None = None
        self._file_owners: dict[tuple[int, int], str | None] | None = None

    @classmethod
    def load(cls, root: Path, scope: str) -> "AutoDeleteManifest":
        manifest = cls(root, scope)
        manifest._read()
        return manifest

    @classmethod
    def open(
        cls,
        root: Path,
        scope: str,
        dry_run: bool,
        *,
        additional_roots: Iterable[Path],
        temp_suffix: str,
    ) -> "AutoDeleteManifest":
        manifest = cls(root, scope, additional_roots=additional_roots, temp_suffix=temp_suffix)
        try:
            manifest._lock_destinations(dry_run)
            manifest._read()
            if not dry_run and manifest._xmp_log.exists():
                # Compact recovered fingerprints under the lock, without recording a scan.
                if manifest.has_previous_generation:
                    manifest.save()
                else:
                    manifest._xmp_log.unlink()
        except BaseException:
            manifest.close()
            raise
        return manifest

    def _lock_destinations(self, dry_run: bool) -> None:
        for root in sorted(self._resolved_roots):
            path = root / self.lock_filename
            if path.is_symlink():
                raise AutoDeleteLockError(f"auto-delete lock is a symbolic link: {path}")
            try:
                if not dry_run:
                    root.mkdir(parents=True, exist_ok=True)
                if not dry_run or path.exists():
                    handle = self._locks.enter_context(path.open("r+b" if dry_run else "a+b"))
                    lock_file(handle)
            except OSError as error:
                raise AutoDeleteLockError(
                    f"cannot lock auto-delete destination {root}: {error}"
                ) from error

    def close(self) -> None:
        self._locks.close()

    def _read(self) -> None:
        try:
            if self.path.is_symlink():
                raise ValueError("manifest must not be a symbolic link")
            if not self.path.exists():
                return
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != self.VERSION:
                raise ValueError("unsupported manifest version")
            if raw.get("scope") != self.scope:
                raise ValueError(
                    "manifest belongs to another account, library or configuration; "
                    f"stop icloudpd and move {self.filename} aside to start a new baseline"
                )
            self.files = self._load_files(raw.get("files"))
            previous = raw.get("previous_active_ids")
            generation = raw.get("generation")
            if (
                not isinstance(previous, list)
                or not previous
                or not all(isinstance(asset_id, str) and asset_id for asset_id in previous)
                or len(set(previous)) != len(previous)
                or type(generation) is not int
                or generation < 1
            ):
                raise ValueError("invalid complete generation")
            self.previous_active_ids = set(previous)
            self.generation = generation
            absent_since = raw.get("absent_since", {})
            if not isinstance(absent_since, dict) or any(
                asset_id not in self.files
                or asset_id in self.previous_active_ids
                or type(since) is not int
                or not 1 <= since <= generation
                for asset_id, since in absent_since.items()
            ):
                raise ValueError("invalid first-absence generations")
            self.absent_since = absent_since
            for key in ("protected_ids", "pending_deletions"):
                ids = raw.get(key, [])
                if not isinstance(ids, list) or any(
                    not isinstance(asset_id, str) or asset_id not in self.files for asset_id in ids
                ):
                    raise ValueError(f"invalid {key}")
                setattr(self, key, set(ids))
            # Both groups are protected on older readers. Only the first group
            # can lose its protection when the sidecar is verified.
            for key in ("unverified_sidecars", "protected_sidecars"):
                claims = raw.get(key, {})
                if not isinstance(claims, dict):
                    raise ValueError("invalid unverified sidecars")
                for owner, names in claims.items():
                    if owner not in self.protected_ids or not isinstance(names, list) or not names:
                        raise ValueError("invalid unverified sidecar owner")
                    for name in names:
                        self._local_path(name)
                        if not name.endswith(".xmp"):
                            raise ValueError("invalid unverified sidecar path")
                    self._unverified_sidecars[owner] = set(names)
                    if key == "unverified_sidecars":
                        self.protected_ids.remove(owner)
            self._recover_sidecars()
        except (OSError, ValueError, TypeError) as error:
            raise ValueError(
                f"cannot safely read auto-delete manifest {self.path}: {error}"
            ) from error

    def _load_files(self, raw_files: object) -> dict[str, dict[str, FileRecord]]:
        if not isinstance(raw_files, dict):
            raise ValueError("invalid files")
        files: dict[str, dict[str, FileRecord]] = {}
        for asset_id, paths in raw_files.items():
            if not isinstance(asset_id, str) or not asset_id or not isinstance(paths, dict):
                raise ValueError("invalid asset paths")
            records: dict[str, FileRecord] = {}
            for relative, record in paths.items():
                self._local_path(relative)
                if (
                    not isinstance(record, dict)
                    or type(record.get("size")) is not int
                    or record["size"] < 0
                    or not isinstance(record.get("sha256"), str)
                    or len(record["sha256"]) != 64
                    or any(char not in "0123456789abcdef" for char in record["sha256"])
                ):
                    raise ValueError("invalid file fingerprint")
                records[relative] = {"size": record["size"], "sha256": record["sha256"]}
            files[asset_id] = records
        return files

    def _local_path(self, relative: str) -> Path:
        if not isinstance(relative, str) or not relative:
            raise ValueError("unsafe auto-delete path")
        candidate = Path(relative)
        path = candidate if candidate.is_absolute() else self.root / candidate
        # Paths under the primary destination stay relative. Only explicitly
        # configured alternate destinations can contribute absolute paths.
        if candidate.is_absolute():
            if path.is_relative_to(self.root) or not any(
                path.is_relative_to(root) and path != root for root in self._resolved_roots
            ):
                raise ValueError(f"unsafe auto-delete path: {relative}")
            parts = min(
                (
                    path.relative_to(root).parts
                    for root in self._resolved_roots
                    if path.is_relative_to(root)
                ),
                key=len,
            )
        else:
            if candidate.anchor:
                raise ValueError(f"unsafe auto-delete path: {relative}")
            parts = candidate.parts
        if (
            str(candidate) != relative
            or not parts
            or ".." in parts
            or path.resolve() != path
            or any(part.startswith(".icloudpd-") for part in parts)
            or path.name.endswith(".part")
            or path.name.endswith(self.temp_suffix)
        ):
            raise ValueError(f"unsafe auto-delete path: {relative}")
        return path

    @property
    def has_previous_generation(self) -> bool:
        return self.previous_active_ids is not None

    def record_active(
        self, asset_id: str, paths: Iterable[str], *, failed_sidecars: Collection[str] = ()
    ) -> None:
        if not asset_id:
            raise ValueError("asset ID must not be empty")
        self.active_ids.add(asset_id)
        for path in paths:
            relative = self._relative(path)
            local_path = self._local_path(relative)
            records = self.files.setdefault(asset_id, {})
            if relative not in records:
                if relative in self._sidecars.ambiguous:
                    # Conflicting claims must not turn a local edit into a new baseline.
                    self.protected_ids.add(asset_id)
                    continue
                if relative.endswith(".xmp") and path.removesuffix(".xmp") in failed_sidecars:
                    # Skipping the sidecar alone would still allow deletion of the media.
                    self._unverified_sidecars.setdefault(asset_id, set()).add(relative)
                    self.invalidate_ownership()
                    continue
                # Never refresh a known fingerprint from a local edit during a later scan.
                records[relative] = file_record(local_path)
                self.invalidate_ownership()
                self._confirm_sidecar(asset_id, relative)

    def _confirm_sidecar(self, asset_id: str, relative: str) -> None:
        pending = self._unverified_sidecars.get(asset_id)
        if pending and relative in pending:
            pending.remove(relative)
            if not pending:
                del self._unverified_sidecars[asset_id]

    def inherit_sidecar(self, asset_id: str, target: Path) -> bool:
        """Return whether this path was already tracked under any master."""
        relative = self._relative(str(target))
        if self._sidecars.inherit(self.files, asset_id, relative, self.previous_active_ids):
            self.invalidate_ownership()
        return relative in self.files.get(asset_id, {})

    def record_shared_sidecar(self, writer: str, path: str, owners: set[str]) -> None:
        """Share only the verified writer's fingerprint, never a new baseline from disk."""
        relative = self._relative(path)
        if (
            not relative.endswith(".xmp")
            or writer not in owners
            or not owners.issubset(self.active_ids)
            or not self.matches_file(writer, path)
        ):
            raise ValueError("unverified shared XMP sidecar")
        for owner in owners:
            self.files.setdefault(owner, {})[relative] = self.files[writer][relative]
            self._confirm_sidecar(owner, relative)
        self.invalidate_ownership()

    def _recover_sidecars(self) -> None:
        if self._xmp_log.is_symlink():
            raise ValueError("XMP recovery log must not be a symbolic link")
        if not self._xmp_log.exists():
            return
        with self._xmp_log.open("rb") as log:
            # A completed save or a scope reset makes receipts for the old manifest obsolete.
            if log.readline().strip() != file_record(self.path)["sha256"].encode("ascii"):
                return
            for line in log:
                if not line.endswith(b"\n"):
                    break  # the writer never starts a rewrite until its receipt is durable
                asset_id, relative, digest = json.loads(line)
                records = self.files.get(asset_id, {})
                if relative in records and relative.endswith(".xmp"):
                    target = self._local_path(relative)
                    if target.is_file():
                        actual = file_record(target)
                        if actual["sha256"] == digest:
                            records[relative] = actual

    def _log_sidecar(self, asset_id: str, relative: str, digest: str) -> None:
        if self._xmp_log_file is None:
            header = file_record(self.path)["sha256"].encode("ascii") + b"\n"
            fd = os.open(self._xmp_log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self._xmp_log_file = self._locks.enter_context(os.fdopen(fd, "wb"))
            self._xmp_log_file.write(header)
        log = self._xmp_log_file
        log.write(json.dumps([asset_id, relative, digest]).encode("ascii") + b"\n")
        log.flush()
        os.fsync(log.fileno())

    def rewrite_sidecar(
        self, asset_id: str, path: str, write: Callable[[Callable[[bytes], bool]], bytes | None]
    ) -> bool:
        """Authorize only the previous fingerprint and exact bytes produced by the writer."""
        relative = self._relative(path)
        target = self._local_path(relative)
        expected = self.files.get(asset_id, {}).get(relative)
        exists = self._file_identity(relative) is not None
        if expected is not None and exists and not self.matches_file(asset_id, path):
            return False

        def write_content(content: bytes) -> bool:
            record: FileRecord = {
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            if expected is None:
                target.write_bytes(content)
            elif not exists or expected != record:
                if exists and target.stat().st_nlink > 1:
                    # Replacing the file would split the links. Keep the old fingerprint.
                    return False
                # Persist the writer's intended digest before replacing the file.
                # A restart accepts either the old contents or this exact result.
                if self.has_previous_generation:
                    self._log_sidecar(asset_id, relative, record["sha256"])
                fd, temporary = tempfile.mkstemp(dir=target.parent, suffix=".part")
                try:
                    with os.fdopen(fd, "wb") as output:
                        output.write(content)
                        output.flush()
                        os.fsync(output.fileno())
                    if exists:
                        os.chmod(temporary, stat.S_IMODE(target.stat().st_mode))
                        if not self.matches_file(asset_id, path):
                            raise ValueError("XMP sidecar changed during rewrite")
                    elif os.path.lexists(target):
                        raise ValueError("XMP sidecar appeared during rewrite")
                    os.replace(temporary, target)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            self.files.setdefault(asset_id, {})[relative] = record
            self._confirm_sidecar(asset_id, relative)
            self.invalidate_ownership()
            return True

        try:
            return write(write_content) is not None
        except InvalidXMPError:
            if expected is not None:
                # An older version may have recorded the unreadable bytes as a baseline.
                self._unverified_sidecars.setdefault(asset_id, set()).add(relative)
            raise

    def invalidate_ownership(self) -> None:
        """Rebuild live file identities for a new cleanup pass or new tracked paths."""
        self._path_owners = None
        self._file_owners = None

    def _file_identity(self, relative: str) -> tuple[int, int] | None:
        try:
            info = self._local_path(relative).stat(follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_ino <= 0:
            raise ValueError(f"cannot establish file identity: {relative}")
        # The device is essential: inode numbers are only unique within a filesystem.
        return info.st_dev, info.st_ino

    def _claimed_paths(self, asset_id: str) -> Collection[str]:
        """Unverified paths count for ownership but never authorize a deletion."""
        paths = self.files[asset_id].keys()
        unverified = self._unverified_sidecars.get(asset_id)
        return paths | unverified if unverified else paths

    def paths_for_deleted(self, asset_id: str) -> set[str]:
        """Return paths uniquely owned by an ID absent from both complete scans."""
        if (
            self.previous_active_ids is None
            or asset_id in self.previous_active_ids
            or asset_id in self.active_ids
            or asset_id in self.protected_ids
            or asset_id in self._unverified_sidecars
        ):
            return set()
        paths = self.files.get(asset_id, {})
        if not paths:
            return set()
        if self._path_owners is None:
            path_owners: dict[str, str | None] = {}
            file_owners: dict[tuple[int, int], str | None] = {}
            for owner_id in self.files:
                for relative in self._claimed_paths(owner_id):
                    if relative not in path_owners:
                        path_owners[relative] = owner_id
                    elif path_owners[relative] != owner_id:
                        path_owners[relative] = None
                    identity = self._file_identity(relative)
                    if identity is not None:
                        if identity not in file_owners:
                            file_owners[identity] = owner_id
                        elif file_owners[identity] != owner_id:
                            file_owners[identity] = None
            # Do not cache a partial index if any path could not be inspected.
            self._path_owners = path_owners
            self._file_owners = file_owners
        if any(self._path_owners[relative] != asset_id for relative in paths):
            return set()
        assert self._file_owners is not None
        for relative in paths:
            identity = self._file_identity(relative)
            # Missing members are rejected by the whole-asset content preflight.
            # They may also be members already deleted in the current pass.
            if identity is not None and self._file_owners.get(identity) != asset_id:
                return set()
        return {str(self._local_path(relative)) for relative in paths}

    def matches_file(self, asset_id: str, path: str) -> bool:
        relative = self._relative(path)
        candidate = self._local_path(relative)
        expected = self.files.get(asset_id, {}).get(relative)
        return expected is not None and candidate.is_file() and file_record(candidate) == expected

    def forget(self, asset_id: str) -> None:
        self.files.pop(asset_id, None)
        self.absent_since.pop(asset_id, None)
        self.protected_ids.discard(asset_id)
        self._unverified_sidecars.pop(asset_id, None)
        self.pending_deletions.discard(asset_id)
        # Keep this pass's conservative ownership index. Rebuilding after each
        # deletion would rescan the entire mirror and could reuse a removed inode.

    def validate_generation(self) -> None:
        """Validate before any deletion, not just before saving the next generation."""
        if not self.active_ids:
            raise ValueError("refusing an empty active-library generation")

    def commit_generation(self) -> None:
        self.validate_generation()
        next_generation = self.generation + 1
        self.absent_since = {
            asset_id: self.absent_since.get(asset_id, next_generation)
            for asset_id in self.files.keys() - self.active_ids
        }
        self._retire(
            {
                asset_id
                for asset_id, since in self.absent_since.items()
                if next_generation - since + 1 >= self.retention_generations
            }
        )
        self.previous_active_ids = set(self.active_ids)
        self.generation = next_generation

    def reconcile_missing(self) -> None:
        """Forget vanished assets and finish accounting for interrupted deletions."""
        self.pending_deletions.difference_update(self.active_ids)
        gone = set()
        missing_pending_paths: set[str] = set()
        for asset_id in self.files.keys() - self.active_ids:
            paths = self._claimed_paths(asset_id)
            missing = {relative for relative in paths if self._file_identity(relative) is None}
            if len(missing) == len(paths):
                gone.add(asset_id)
            elif asset_id in self.pending_deletions and missing:
                for relative in missing:
                    self.files[asset_id].pop(relative, None)
                missing_pending_paths.update(missing)
        if missing_pending_paths:
            self.protected_ids.update(
                asset_id
                for asset_id in self.files
                if missing_pending_paths.intersection(self._claimed_paths(asset_id))
            )
            self.invalidate_ownership()
        self._retire(gone)

    def _retire(self, ids: set[str]) -> None:
        if not ids:
            return
        retired_paths = {relative for asset_id in ids for relative in self._claimed_paths(asset_id)}
        retired_identities = {
            identity
            for relative in retired_paths
            if (identity := self._file_identity(relative)) is not None
        }
        # Retiring a claim must never make another owner newly eligible to delete.
        for asset_id in self.files.keys() - ids:
            if any(
                relative in retired_paths
                or (retired_identities and self._file_identity(relative) in retired_identities)
                for relative in self._claimed_paths(asset_id)
            ):
                self.protected_ids.add(asset_id)
        for asset_id in ids:
            self.forget(asset_id)
        self.invalidate_ownership()

    def mark_deletions_pending(self, ids: Iterable[str]) -> None:
        new = set(ids) - self.pending_deletions
        if new:
            self.pending_deletions.update(new)
            # Keep the previous full inventory intact, and persist the preflight
            # before unlinking any path so an interruption can be reconciled.
            self.save()

    def record_deleted_path(self, asset_id: str, path: str) -> None:
        paths = self.files[asset_id]
        del paths[self._relative(path)]
        if not paths:
            self.forget(asset_id)

    def recorded(self, filename: str) -> tuple[str, FileRecord] | None:
        """The asset ID and fingerprint recorded for a local file, or None if it isn't in the record."""
        try:
            relative = self._relative(filename)
        except ValueError:
            return None
        for asset_id, records in self.files.items():
            if relative in records:
                return asset_id, records[relative]
        return None

    def _relative(self, filename: str) -> str:
        absolute = Path(os.path.abspath(filename))
        for root, resolved in sorted(self._roots.items(), key=lambda item: -len(item[0].parts)):
            try:
                path = resolved / absolute.relative_to(root)
            except ValueError:
                continue
            break
        else:
            path = absolute
            if not any(path.is_relative_to(root) for root in self._resolved_roots):
                raise ValueError(f"path outside auto-delete directory: {path}")
        relative = str(path.relative_to(self.root) if path.is_relative_to(self.root) else path)
        self._local_path(relative)
        return relative

    def save(self) -> None:
        if not self.previous_active_ids or self.generation < 1:
            raise ValueError("cannot save without a complete active-library generation")
        if self.path.is_symlink():
            raise ValueError("manifest must not be a symbolic link")
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.VERSION,
            "scope": self.scope,
            "files": self.files,
            "generation": self.generation,
            "previous_active_ids": sorted(self.previous_active_ids),
            "absent_since": self.absent_since,
            "protected_ids": sorted(self.protected_ids.union(self._unverified_sidecars)),
            "pending_deletions": sorted(self.pending_deletions),
        }
        for key, owners in (
            ("unverified_sidecars", self._unverified_sidecars.keys() - self.protected_ids),
            ("protected_sidecars", self._unverified_sidecars.keys() & self.protected_ids),
        ):
            if owners:
                payload[key] = {owner: sorted(self._unverified_sidecars[owner]) for owner in owners}
        fd, temporary = tempfile.mkstemp(
            prefix=".icloudpd-autodelete.", suffix=".part", dir=self.root
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(payload, file, sort_keys=True)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
            # mkstemp creates a private file, and replace happens after closing it
            # so Windows can replace the manifest too. Windows can't fsync a directory.
            if sys.platform != "win32":
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            if self._xmp_log_file is not None:
                self._xmp_log_file.close()
                self._xmp_log_file = None
            self._xmp_log.unlink(missing_ok=True)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
