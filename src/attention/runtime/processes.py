"""Durable per-Run subprocess ownership. No PID is signaled without a matching birth identity."""
import asyncio
import json
import os
import signal

from attention.runtime.store import encode


class ProcessRegistry:
    def __init__(self, store):
        self.store = store

    def register(self, run_id, kind, pid):
        from attention.runtime.supervisor import process_identity
        identity = process_identity(pid)
        if identity is None or os.getpgid(pid) != pid:
            raise ValueError("Owned subprocess identity/group could not be established")
        value = {"run_id":run_id,"kind":kind,"pid":pid,"pgid":pid,"process_identity":identity,"state":"active"}
        key = "owned_process:" + kind + ":" + run_id
        with self.store.transaction() as connection:
            previous = connection.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()
            if previous and json.loads(previous[0])["state"] != "terminated":
                raise ValueError("Subprocess ownership already registered")
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (key,encode(value)))
            if kind == "cli":
                connection.execute("UPDATE runs SET pid=?,pgid=?,process_identity=? WHERE run_id=?",(pid,pid,identity,run_id))

    @staticmethod
    async def terminate(value):
        from attention.runtime.supervisor import process_identity
        pid, expected = value["pid"], value["process_identity"]
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
            current = process_identity(pid)
            if current is None or current != expected:
                return True  # Original process gone; never signal a replacement PID.
            try:
                if os.getpgid(pid) != value["pgid"] or value["pgid"] != pid:
                    return False
                os.killpg(pid,sig)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            for _ in range(20):
                await asyncio.sleep(.025)
                # Reap only a direct child we owned. Other parents will reap their own.
                try:
                    ended, _ = os.waitpid(pid, os.WNOHANG)
                    if ended == pid:
                        return True
                except ChildProcessError:
                    pass
                if process_identity(pid) != expected:
                    return True
        return process_identity(pid) != expected

    async def stop_run(self, run_id, kind=None):
        with self.store.transaction() as connection:
            records = [(row["key"],json.loads(row["value_json"])) for row in connection.execute("SELECT key,value_json FROM settings WHERE key LIKE 'owned_process:%'")]
        succeeded = True
        for key, value in records:
            if value["run_id"] != run_id or value["state"] == "terminated" or (kind is not None and value["kind"] != kind):
                continue
            stopped = await self.terminate(value)
            value["state"] = "terminated" if stopped else "blocked"
            succeeded = succeeded and stopped
            with self.store.transaction() as connection:
                connection.execute("UPDATE settings SET value_json=? WHERE key=?",(encode(value),key))
        return succeeded

    def active_run_ids(self):
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT value_json FROM settings WHERE key LIKE 'owned_process:%'").fetchall()
        return {value["run_id"] for row in rows if (value := json.loads(row[0]))["state"] != "terminated"}
