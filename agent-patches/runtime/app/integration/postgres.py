"""PostgreSQL adapters for the existing, verified Agent storage operations.

Only the small SQL dialect used by these stores is adapted. Schema changes are
owned by the web backend's Alembic migration, never by model/runtime requests.
Every transaction sets a server-supplied senior ID; forced PostgreSQL RLS also
protects statements that do not contain an explicit senior predicate.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3

import psycopg
from psycopg.rows import dict_row

from app.memory.storage import MemoryStore
from app.health.storage import HealthObservationStore
from app.personalization.storage import PersonalizationStore
from app.decision_trace.storage import DecisionTraceStore


class Row(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class Result:
    def __init__(self, rows=(), *, rowcount=0, lastrowid=None):
        self.rows = iter(Row(row) for row in rows)
        self.rowcount, self.lastrowid = rowcount, lastrowid

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class Connection:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, statement, parameters=()):
        query = statement.strip().rstrip(';')
        # These calls exist in the shared stores for SQLite's legacy schema.
        # The integration schema is installed/versioned by Alembic instead.
        if re.match(r'CREATE (?:TABLE|INDEX) IF NOT EXISTS ', query, re.I):
            return Result()
        if query == 'BEGIN IMMEDIATE':
            return Result()  # transaction already holds this senior's advisory lock
        if 'sqlite_master' in query:
            if any(f"name='{name}'" in query.replace(' ', '') for name in ('health_observations', 'memory_settings', 'memory_care_state')):
                return Result([{'exists': 1}])
            raise ValueError('Unsupported legacy schema inspection')
        if re.match(r'PRAGMA|ALTER |DROP ', query, re.I):
            raise ValueError('Agent schema changes must use Alembic')
        ignore = bool(re.match(r'INSERT OR IGNORE', query, re.I))
        query = re.sub(r'^INSERT OR IGNORE', 'INSERT', query, flags=re.I)
        query = re.sub(r'\browid\b', 'turn_id', query)
        query = query.replace('%', '%%').replace('?', '%s')
        if ignore:
            query += ' ON CONFLICT DO NOTHING'
        inserted = re.match(r'INSERT INTO\s+(memories|health_observations|personalization_interactions)\b', query, re.I)
        if inserted:
            query += ' RETURNING id'
        try:
            cursor = self.raw.execute(query, parameters or None)
            rows = cursor.fetchall() if cursor.description else []
            return Result(rows, rowcount=cursor.rowcount,
                          lastrowid=rows[0]['id'] if inserted and rows else None)
        except psycopg.Error as exc:
            # Existing tool/runtime failure handlers understand this storage
            # error type. Do not expose SQL, evidence, or connection credentials.
            raise sqlite3.DatabaseError('PostgreSQL storage operation failed') from exc

    def executemany(self, statement, parameters):
        count = 0
        for values in parameters:
            count += max(0, self.execute(statement, values).rowcount)
        return Result(rowcount=count)

    def executescript(self, script):
        for statement in script.split(';'):
            if statement.strip():
                self.execute(statement)


class Database:
    def __init__(self, dsn: str):
        self.dsn = dsn.replace('postgresql+psycopg://', 'postgresql://', 1)

    @contextmanager
    def transaction(self, senior_id: int):
        if type(senior_id) is not int or senior_id < 1:
            raise ValueError('A verified senior identity is required')
        with psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=5, options='-c timezone=UTC') as raw:
            raw.execute("SELECT set_config('vocare.senior_id', %s, true)", (str(senior_id),))
            raw.execute("SET LOCAL search_path TO vocare_agent, public")
            # Serialize short storage transactions, including read/modify/write
            # personalization updates. Never hold this lock during model calls.
            raw.execute('SELECT pg_advisory_xact_lock(86741, %s)', (senior_id,))
            yield Connection(raw)


class Store:
    def __init__(self, database: Database, senior_id: int):
        self.database, self.senior_id = database, senior_id
        # Compatibility metadata only; no file is opened or created.
        self.db_path = Path('postgresql-agent-state')

    def _connect(self):
        return self.database.transaction(self.senior_id)

    def initialize(self, **kwargs):
        # Fail if migrations have not run. No runtime DDL privileges required.
        with self._connect() as connection:
            connection.execute('SELECT 1 FROM memory_settings LIMIT 1')


class PostgresMemoryStore(Store, MemoryStore):
    def transaction(self):
        return self._connect()

    def initialize(self, *, now=None):
        with self.transaction() as connection:
            connection.execute('INSERT OR IGNORE INTO memory_settings (id,enabled) VALUES (1,1)')
            self.ensure_suppression_key(connection)
            return self.expire_active(now=now, connection=connection)


class PostgresHealthStore(Store, HealthObservationStore):
    pass


class PostgresPersonalizationStore(Store, PersonalizationStore):
    pass


class PostgresTraceStore(Store, DecisionTraceStore):
    pass
