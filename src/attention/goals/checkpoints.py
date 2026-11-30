"""Goal checkpoints belong to the current generation, not a stale worker."""


class CheckpointService:
    def __init__(self, store):
        self.store = store

    def save(self, goal_id: str, current_fence: int, checkpoint: dict) -> None:
        with self.store.transaction() as connection:
            goal = connection.execute("SELECT fence FROM goal_contracts WHERE goal_id=?", (goal_id,)).fetchone()
            if goal is None or goal["fence"] != current_fence:
                raise ValueError("Checkpoint belongs to an old goal generation")
            self.store.put_checkpoint(goal_id, {**checkpoint, "fence": current_fence})

    def load(self, goal_id: str) -> dict | None:
        return self.store.get_checkpoint(goal_id)
