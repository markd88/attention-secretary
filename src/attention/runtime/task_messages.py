"""What was handed to a task but not yet typed into its terminal. Kept in the database, so quitting, a restart of the
Mac or a crash doesn't lose it: it is delivered when the task's session opens again."""
from __future__ import annotations

import json
from uuid import uuid4

from attention.runtime.store import encode

PREFIX = "task_message:"


class TaskMessage(tuple):
    """(the short line shown on screen, the hidden text), plus the saved messages it delivers."""
    ids: tuple = ()

    @classmethod
    def of(cls, line, note, ids=()):
        message = cls((line, note))
        message.ids = tuple(ids)
        return message


class TaskMessages:
    def __init__(self, store):
        self.store = store

    def save(self, execution_id: str, text: str) -> str:
        ident = str(uuid4())
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO settings(key,value_json) VALUES (?,?)",
                               (PREFIX + ident, encode({"id": ident, "execution_id": execution_id, "text": text})))
        return ident

    def waiting(self, execution_id: str) -> list[dict]:
        """Not known to have arrived, oldest first."""
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT value_json FROM settings WHERE key LIKE ? AND "
                                      "json_extract(value_json,'$.execution_id')=? ORDER BY rowid",
                                      (PREFIX + "%", execution_id)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def arrived(self, ids) -> None:
        if ids:
            with self.store.transaction() as connection:
                connection.executemany("DELETE FROM settings WHERE key=?", [(PREFIX + ident,) for ident in ids])

    def clear(self, execution_id: str) -> None:
        self.arrived([message["id"] for message in self.waiting(execution_id)])

    @staticmethod
    def forget_item(connection, item_id: str) -> None:
        connection.execute("DELETE FROM settings WHERE key LIKE ? AND json_extract(value_json,'$.execution_id') IN "
                           "(SELECT execution_id FROM executions WHERE item_id=?)", (PREFIX + "%", item_id))


def missed(messages: list[dict], known: str = "") -> str:
    """What to tell a session about them. `known`: what it is told anyway, so not repeated."""
    texts = [text for text in dict.fromkeys(message["text"] for message in messages) if text != known]
    if not texts:
        return ""
    return ("上次停下之前转给你、你可能还没收到的话（从早到晚；已经处理过的不用重做）：\n"
            + "\n".join("- " + text for text in texts))
