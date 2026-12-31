"""Refuse writes to another account's files, in any process that is not onshore.

Onshore's own files are always refused. Shared data (the rest of ``../input`` and ``../database``) is refused
while the onshore server runs, and allowed when this server does the shared work (``settings/account.py``).
A path that was missed when the accounts were split raises ``PermissionError`` instead of silently
overwriting an onshore book.

It hooks Python's audit events (open, rename, remove, mkdir) and, because pyarrow opens files in C++ where no
event is raised, the two pyarrow parquet writers. It is a safety net against mistakes, not a security
boundary: another native writer would get past it.
"""
import os
import sys

from settings.account import SHARED_WORK_MESSAGE

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


class AccountWriteError(PermissionError):
    pass


def _norm(path) -> str:
    # casefold: macOS and Windows file systems ignore case
    return os.path.realpath(os.fsdecode(path)).casefold()


def _inside(path: str, roots) -> bool:
    return any(path == r or path.startswith(r + os.sep) for r in roots)


def make_check(protected, allowed, private=(), shared_work=lambda: False):
    """``private`` are path prefixes that stay refused while ``shared_work()`` is true."""
    protected = [_norm(p) for p in protected]
    allowed = [_norm(p) for p in allowed]
    private = tuple(_norm(p) for p in private)

    def check(path):
        if not isinstance(path, (str, bytes, os.PathLike)):   # an open file descriptor or a buffer
            return
        p = _norm(path)
        if _inside(p, protected) and not _inside(p, allowed):
            name = os.path.basename(os.fsdecode(path))
            if p.startswith(private):
                raise AccountWriteError(f'Refused: {name} belongs to another account.')
            if not shared_work():
                raise AccountWriteError(f'{SHARED_WORK_MESSAGE} ({name})')

    return check


def install(protected, allowed, private=(), shared_work=lambda: False):
    check = make_check(protected, allowed, private, shared_work)

    def hook(event, args):
        if event == 'open':
            path, mode, flags = args
            writes = any(c in mode for c in 'wax+') if isinstance(mode, str) else bool(flags & _WRITE_FLAGS)
            if writes:
                check(path)
        elif event == 'os.rename':
            check(args[0])
            check(args[1])
        elif event in ('os.remove', 'os.rmdir', 'os.truncate', 'shutil.rmtree'):
            check(args[0])
        elif event == 'os.mkdir':
            # mkdir(exist_ok=True) on a folder that is already there changes nothing
            if not os.path.isdir(args[0]):
                check(args[0])
        elif event in ('os.link', 'os.symlink'):
            check(args[1])

    sys.addaudithook(hook)
    _guard_pyarrow(check)


def _guard_pyarrow(check):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        return
    write_table, writer_init = pq.write_table, pq.ParquetWriter.__init__

    def guarded_write_table(table, where, *args, **kwargs):
        check(where)
        return write_table(table, where, *args, **kwargs)

    def guarded_writer_init(self, where, *args, **kwargs):
        check(where)
        writer_init(self, where, *args, **kwargs)

    pq.write_table = guarded_write_table
    pq.ParquetWriter.__init__ = guarded_writer_init
