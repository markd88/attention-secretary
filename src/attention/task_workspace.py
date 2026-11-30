"""User-selected task directory is distinct from Host-owned execution scratch space."""
from pathlib import Path
import re
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from attention.runtime.store import encode


class WorkspaceChoice(BaseModel):
    model_config=ConfigDict(extra="forbid")
    choice:Literal["existing","new","none","undecided"]
    path:str|None=Field(default=None,max_length=1000)
    expected_revision:int=Field(strict=True,ge=1)


def select_workspace(host,item_id,body,actor):
    if actor.kind!="user":raise PermissionError("Only user may choose a task folder")
    created=None
    with host.store.transaction() as db:
        item=host.ledger.item(item_id)
        if item["revision"]!=body.expected_revision or item["archived"]:raise ValueError("Item changed; reload")
        # A running session stays where it is; the task's next session opens in the new folder with its progress.
        folder=None
        if body.choice in {"existing","new"}:
            if not body.path:raise ValueError("Folder path required")
            path=Path(body.path).expanduser()
            if not path.is_absolute() or any(p.is_symlink() for p in (path,*path.parents)):raise ValueError("Folder must be absolute and not symlinked")
            path=path.resolve()
            if path in {Path('/'),Path.home()} or path.is_relative_to(host.artifacts.paths.root_dir.resolve()):raise ValueError("Select a project folder, not Host storage")
            for protected in (Path.home()/'.ssh',Path.home()/'.claude',Path.home()/'.codex'):
                if path.is_relative_to(protected):raise ValueError("Credential storage is not a workspace")
            if body.choice=="new":
                if path.exists() or not path.parent.is_dir() or not re.fullmatch(r"[^/\x00]{1,200}",path.name):raise ValueError("New folder must have existing parent and not exist")
                path.mkdir(mode=0o700);created=path
            if not path.is_dir():raise ValueError("Folder does not exist")
            folder=str(path)
        elif body.path is not None:raise ValueError("No folder path for this choice")
        try:
            record=host.ledger.record(item_id);data=record["data"]
            data.update(project_dir=folder,workspace_choice=body.choice)
            host.ledger._write(db,item_id,record["collection"],data,actor,[item_id],body.expected_revision,kind="workspace.selected")
        except Exception:
            if created:created.rmdir() # only our fresh empty directory, never user contents
            raise
    return host.ledger.item(item_id)


def execution_entry(host,item_id):
    """Read-only target resolution; never starts or adopts a session."""
    host.ledger.item(item_id)
    entries=[]
    for e in host.executions.iter_all(item_id):
        if e["state"]=="accepted":continue
        terminal=host.terminals.get(e["execution_id"])
        entries.append({"execution_id":e["execution_id"],"tool":e["tool"],"state":e["state"],
                        "open":terminal is not None,"can_open":(e["mode"]=="managed" and e["state"]!="stopped") or bool(e["capabilities"].get("user_session"))})
    current=[e for e in entries if e["state"]!="stopped"]
    candidates=current or entries
    initiatives=getattr(host,"initiatives",None)
    session=host._task_session(item_id) if hasattr(host,"_task_session") else None
    # Where a task without a project folder keeps its files (the research document, notes): its own workspace folder.
    workspace=None
    if session is not None and session["mode"]=="managed" and not session["locator"].get("project") and session["state"]!="queued":
        workspace=str(host.artifacts.paths.workspace_root()/"executions"/session["execution_id"])
    return {"state":"none" if not candidates else "single" if len(candidates)==1 else "choose","entries":candidates,
            "initiative":initiatives.view(item_id) if initiatives is not None else None,"workspace":workspace}
