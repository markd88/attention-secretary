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


def resume_after_update(host, root) -> bool:
    """Updating stops the work before the app is replaced; the new version picks it up again as it starts.

    It is an update's stop when the installer finished putting the new app in place after the stop was made
    (installer-transaction.json at 'starting' or 'complete', written later than the stop). A stop the user made by
    quitting stays: nothing was installed after it. Returns whether the work was resumed."""
    from datetime import datetime
    from pathlib import Path
    state = stop_state(host)
    transaction = Path(root) / "installer-transaction.json"
    if not state.get("stopped") or not transaction.is_file():
        return False
    try:
        phase = json.loads(transaction.read_text(encoding="utf-8")).get("phase")
        stopped_at = datetime.fromisoformat(state["at"]).timestamp()
    except (ValueError, KeyError, TypeError, OSError):
        return False
    if phase not in {"starting", "complete"} or transaction.stat().st_mtime < stopped_at:
        return False
    with host.store.transaction() as db:
        db.execute("DELETE FROM settings WHERE key=?", (KEY,))
    return True


def clear_stop(host,actor):
    if actor.kind!="user":raise PermissionError("Only an explicit user start may clear stop")
    with host.store.transaction() as db:db.execute("DELETE FROM settings WHERE key=?",(KEY,))


def _unfinished(host,execution,answered):
    """Was this execution, whose process is about to be stopped, in the middle of something?"""
    capabilities=execution["capabilities"]
    if capabilities.get("initiative") and not capabilities.get("delivered") and not host.initiatives.claimed(execution["item_id"]):
        return True   # the secretary's own research, not delivered yet
    return execution["execution_id"] not in answered


async def stop_work(host):
    """Fence new launches first; then stop only registered owned processes."""
    host.supervisor.user_stopping=True
    with host.store.transaction() as db:
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",(KEY,encode({"stopped":True,"at":host.clock.now().isoformat()})))
    try:
        answered=host.terminals.answered()
        with host.store.transaction() as db:
            # Fence the executions before Stop hooks can change their state to idle. Only those cut off in the middle:
            # a task that had answered and just has its window open would otherwise be told to carry on when the user
            # opens it again. Its state says "running" either way, so ask its window, not the state.
            active_goals={row[0] for row in db.execute("SELECT goal_id FROM runs WHERE state IN ('queued','running') AND role='worker'")}
            for execution in host.executions.iter_all():
                if execution["mode"]=="managed" and execution["goal_id"] in active_goals and _unfinished(host,execution,answered):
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
