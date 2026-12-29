"""Compatibility facade. Old and new HTTP routes share one registry and runner."""
from pathlib import Path
from subprocess import Popen
from types import SimpleNamespace

from . import batches
from .commands import Commands
from .runner import Runner


# Preserve the original replaceable launch hook without patching global subprocess.
subprocess = SimpleNamespace(run=Popen)


class Jobs:
    def __init__(self, root: Path, commands=None, *, exclusive=False):
        self.root = root.absolute()
        self.commands = commands or Commands(self.root, self.root.parent/"dataset", self.root.parent/"api_runs")
        self.runner = Runner(self.root, exclusive=exclusive)

    def status(self):
        return self.runner.status()

    def preview(self, command_id, params):
        with self.runner.lock:
            reserved = [p for job in self.runner.history for p in job.get("outputs", [])]
        return self.commands.preview(command_id, params, reserved=reserved)

    def plan(self, params):
        return self.preview("difficulty", params)

    def start(self, params):
        return self.commands.start(self.runner, "difficulty", params, kind="generate", spawn=subprocess.run)

    def verify(self, id):
        source = batches._lookup(self.root, id)
        params = dict(mode="verify", batch_id=id, map_dir=source.world.relative_to(self.root).as_posix())
        return self.commands.start(self.runner, "instruction_gen", params, kind="verify", spawn=subprocess.run)
