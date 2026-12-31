"""One file per coding agent. Each reads that agent's own logs and knows nothing about the others.

A file dropped in here is used by itself. It needs NAME, LOGS (where the logs are, from the home folder) and
scan(db, logs, machine), which returns how many lines it could not read. It may have warnings(db).
"""
import importlib
import pkgutil


def every():
    """{file name: module} for each agent, by name."""
    names = sorted(m.name for m in pkgutil.iter_modules(__path__) if m.name != "common")
    return {n: importlib.import_module("agents." + n) for n in names}
