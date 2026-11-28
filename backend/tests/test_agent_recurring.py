"""Daily reminder materialization and cancellation use the existing public rows."""
import os
from datetime import datetime,timedelta,timezone

import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.models import Base,Senior,Reminder,ReminderSeries
from app.services import VoCareService


def test_repeating_reminder_materializes_once_and_ui_cancel_stops_future_occurrences():
    url=os.environ.get('TEST_DATABASE_URL')
    if not url:pytest.skip('Isolated PostgreSQL required')
    assert make_url(url).database.endswith('_test')
    engine=create_engine(url)
    Base.metadata.create_all(engine)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    now=datetime(2026,11,16,7,tzinfo=timezone.utc)
    with sessions.begin() as db:
        senior=Senior(name='重複提醒合成測試');db.add(senior);db.flush()
        senior_id=senior.id
        series=ReminderSeries(senior_id=senior_id,title='散步',recurrence='daily',next_at=now+timedelta(days=1))
        db.add(series);db.flush();series_id=series.id
        db.add(Reminder(senior_id=senior_id,reminder_type='other',title='散步',scheduled_at=now,status='pending',series_id=series_id))
    try:
        service=VoCareService(sessions)
        tomorrow=now+timedelta(days=1,minutes=5)
        service.process_due_reminders(tomorrow)
        service.process_due_reminders(tomorrow)
        rows=service.list_reminders(senior_id)
        assert len(rows)==2
        assert sum(row['scheduled_at']==now+timedelta(days=1) for row in rows)==1
        current=next(row for row in rows if row['status']=='pending')
        service.update_reminder(current['id'],{'status':'cancelled'})
        service.process_due_reminders(tomorrow+timedelta(days=2))
        assert len(service.list_reminders(senior_id))==2
        with sessions() as db:assert db.get(ReminderSeries,series_id).active is False
    finally:
        with sessions.begin() as db:db.delete(db.get(Senior,senior_id))
        engine.dispose()
