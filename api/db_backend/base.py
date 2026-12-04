import os
import queue
import threading
import time

from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.mysql.base import DatabaseWrapper as MySQLDatabaseWrapper
from django.utils.asyncio import async_unsafe

_POOL_LOCK = threading.Lock()
_POOLS = {}


def _get_pool(key, max_size):
    with _POOL_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = queue.LifoQueue(maxsize=max_size)
            _POOLS[key] = pool
        return pool


def _close_quietly(conn):
    try:
        conn.close()
    except Exception:
        pass


class DatabaseWrapper(MySQLDatabaseWrapper):
    """
    MySQL/TiDB DatabaseWrapper with an ASGI-safe LIFO connection pool.

    Django's ASGIHandler creates a new asgiref ThreadSensitiveContext per HTTP
    request, which prevents built-in CONN_MAX_AGE from reusing connections across
    requests. By checking out a pooled PyMySQL TLS connection in
    get_new_connection() and returning it cleanly in _close() (when CONN_MAX_AGE=0
    runs at request_finished), consecutive ASGI requests reuse the same TLS session.
    """

    def _pool_key(self, conn_params=None):
        params = conn_params or self.get_connection_params()
        return (
            self.alias,
            params.get("host"),
            params.get("port"),
            params.get("database") or params.get("db"),
            params.get("user"),
        )

    def _pool_max_age(self):
        return int(os.getenv("DB_CONN_MAX_AGE", "180"))

    def _pool_max_size(self):
        return int(os.getenv("DB_POOL_MAX_SIZE", "10"))

    def _pool_ping_interval(self):
        return float(os.getenv("DB_POOL_PING_INTERVAL", "15"))

    @async_unsafe
    def get_new_connection(self, conn_params):
        max_age = self._pool_max_age()
        if max_age > 0:
            pool = _get_pool(self._pool_key(conn_params), self._pool_max_size())
            ping_interval = self._pool_ping_interval()
            now = time.monotonic()

            while True:
                try:
                    conn, created_at, last_used = pool.get_nowait()
                except queue.Empty:
                    break

                if (now - created_at) > max_age or getattr(conn, "_closed", True) or getattr(conn, "_sock", None) is None:
                    _close_quietly(conn)
                    continue

                if (now - last_used) > ping_interval:
                    try:
                        conn.ping(reconnect=False)
                    except Exception:
                        _close_quietly(conn)
                        continue

                conn._django_pooled_reused = True
                return conn

        conn = super().get_new_connection(conn_params)
        conn._django_pooled_created_at = time.monotonic()
        conn._django_pooled_reused = False
        return conn

    def _set_autocommit(self, autocommit):
        if getattr(self.connection, "_django_pooled_reused", False):
            try:
                if bool(self.connection.get_autocommit()) == bool(autocommit):
                    return
            except Exception:
                pass
        super()._set_autocommit(autocommit)

    def init_connection_state(self):
        if getattr(self.connection, "_django_pooled_reused", False):
            # Session-level variables (SQL_AUTO_IS_NULL, isolation level) were already
            # configured when this physical connection was originally created.
            BaseDatabaseWrapper.init_connection_state(self)
            self.connection._django_pooled_reused = False
            return
        super().init_connection_state()

    def _close(self):
        conn = self.connection
        if conn is None:
            return

        max_age = self._pool_max_age()
        now = time.monotonic()
        created_at = getattr(conn, "_django_pooled_created_at", 0)
        reusable = (
            max_age > 0
            and not self.errors_occurred
            and not self.needs_rollback
            and not self.in_atomic_block
            and not getattr(conn, "_closed", True)
            and getattr(conn, "_sock", None) is not None
            and (now - created_at) <= max_age
        )

        if reusable:
            try:
                if not conn.get_autocommit():
                    conn.rollback()
                    conn.autocommit(True)
                pool = _get_pool(self._pool_key(), self._pool_max_size())
                pool.put_nowait((conn, created_at, now))
                return
            except Exception:
                pass

        with self.wrap_database_errors:
            return conn.close()
