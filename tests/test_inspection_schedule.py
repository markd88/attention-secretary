from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
import pytest
from attention.inspection_schedule import InspectionSchedule, ScheduleConfig
from attention.runtime.store import RuntimeStore
from attention.daemon import build_host
from attention.contracts import RuntimeSettings,ActorContext
from attention.runtime.inbox import Inbox
from factories import FakeClock


def test_saver_night_and_morning_daily_dst_slots(store):
    clock=FakeClock(datetime(2026,3,7,7,0,tzinfo=timezone.utc)) # 23:00 local
    schedule=InspectionSchedule(store,clock)
    schedule.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    assert schedule.enqueue_due()==[]
    clock.advance(10*3600) # 09:00 local
    assert len(schedule.enqueue_due())==1
    assert schedule.enqueue_due()==[]
    clock.advance(86400-3600) # next 09:00 across DST
    assert len(schedule.enqueue_due())==1
    assert schedule.enqueue_due()==[]
    clock.advance(13*3600) # 22:00 local
    assert schedule.enqueue_due()==[]


def test_long_sleep_coalesces_and_reopen_does_not_repeat(store,case):
    clock=FakeClock(datetime(2026,11,23,17,tzinfo=timezone.utc))
    schedule=InspectionSchedule(store,clock)
    schedule.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    assert len(schedule.enqueue_due())==1
    clock.advance(10*86400)
    assert len(schedule.enqueue_due())==1
    assert schedule.enqueue_due()==[]
    again=InspectionSchedule(store,clock)
    assert again.enqueue_due()==[]
    schedule.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    assert schedule.enqueue_due()==[]


def test_ordinary_legacy_timer_preserved_and_mode_switch_no_user_loss(case):
    host=build_host(case.paths,RuntimeSettings())
    schedule=InspectionSchedule(host.store,host.clock)
    from attention.goals.secretary import PERIODIC_KEY
    try:
        assert schedule.config().mode=="ordinary"
        with host.store.transaction() as db:assert db.execute("SELECT state FROM timers WHERE dedupe_key=?",(PERIODIC_KEY,)).fetchone()[0]=="pending"
        source=Inbox(host.store).receive_user_message("synthetic user",ActorContext(kind="user",actor_id="ui"))
        schedule.configure(ScheduleConfig(mode="saver",timezone="UTC"))
        with host.store.transaction() as db:assert db.execute("SELECT state FROM timers WHERE dedupe_key=?",(PERIODIC_KEY,)).fetchone()[0]=="cancelled"
        assert source in [e.event_id for e in host.store.pending()]
        schedule.configure(ScheduleConfig(mode="ordinary",timezone="UTC"))
        with host.store.transaction() as db:assert db.execute("SELECT state FROM timers WHERE dedupe_key=?",(PERIODIC_KEY,)).fetchone()[0]=="pending"
    finally:host.store.close()


def test_saver_clears_stale_unclaimed_routine_at_night_but_keeps_user_input(store):
    from attention.contracts import RuntimeEvent
    from attention.goals.secretary import PERIODIC_PURPOSE
    clock=FakeClock(datetime(2026,11,24,7,tzinfo=timezone.utc))
    service=InspectionSchedule(store,clock);service.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    event=RuntimeEvent(event_id="old-routine",source="timer",source_key="old-routine",kind="timer.due",goal_id="__office__",created_at=clock.now(),payload={"purpose":PERIODIC_PURPOSE})
    store.ingest(event,ActorContext(kind="host",actor_id="scheduler"))
    user=Inbox(store).receive_user_message("user remains",ActorContext(kind="user",actor_id="ui"))
    assert service.enqueue_due()==[]
    assert [x.event_id for x in store.pending()]==[user]


def test_back_and_forth_timezone_does_not_reingest_previous_slot(store):
    clock=FakeClock(datetime(2026,11,23,18,tzinfo=timezone.utc))
    service=InspectionSchedule(store,clock)
    service.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    assert len(service.enqueue_due())==1
    service.configure(ScheduleConfig(mode="saver",timezone="UTC"))
    assert len(service.enqueue_due())==1
    service.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    assert service.enqueue_due()==[]


def test_offline_loop_keeps_saver_clock_and_night_suppression(case):
    import asyncio
    from types import SimpleNamespace
    from attention.daemon import step
    from attention.goals.secretary import PERIODIC_PURPOSE
    host=build_host(case.paths,RuntimeSettings())
    clock=FakeClock(datetime(2026,11,23,17,tzinfo=timezone.utc))
    host.clock=clock
    host.inspection_schedule.configure(ScheduleConfig(mode="saver",timezone="America/Los_Angeles"))
    app=SimpleNamespace(state=SimpleNamespace(model_execution_enabled=False))
    try:
        asyncio.run(step(host,app))
        routines=[e for e in host.store.pending() if e.payload.get("purpose")==PERIODIC_PURPOSE]
        assert len(routines)==1 and routines[0].payload["morning"] is True
        assert host.terminals.terminals=={}
        clock.advance(14*3600)
        asyncio.run(step(host,app))
        assert not any(e.payload.get("purpose")==PERIODIC_PURPOSE for e in host.store.pending())
    finally:host.store.close()


@pytest.mark.parametrize("fields",[{"timezone":"no/such"},{"mode":"auto"},{"day_start":"22:00","day_end":"08:00"},{"interval_hours":0},{"morning_time":"23:00"}])
def test_invalid_schedule_rejected(fields):
    with pytest.raises(ValueError):ScheduleConfig(**fields)
