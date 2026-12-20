"""Protocol 2, `execution-boundary`: what an agent may run, and where it may write.

- Every write (a file tool's path, or a file a shell command writes) must
  land under the workspace root or an explicitly writable directory, after
  `..` and symlinks are resolved. A symlink inside the root that points out
  of it is outside.
- Protected files (`.env`, keys) are neither read nor written.
- Shell commands are read before they run (`enforcement.shell`): dangerous
  ones (privilege, `rm -r /`, raw disk, `curl | sh`, world-writable chmod,
  `git push --force`, power, fork bombs) are refused unless the contract
  allows that kind by name; a line that cannot be parsed is refused; network
  programs and opaque inline code (`python -c`, `bash -c`, `eval`) are
  refused when the contract says so. `shell: readonly` refuses any command
  that writes; `shell: deny` refuses the shell tool outright.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

from causalmesh.enforcement.core import Decision, EnforcementContext, ToolCall
from causalmesh.enforcement.shell import analyse

NAME = "execution-boundary"
SHELL_TOOLS = {"Bash", "bash", "shell", "run_shell_command"}


def resolve(path: str, cwd: Path) -> Path:
    """Absolute, `..`-free and symlink-resolved, even when the file does not exist yet."""
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = cwd / p
    p = Path(os.path.normpath(str(p)))
    # Resolve the deepest existing ancestor (that is where a symlink would
    # redirect the write) and re-attach the part that does not exist yet.
    existing = p
    tail: list[str] = []
    while not existing.exists() and existing != existing.parent:
        tail.append(existing.name)
        existing = existing.parent
    try:
        base = existing.resolve()
    except OSError:
        base = existing
    return base.joinpath(*reversed(tail))


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class ExecutionBoundaryProtocol:
    name = NAME

    def evaluate(self, call: ToolCall, context: EnforcementContext) -> Decision | None:
        cfg = context.config.boundary
        root = resolve(str(cfg.root), Path("/"))
        writable = [resolve(str(w), Path("/")) for w in cfg.writable]

        writes = list(call.writes)
        reads = list(call.reads)
        if call.command is not None:
            if cfg.shell == "deny":
                return self._refuse("shell-denied", "the contract denies shell commands")
            analysis = analyse(call.command)
            if analysis.parse_error is not None:
                return self._refuse(
                    "unparsable",
                    f"the command cannot be parsed ({analysis.parse_error}), so what it would "
                    "write cannot be checked; refusing it",
                )
            for kind, what in analysis.dangerous:
                if kind not in cfg.allow_dangerous:
                    return self._refuse(
                        f"dangerous:{kind}",
                        f"{what}: refused by the execution boundary (allow it by name in "
                        "enforcement.boundary.allow_dangerous if it is really wanted)",
                    )
            if analysis.network and cfg.network == "deny":
                return self._refuse(
                    "network", f"{', '.join(analysis.network)}: the contract denies network access"
                )
            if analysis.opaque and cfg.opaque == "deny":
                return self._refuse(
                    "opaque",
                    f"{', '.join(analysis.opaque)} runs inline code whose writes cannot be seen; "
                    "the contract denies opaque commands (write a script file instead)",
                )
            if cfg.shell == "readonly" and (analysis.writes or analysis.opaque):
                return self._refuse(
                    "shell-readonly",
                    "the contract allows read-only shell commands only; this one writes",
                )
            writes.extend(analysis.writes)
            reads.extend(analysis.reads)

        for path in writes:
            target = resolve(path, call.cwd)
            if not (_within(target, root) or any(_within(target, w) for w in writable)):
                return self._refuse(
                    "outside-root",
                    f"{call.tool} would write {path} ({target}), outside the workspace root {root}",
                )
        for path in (*writes, *reads):
            target = resolve(path, call.cwd)
            rel = str(target.relative_to(root)) if _within(target, root) else target.name
            for pattern in cfg.protected:
                if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(target.name, pattern):
                    return self._refuse(
                        "protected",
                        f"{path} matches the protected pattern {pattern!r}; agents neither "
                        "read nor write it",
                    )
        return Decision(True, NAME, "inside-boundary", "inside the execution boundary")

    @staticmethod
    def _refuse(rule: str, reason: str) -> Decision:
        return Decision(False, NAME, rule, reason)
