"""Write output files without ever following a symlink.

SafeDir opens the output folder once (refusing a symlink or a folder someone else owns) and does
every later step relative to that open folder:

- new files are created under random names with O_CREAT | O_EXCL | O_NOFOLLOW, so a name planted in
  advance, symlink or not, is never opened;
- a finished file is moved onto its final name with os.replace, which swaps the folder entry and never
  writes through an existing file or link, and only after checking the final name is not a symlink;
- old outputs are removed with unlink, which removes a link itself, never its target.

On systems without dir_fd support (Windows) it falls back to the same checks on paths.
"""
import os
import secrets
import stat

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_USE_DIR_FD = {os.open, os.stat, os.unlink, os.replace} <= os.supports_dir_fd and bool(_NOFOLLOW)


class UnsafeOutput(OSError):
    """The output folder or one of its names is a symlink, or isn't ours."""


class SafeDir:
    def __init__(self, path, create=True):
        self.path = path
        if os.path.islink(path):
            raise UnsafeOutput(f"{path} is a symlink; give the real folder")
        if create:
            os.makedirs(path, exist_ok=True)
        if _USE_DIR_FD:
            try:
                self.fd = os.open(path, os.O_RDONLY | _DIRECTORY | _NOFOLLOW)
            except OSError as err:
                raise UnsafeOutput(f"can't open {path} as a real folder: {err}") from err
            st = os.fstat(self.fd)
        else:
            self.fd = None
            st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode):
            self.close()
            raise UnsafeOutput(f"{path} is not a folder")
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            self.close()
            raise UnsafeOutput(f"{path} is owned by another user")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- helpers that never follow a link ---
    def _kw(self):
        return {"dir_fd": self.fd} if self.fd is not None else {}

    def _where(self, name):
        return name if self.fd is not None else os.path.join(self.path, name)

    def lstat(self, name):
        try:
            return os.stat(self._where(name), follow_symlinks=False, **self._kw())
        except FileNotFoundError:
            return None

    def remove(self, name):
        """Remove a file or link by name. A folder of that name is an error."""
        st = self.lstat(name)
        if st is None:
            return
        if stat.S_ISDIR(st.st_mode):
            raise UnsafeOutput(f"{os.path.join(self.path, name)} is a folder, not an output file")
        os.unlink(self._where(name), **self._kw())

    def names(self):
        return os.listdir(self.fd if self.fd is not None else self.path)

    def _create_temp(self):
        for _ in range(100):
            name = f".pariksha-{secrets.token_hex(8)}.tmp"
            try:
                fd = os.open(self._where(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o644,
                             **self._kw())
                return name, fd
            except FileExistsError:
                continue
        raise UnsafeOutput(f"could not create a temporary file in {self.path}")

    def write(self, name, text):
        """Write text to name as a whole new file."""
        tmp, fd = self._create_temp()
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            st = self.lstat(name)
            if st is not None and not stat.S_ISREG(st.st_mode):
                kind = "a symlink" if stat.S_ISLNK(st.st_mode) else "not a regular file"
                raise UnsafeOutput(f"{os.path.join(self.path, name)} is {kind}; not replacing it")
            if self.fd is not None:
                os.replace(tmp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            else:
                os.replace(self._where(tmp), self._where(name))
        except BaseException:
            try:
                os.unlink(self._where(tmp), **self._kw())
            except OSError:
                pass
            raise

    def probe(self):
        """Check the folder is writable without touching any existing name."""
        tmp, fd = self._create_temp()
        os.close(fd)
        os.unlink(self._where(tmp), **self._kw())

    def remove_stale_temps(self, legacy_names=()):
        for name in self.names():
            if (name.startswith(".pariksha-") and name.endswith(".tmp")) or name in legacy_names:
                self.remove(name)
