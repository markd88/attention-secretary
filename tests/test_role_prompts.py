"""The CLI must actually load the reviewed deputy/worker role, not just store a Markdown file."""
from pathlib import Path

from test_agent_adapter import make_adapter


def test_cli_loads_explicit_chief_prompt(tmp_path):
    adapter, context, request, _ = make_adapter(tmp_path)
    launch = adapter.build_launch(request, context)
    path = Path(launch.argv[launch.argv.index("--system-prompt-file") + 1])
    assert path.name == "chief.md"
    assert path.is_file()


def test_worker_uses_worker_prompt(tmp_path):
    adapter, context, request, _ = make_adapter(tmp_path)
    worker = request.model_copy(update={"role": "worker", "worker_id": "w1"})
    context = context.model_copy(update={"role": "worker", "actor_id": "w1"})
    launch = adapter.build_launch(worker, context)
    assert Path(launch.argv[launch.argv.index("--system-prompt-file") + 1]).name == "worker.md"
