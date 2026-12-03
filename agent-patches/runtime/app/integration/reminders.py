"""Agent ReminderStore contract backed by the web application's PostgreSQL rows."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app.reminders.schemas import Reminder, parse_aware_datetime
from app.reminders.storage import ReminderConflictError

TAIPEI = ZoneInfo('Asia/Taipei')


def next_time(value, recurrence):
    # Taiwan has no DST; preserve local wall time for the supported schedules.
    return value.astimezone(TAIPEI) + timedelta(days=1 if recurrence == 'daily' else 7)


def local_iso(value):
    # The reminder tools word a time in the offset it is stored with, as the SQLite store keeps it.
    # PostgreSQL hands back UTC: 「明天下午三點」 was confirmed as 「早上 7:00」 (2026-11-17).
    return value.astimezone(TAIPEI).isoformat()


class PostgresReminderStore:
    def __init__(self, database, senior_id):
        self.database, self.senior_id = database, senior_id

    def initialize(self):
        pass  # Alembic owns schema installation.

    def _transaction(self):
        return self.database.transaction(self.senior_id)

    @staticmethod
    def _reminder(row):
        status = row['status']
        resolved = status in {'completed', 'cancelled'}
        return Reminder(
            id=row['id'], title=row['title'],
            remind_at=local_iso(row['snoozed_until'] or row['scheduled_at']),
            status='cancelled' if resolved else 'failed' if status == 'missed' else 'active',
            created_at=row['created_at'].isoformat(),
            resolved_at=row['updated_at'].isoformat() if resolved else None,
            resolution=status if resolved else None,
            revision=int(row['updated_at'].timestamp() * 1000000),
            recurrence=row.get('recurrence') or 'none', series_id=row.get('series_id'),
            occurrence_at=local_iso(row['scheduled_at']),
            recurrence_active=bool(row.get('series_active')),
        )

    def _get(self, raw, identifier, *, lock=False):
        row = raw.execute(
            'SELECT r.*,s.recurrence,s.active AS series_active FROM public.reminders r '
            'LEFT JOIN public.reminder_series s ON s.id=r.series_id AND s.senior_id=r.senior_id '
            'WHERE r.id=%s AND r.senior_id=%s' + (' FOR UPDATE OF r' if lock else ''),
            (identifier, self.senior_id),
        ).fetchone()
        return self._reminder(row) if row else None

    def get(self, identifier):
        with self._transaction() as conn:
            return self._get(conn.raw, identifier)

    def _create(self, raw, title, when, series_id=None):
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
            raise ValueError('提醒內容需為 1 至 100 字')
        if when.tzinfo is None:
            raise ValueError('提醒時間缺少時區')
        row = raw.execute(
            "INSERT INTO public.reminders (senior_id,reminder_type,title,scheduled_at,status,series_id) "
            "VALUES (%s,'other',%s,%s,'pending',%s) RETURNING id",
            (self.senior_id, title.strip(), when, series_id),
        ).fetchone()
        return self._get(raw, row['id'])

    def create(self, title, remind_at, *, now=None):
        with self._transaction() as conn:
            return self._create(conn.raw, title, remind_at)

    def list(self, *, status=None, limit=500):
        with self._transaction() as conn:
            query = 'SELECT id FROM public.reminders WHERE senior_id=%s'
            parameters = [self.senior_id]
            if status == 'active':
                query += " AND status IN ('pending','snoozed')"
            elif status:
                query += ' AND status=%s'
                parameters.append(status)
            rows = conn.raw.execute(query + ' ORDER BY scheduled_at,id LIMIT %s', (*parameters, limit)).fetchall()
            return [self._get(conn.raw, row['id']) for row in rows]

    def management_cursor_page(self, *, scope='pending', **kwargs):
        with self._transaction() as conn:
            predicate = 'senior_id=%s'
            if scope == 'pending':
                predicate += " AND status IN ('pending','snoozed')"
            total = conn.raw.execute('SELECT count(*) AS count FROM public.reminders WHERE ' + predicate,
                                     (self.senior_id,)).fetchone()['count']
            ids = conn.raw.execute('SELECT id FROM public.reminders WHERE ' + predicate +
                                   ' ORDER BY scheduled_at,id LIMIT 500', (self.senior_id,)).fetchall()
            rows = [self._get(conn.raw, item['id']) for item in ids]
            return {'rows': rows, 'total': total, 'next_cursor': 'more' if total > len(rows) else None}

    @staticmethod
    def _check(current, expected_remind_at=None, expected_status=None, expected_revision=None):
        if current is None or current.status != 'active':
            raise ReminderConflictError('提醒已完成、取消或變更，請重新查詢')
        if expected_remind_at is not None and parse_aware_datetime(current.remind_at, field_name='time') != parse_aware_datetime(expected_remind_at, field_name='time'):
            raise ReminderConflictError('提醒時間已變更，請重新查詢')
        if expected_status is not None and current.status != expected_status:
            raise ReminderConflictError('提醒狀態已變更')
        if expected_revision is not None and current.revision != expected_revision:
            raise ReminderConflictError('提醒版本已變更')

    def reschedule(self, identifier, remind_at, *, expected_remind_at=None, expected_status=None,
                   expected_revision=None, now=None):
        with self._transaction() as conn:
            current = self._get(conn.raw, identifier, lock=True)
            self._check(current, expected_remind_at, expected_status, expected_revision)
            conn.raw.execute(
                'UPDATE public.reminders SET scheduled_at=%s,snoozed_until=NULL,updated_at=clock_timestamp() '
                'WHERE id=%s AND senior_id=%s', (remind_at, identifier, self.senior_id))
            # Supersede pending notifications for the old time.
            conn.raw.execute("UPDATE public.reminder_notifications SET action='snoozed',action_at=now() "
                             "WHERE reminder_id=%s AND senior_id=%s AND action='notified'", (identifier, self.senior_id))
            return self._get(conn.raw, identifier)

    def resolve(self, identifier, operation, *, expected_remind_at, expected_status,
                expected_revision=None, expected_title=None, now=None):
        if operation not in {'cancel','complete'}:
            raise ValueError('Unsupported reminder action')
        with self._transaction() as conn:
            current = self._get(conn.raw, identifier, lock=True)
            self._check(current, expected_remind_at, expected_status, expected_revision)
            if expected_title is not None and current.title != expected_title:
                raise ReminderConflictError('提醒內容已變更')
            status = 'cancelled' if operation == 'cancel' else 'completed'
            conn.raw.execute('UPDATE public.reminders SET status=%s,updated_at=clock_timestamp() '
                             'WHERE id=%s AND senior_id=%s', (status, identifier, self.senior_id))
            conn.raw.execute("UPDATE public.reminder_notifications SET action=%s,action_at=now() "
                             "WHERE reminder_id=%s AND senior_id=%s AND action='notified'",
                             ('skipped' if operation == 'cancel' else 'completed', identifier, self.senior_id))
            return self._get(conn.raw, identifier)

    def manage_schedule(self, operation, values, *, now=None):
        if not values.get('confirm'):
            raise ValueError('請先確認提醒操作')
        request_id = values['request_id']
        fingerprint = hashlib.sha256(json.dumps([operation, values], sort_keys=True).encode()).hexdigest()
        with self._transaction() as conn:
            raw = conn.raw
            cached = raw.execute('SELECT fingerprint,result FROM schedule_requests WHERE request_id=%s', (request_id,)).fetchone()
            if cached:
                if cached['fingerprint'] != fingerprint:
                    raise ValueError('提醒請求識別碼已用於其他操作')
                return cached['result']
            affected = []
            current = None
            if operation != 'create':
                current = self._get(raw, values['id'], lock=True)
                self._check(current, expected_revision=values.get('expected_revision'))
                if not current.series_id:
                    raise ValueError('找不到重複提醒')
                raw.execute('SELECT id FROM public.reminder_series WHERE id=%s AND senior_id=%s FOR UPDATE',
                            (current.series_id, self.senior_id))
                rows = raw.execute("UPDATE public.reminders SET status='cancelled',updated_at=clock_timestamp() "
                    "WHERE senior_id=%s AND series_id=%s AND status IN ('pending','snoozed') RETURNING id",
                    (self.senior_id, current.series_id)).fetchall()
                affected = [row['id'] for row in rows]
                raw.execute("UPDATE public.reminder_notifications SET action='skipped',action_at=now() "
                            "WHERE senior_id=%s AND reminder_id=ANY(%s) AND action='notified'",
                            (self.senior_id, affected))
                raw.execute('UPDATE public.reminder_series SET active=false WHERE id=%s AND senior_id=%s',
                            (current.series_id, self.senior_id))
            if operation in {'create','edit'}:
                recurrence = values.get('recurrence', 'none')
                if recurrence not in {'none','daily','weekly'}:
                    raise ValueError('不支援這種重複週期')
                when = parse_aware_datetime(values['remind_at'], field_name='remind_at')
                series = None
                if recurrence != 'none':
                    series = raw.execute('INSERT INTO public.reminder_series (senior_id,title,recurrence,next_at) '
                        'VALUES (%s,%s,%s,%s) RETURNING id',
                        (self.senior_id, values['title'], recurrence, next_time(when, recurrence))).fetchone()['id']
                reminder = self._create(raw, values['title'], when, series)
            elif operation == 'stop_series':
                reminder = self._get(raw, current.id)
            else:
                raise ValueError('Unsupported schedule action')
            result = {'reminder': reminder.to_dict(), 'affected_ids': affected}
            raw.execute('INSERT INTO schedule_requests (request_id,fingerprint,result) VALUES (%s,%s,%s)',
                        (request_id, fingerprint, Jsonb(result)))
            return result

    def mark_schedule_synced(self, request_id):
        pass  # Memory links are committed by AgentTextSession in this same PostgreSQL.

    def resolved_reminders(self):
        return [row for row in self.list() if row.resolved_at is not None or row.status == 'failed']
