"""In-process serialization and atomic repository writes for DuckDB.

A lock is shared by every repository instance opening the same database path.
The complete operation, including registration and result fetching, is protected.
Nested mutation helpers participate in the outer transaction.
"""
from __future__ import annotations

from functools import wraps
from pathlib import Path
import threading

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def database_lock(path):
    key = str(Path(path).resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def serialized_repository(cls):
    original_init = cls.__init__

    @wraps(original_init)
    def init(self, *args, **kwargs):
        db_path = args[0] if args else kwargs.get('db_path', kwargs.get('path'))
        if db_path is None:
            raise TypeError('repository database path is required')
        self._operation_lock = database_lock(db_path)
        self._transaction_depth = 0
        with self._operation_lock:
            original_init(self, *args, **kwargs)
    cls.__init__ = init

    def wrap(name, method):
        mutation = name.startswith(('replace_', 'upsert_', 'insert_', 'append_', 'mark_', 'delete_', 'create_', 'finish_'))

        @wraps(method)
        def guarded(self, *args, **kwargs):
            with self._operation_lock:
                outer = mutation and self._transaction_depth == 0
                if outer:
                    self.conn.execute('BEGIN TRANSACTION')
                if mutation:
                    self._transaction_depth += 1
                try:
                    result = method(self, *args, **kwargs)
                    if outer:
                        self.conn.execute('COMMIT')
                    return result
                except BaseException:
                    if outer:
                        try:
                            self.conn.execute('ROLLBACK')
                        except Exception:
                            pass
                    raise
                finally:
                    if mutation:
                        self._transaction_depth -= 1
        return guarded

    for name, method in list(vars(cls).items()):
        if not name.startswith('_') and callable(method):
            setattr(cls, name, wrap(name, method))
    return cls
