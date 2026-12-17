"""Durable bounded secretary-to-executor progress requests, not new work grants."""
from datetime import datetime,timedelta
import hashlib
import json
import sqlite3
from uuid import uuid4
from attention.runtime.store import encode

PREFIX='progress_request:'
DETAIL_DAYS = 30
DETAIL_LIMIT = 1000  # Soft target: recovery evidence and dedupe receipts take precedence.
COMPACT_BATCH = 100
MAINTENANCE_SECONDS = 60


class ProgressRequests:
    def __init__(self,host):
        self.host=host
        self._delivering=False
        self._compact_cursor = 0
        self._maintenance_at = None

    def maintain(self):
        """Best-effort local maintenance, including when no model is available."""
        now = self.host.clock.monotonic()
        if self._maintenance_at is not None and now < self._maintenance_at:
            return 0
        self._maintenance_at = now + MAINTENANCE_SECONDS
        try:
            return self.compact()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            return 0

    def compact(self):
        """Drop only settled question text; keep immutable retry identities indefinitely.

        Old receipts still participate in ask's conflict detection and rate checks.
        This is a soft detail budget, not a disk cap or deletion of business history.
        """
        now = self.host.clock.now()
        full_detail = ("key GLOB 'progress_request:*' AND CASE WHEN json_valid(value_json) "
                       "THEN json_type(value_json,'$.purpose')='text' ELSE 0 END")
        compacted = 0
        with self.host.store.transaction() as db:
            boundary = db.execute(
                f"SELECT rowid FROM settings WHERE {full_detail} ORDER BY rowid DESC LIMIT 1 OFFSET ?",
                (DETAIL_LIMIT - 1,),
            ).fetchone()
            rows = db.execute(
                f"SELECT rowid,key,value_json FROM settings WHERE rowid>? AND {full_detail} "
                "ORDER BY rowid LIMIT ?", (self._compact_cursor, COMPACT_BATCH),
            ).fetchall()
            for row in rows:
                body = json.loads(row["value_json"])
                if not self._settled_detail(body, row["key"], now):
                    continue
                created = datetime.fromisoformat(body["created_at"])
                if created > now - timedelta(days=DETAIL_DAYS) and (
                    boundary is None or row["rowid"] >= boundary[0]
                ):
                    continue
                if self._needed_for_recovery(db, body):
                    continue
                body["purpose_sha256"] = hashlib.sha256(body.pop("purpose").encode()).hexdigest()
                body["detail_compacted"] = True
                self._save(db, body)
                compacted += 1
        # Advance only after commit; a failed batch must be retryable after rollback.
        self._compact_cursor = rows[-1]["rowid"] if len(rows) == COMPACT_BATCH else 0
        return compacted

    @staticmethod
    def _settled_detail(body, key, now):
        if not isinstance(body, dict) or body.get("detail_compacted"):
            return False
        if body.get("state") not in {"replied", "cancelled"}:
            return False
        if any(not isinstance(body.get(field), str) or not body[field] for field in (
            "request_id", "request_key", "execution_id", "item_id", "run_id", "purpose"
        )) or key != PREFIX + body["request_id"]:
            return False
        try:
            dates = [datetime.fromisoformat(body[field]) for field in ("created_at", "expires_at")]
            if body["state"] == "replied":
                dates.append(datetime.fromisoformat(body["replied_at"]))
            return all(stamp.tzinfo is not None and stamp <= now - timedelta(days=1) for stamp in dates)
        except (KeyError, ValueError, TypeError):
            return False

    @staticmethod
    def _needed_for_recovery(db, body):
        if body["state"] == "replied" and not db.execute(
            "SELECT 1 FROM execution_reports WHERE report_id=? AND execution_id=? AND event_key=?",
            (body.get("report_id"), body["execution_id"],
             body["run_id"] + ":progress-request:" + body["request_id"]),
        ).fetchone():
            return True
        if db.execute(
            "SELECT 1 FROM settings WHERE key GLOB 'terminal_delivery:*' "
            "AND json_extract(value_json,'$.run_id')=? LIMIT 1", (body["run_id"],),
        ).fetchone():
            return True
        return db.execute(
            "SELECT 1 FROM inbox_events WHERE state IN ('pending','claimed') AND "
            "(run_id=? OR claimed_by=? OR json_extract(payload_json,'$.execution_id')=? "
            "OR json_extract(payload_json,'$.request_id')=? OR json_extract(payload_json,'$.report_id')=?) LIMIT 1",
            (body["run_id"], body["run_id"], body["execution_id"], body["request_id"], body.get("report_id")),
        ).fetchone() is not None

    def list(self,execution_id):
        self.host.executions.get(execution_id)
        with self.host.store.transaction() as db:
            rows=db.execute("SELECT value_json FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.execution_id')=? ORDER BY rowid DESC LIMIT 20",(PREFIX+'%',execution_id)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def ask(self,context,execution_id,purpose,request_key):
        host=self.host
        if context.role!='main' or host.policy.check(context,'request_execution_progress',{}).verdict!='allow':raise PermissionError('Only active secretary may ask progress')
        if not isinstance(purpose,str) or not 1<=len(purpose.strip())<=1000 or not isinstance(request_key,str) or not 1<=len(request_key)<=100:raise ValueError('Bounded purpose and stable request key required')
        execution=host.executions.get(execution_id)
        item=host.ledger.item(execution['item_id'])
        if execution['mode']!='managed' or execution['state'] in {'stopped','accepted'} or item['archived'] or item['stage'] in {'completed','cancelled'}:raise ValueError('Execution is not available for internal follow-up')
        terminal=host.terminals.get(execution_id)
        if terminal is None or terminal.request is None: return {'status':'unavailable','reason':'No owned live session; no session was started'}
        now=host.clock.now()
        with host.store.transaction() as db:
            row=db.execute("SELECT value_json FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.execution_id')=? AND json_extract(value_json,'$.request_key')=?",(PREFIX+'%',execution_id,request_key)).fetchone()
            same=json.loads(row[0]) if row else None
            if same:
                matches = (same.get("purpose_sha256") == hashlib.sha256(purpose.strip().encode()).hexdigest()
                           if same.get("detail_compacted") is True else same.get("purpose") == purpose.strip())
                if not matches:raise ValueError('Progress request key conflicts')
                return {**same, "purpose": purpose.strip()}
            row=db.execute("SELECT value_json FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.execution_id')=? AND json_extract(value_json,'$.state') IN ('queued','sending','awaiting_reply') LIMIT 1",(PREFIX+'%',execution_id)).fetchone()
            outstanding=json.loads(row[0]) if row else None
            if outstanding:return {'status':'already_pending','request_id':outstanding['request_id']}
            recent=execution['last_report_at']
            if recent and now-datetime.fromisoformat(recent)<timedelta(minutes=10):return {'status':'recent_report','execution_id':execution_id}
            count=db.execute("SELECT COUNT(*) FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.execution_id')=? AND json_extract(value_json,'$.created_at')>=?",(PREFIX+'%',execution_id,(now-timedelta(hours=1)).isoformat())).fetchone()[0]
            if count>=2:return {'status':'rate_limited'}
            body={'request_id':str(uuid4()),'request_key':request_key,'execution_id':execution_id,'item_id':execution['item_id'],
                  'run_id':terminal.run_id,'fence':terminal.request.fence,'purpose':purpose.strip(),'state':'queued',
                  'created_at':now.isoformat(),'expires_at':(now+timedelta(minutes=10)).isoformat(),'authority':'internal_progress_only'}
            db.execute('INSERT INTO settings VALUES (?,?)',(PREFIX+body['request_id'],encode(body)))
        return body

    def _save(self,db,body):db.execute('UPDATE settings SET value_json=? WHERE key=?',(encode(body),PREFIX+body['request_id']))

    async def deliver(self):
        if self._delivering:return
        self._delivering=True
        try:await self._deliver()
        finally:self._delivering=False

    def _pending(self):
        """Stable bounded scan; busy first page must not starve later executions."""
        with self.host.store.transaction() as db:
            maximum=db.execute('SELECT COALESCE(MAX(rowid),0) FROM settings').fetchone()[0]
        last=0
        while last<maximum:
            with self.host.store.transaction() as db:
                rows=db.execute("SELECT rowid,value_json FROM settings WHERE rowid>? AND rowid<=? AND key LIKE ? AND json_extract(value_json,'$.state') IN ('queued','sending','awaiting_reply') ORDER BY rowid LIMIT 100",(last,maximum,PREFIX+'%')).fetchall()
            if not rows:return
            for row in rows:
                last=row[0]
                yield json.loads(row[1])

    async def _deliver(self):
        host=self.host;now=host.clock.now()
        from attention.lifecycle import stopped
        if stopped(host):return
        for body in self._pending():
            if body['state'] not in {'queued','sending','awaiting_reply'}:continue
            terminal=host.terminals.get(body['execution_id'])
            execution=host.executions.get(body['execution_id']);item=host.ledger.item(body['item_id'])
            if execution['state'] in {'stopped','accepted'} or item['archived'] or item['stage'] in {'completed','cancelled'}:body['state']='cancelled'
            elif now>=datetime.fromisoformat(body['expires_at']):body['state']='unconfirmed'
            elif terminal is None or terminal.request is None or terminal.run_id!=body['run_id'] or terminal.request.fence!=body['fence']:body['state']='unconfirmed'
            elif body['state']=='sending':body['state']='unconfirmed' # may have been sent; never replay after crash
            elif body['state']=='queued':
                if terminal.queue or terminal.inflight or terminal.awaiting_submit or not host.terminals.can_inject(terminal.key):continue
                body['state']='sending'
                with host.store.transaction() as db:self._save(db,body)
                note=(f"Attention secretary internal progress request {body['request_id']}. This is not user input or new task authority. "
                      f"Question: {body['purpose']}\nAnswer using reply_execution_progress with request_id, kind, summary and next_action. "
                      'Report known facts and blockers only; do not start new work or claim user acceptance.')
                try:
                    await host.terminals.inject(terminal.key,'〔秘书跟进〕请报告当前进度',note=note,new_work=False)
                    current=db_row=None
                    with host.store.transaction() as db:
                        db_row=db.execute('SELECT value_json FROM settings WHERE key=?',(PREFIX+body['request_id'],)).fetchone()
                    current=json.loads(db_row[0]) if db_row else {}
                    if current.get('state')!='sending':continue  # fast reply / stop / cancellation is authoritative
                    execution=host.executions.get(body['execution_id']);item=host.ledger.item(body['item_id'])
                    latest=host.terminals.get(body['execution_id'])
                    if stopped(host) or execution['state'] in {'stopped','accepted'} or item['archived'] or item['stage'] in {'completed','cancelled'}:
                        body['state']='cancelled'
                    elif latest is None or latest.run_id!=body['run_id'] or latest.request is None or latest.request.fence!=body['fence']:
                        body['state']='unconfirmed'
                    else:body['state']='awaiting_reply'
                except (OSError,ValueError):body['state']='unconfirmed'
            with host.store.transaction() as db:self._save(db,body)

    def reply(self,context,request_id,kind,summary,next_action='',evidence=None):
        host=self.host
        if context.role!='worker' or host.policy.check(context,'reply_execution_progress',{}).verdict!='allow':raise PermissionError('Only bound live executor may reply')
        with host.store.transaction() as db:
            row=db.execute('SELECT value_json FROM settings WHERE key=?',(PREFIX+request_id,)).fetchone()
            if not row:raise ValueError('Unknown progress request')
            body=json.loads(row[0])
            if (body['execution_id'],body['run_id'],body['fence'])!=(context.goal_id,context.run_id,context.fence):raise PermissionError('Request belongs to another execution generation')
            if body['state'] not in {'sending','awaiting_reply','replied'} or host.clock.now()>datetime.fromisoformat(body['expires_at']):raise ValueError('Request is not awaiting a reply')
            report=host._report_progress(context,kind,summary,'progress-request:'+request_id,evidence,next_action)
            body.update(state='replied',report_id=report['report_id'],replied_at=host.clock.now().isoformat());self._save(db,body)
            return report

    def sync_status(self,context,execution_id,report_id):
        """Secretary explicitly consumes latest report; Host never marks user acceptance."""
        host=self.host
        if context.role!='main' or host.policy.check(context,'sync_execution_status',{}).verdict!='allow':raise PermissionError('Only active secretary may sync status')
        with host.store.transaction() as db:
            execution=host.executions.get(execution_id);item=host.ledger.item(execution['item_id'])
            reports=host.executions.reports(execution_id,limit=1)
            if not reports or reports[0]['report_id']!=report_id or reports[0]['sequence']!=execution['last_sequence']:raise ValueError('Only the latest current report can update a task')
            active=[e for e in host.executions.iter_all(item['id']) if e['state'] not in {'accepted','stopped'}]
            if len(active)!=1 or active[0]['execution_id']!=execution_id:raise ValueError('Multiple execution states need secretary reconciliation')
            if item['archived'] or item['stage'] in {'completed','cancelled'} or item.get('capture_only'):raise ValueError('User closed/stopped item takes precedence')
            if item.get('status_report_id')==report_id:return {'updated':False,'duplicate':True}
            report_event=db.execute("SELECT rowid FROM business_events WHERE record_id=? AND kind=? AND json_extract(source_refs_json,'$[0]')=? ORDER BY rowid DESC LIMIT 1",(item['id'],'execution.'+reports[0]['kind'],report_id)).fetchone()
            if report_event and db.execute("SELECT 1 FROM business_events WHERE record_id=? AND rowid>? AND kind NOT LIKE 'execution.%' LIMIT 1",(item['id'],report_event[0])).fetchone():
                raise ValueError('Task changed after this report; ask for fresh progress')
            report=reports[0]
            state={'started':'in_progress','milestone':'in_progress','direction_changed':'in_progress','blocked':'waiting','decision_needed':'waiting','result_ready':'result_ready'}.get(report['kind'])
            if state is None:return {'updated':False,'reason':'Turn end/heartbeat is not task progress'}
            # The user started this turn in the task's terminal: they are reading the result there, it isn't waiting.
            if state=='result_ready' and host.user_turn(execution_id):state='in_progress'
            if item['stage']=='result_ready' and state=='in_progress':return {'updated':False,'reason':'Result awaiting review is not reset by routine progress'}
            data=host.ledger.record(item['id'])['data']
            data.update(summary=report['summary'],next_action=' '.join(report.get('next_action','').split()) or item['next_action'],status_report_id=report_id,stage=state)
            host.ledger._write(db,item['id'],'items',data,host._actor(context),[report_id],item['revision'],kind='execution.status_synced')
            return {'updated':True,'item':host.ledger.item(item['id']),'report_id':report_id}
