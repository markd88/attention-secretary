"""Explicit user stop is persistent, but keeps read-only UI reachable until shutdown."""
from __future__ import annotations
import asyncio
import json
from attention.runtime.store import encode

KEY="background_user_stopped"


def stop_state(host):
    with host.store.transaction() as db:
        row=db.execute("SELECT value_json FROM settings WHERE key=?",(KEY,)).fetchone()
    return json.loads(row[0]) if row else {"stopped":False,"confirmed":False}


def stopped(host):
    return stop_state(host).get("stopped") is True


def clear_stop(host,actor):
    if actor.kind!="user":raise PermissionError("Only an explicit user start may clear stop")
    with host.store.transaction() as db:db.execute("DELETE FROM settings WHERE key=?",(KEY,))


async def stop_work(host):
    """Fence new launches first; then stop only registered owned processes."""
    host.supervisor.user_stopping=True
    with host.store.transaction() as db:
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(KEY,encode({"stopped":True,"at":host.clock.now().isoformat()})))
    try:
        with host.store.transaction() as db:
            # Fence the executions before Stop hooks can change their state to idle.
            active_goals={row[0] for row in db.execute("SELECT goal_id FROM runs WHERE state IN ('queued','running') AND role='worker'")}
            for execution in host.executions.iter_all():
                if execution["mode"]=="managed" and (execution["state"]=="running" or execution["goal_id"] in active_goals):
                    db.execute("UPDATE executions SET state='stopped' WHERE execution_id=?",(execution["execution_id"],))
                    if execution["goal_id"]:
                        db.execute("UPDATE goal_contracts SET state='paused',fence=fence+1 WHERE goal_id=? AND state='active'",(execution["goal_id"],))
                        db.execute("UPDATE task_grants SET revoked_at=? WHERE goal_id=? AND revoked_at IS NULL",(host.clock.now().isoformat(),execution["goal_id"]))
        host.terminals.close_now()
        await asyncio.wait_for(host.supervisor.stop_all(),timeout=15)
        if any(t.alive() for t in host.terminals.terminals.values()) or host.supervisor.process_registry.active_run_ids():
            raise PermissionError("Owned processes are not confirmed stopped")
    except Exception:
        # Retain stop intent even when failure interrupts shutdown; never auto-restart.
        raise PermissionError("Background stop not confirmed") from None
    with host.store.transaction() as db:
        db.execute("UPDATE settings SET value_json=? WHERE key=?",(encode({"stopped":True,"confirmed":True,"at":host.clock.now().isoformat()}),KEY))
    return {"status":"stopped","work_stopped":True,"stop_confirmed":True}
