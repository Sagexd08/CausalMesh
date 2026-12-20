"""What a shell command line writes, reads, runs and reaches, read before it runs.

The Claude Code hook used to gate `Write` and `Edit` and let `Bash` through,
so `sed -i`, `echo > f`, `cp`, `mv` and `rm` were outside the contract
entirely (backlog (b)). This module reads a command line the way a careful
reviewer would and lists the files it would write, so the same ownership,
lease and workspace checks apply to a shell write as to a `Write` call.

It is a static reading, not a sandbox, and it says so: anything it cannot
see through (inline interpreter code such as `python -c`, `bash -c`, `eval`)
is reported as `opaque`, and the boundary decides by configuration whether
opaque commands may run. A line it cannot parse (an unbalanced quote) is a
parse error, which the boundary refuses.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field

_CONTROL = {";", "&&", "||", "|", "&", "|&", "(", ")", "\n", ";;"}
_REDIRECT_OUT = {">", ">>", ">|", "&>", "&>>"}
_REDIRECT_IN = {"<", "<<<"}
_NULL_TARGETS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}
_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.DOTALL)
_VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")

_WRAPPERS = {"env", "nohup", "time", "command", "exec", "nice", "timeout", "stdbuf", "xargs"}
_PRIVILEGE = {"sudo", "su", "doas", "pkexec"}
_NETWORK = {"curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "netcat", "telnet", "ftp", "socat"}
_INTERPRETERS = {
    "python": ("-c",),
    "python3": ("-c",),
    "node": ("-e", "--eval", "-p"),
    "deno": ("eval",),
    "ruby": ("-e",),
    "perl": ("-e", "-E"),
    "php": ("-r",),
    "bash": ("-c",),
    "sh": ("-c",),
    "zsh": ("-c",),
    "dash": ("-c",),
    "fish": ("-c",),
    "pwsh": ("-c", "-command"),
}
_ALL_ARGS_WRITE = {"rm", "rmdir", "touch", "mkdir", "truncate", "shred", "unlink"}
_FIRST_IS_MODE = {"chmod", "chown", "chgrp"}
_LAST_IS_DEST = {"cp", "install", "ln", "rsync"}
_GIT_WRITES = {
    "checkout",
    "restore",
    "reset",
    "clean",
    "apply",
    "am",
    "rm",
    "mv",
    "stash",
    "merge",
    "rebase",
    "pull",
    "cherry-pick",
    "revert",
    "switch",
}


@dataclass(frozen=True)
class ShellAnalysis:
    """Everything the boundary needs to know about one command line."""

    writes: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()
    assignments: tuple[tuple[str, str], ...] = ()
    variables: tuple[str, ...] = ()
    network: tuple[str, ...] = ()
    opaque: tuple[str, ...] = ()
    dangerous: tuple[tuple[str, str], ...] = ()
    parse_error: str | None = None
    notes: tuple[str, ...] = field(default=())


def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    return list(lexer)


def _split(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _CONTROL:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _base(program: str) -> str:
    return os.path.basename(program)


def _non_options(args: list[str]) -> list[str]:
    out: list[str] = []
    after_dashdash = False
    for a in args:
        if after_dashdash:
            out.append(a)
        elif a == "--":
            after_dashdash = True
        elif not a.startswith("-") or a == "-":
            out.append(a)
    return out


def analyse(command: str) -> ShellAnalysis:
    """Read `command` and say what it would do. Never runs anything."""
    raw_vars = tuple(sorted({m.group(1) for m in _VAR_REF.finditer(command)}))
    try:
        tokens = _tokens(command)
    except ValueError as exc:
        return ShellAnalysis(parse_error=str(exc), variables=raw_vars)

    writes: list[str] = []
    reads: list[str] = []
    programs: list[str] = []
    assignments: list[tuple[str, str]] = []
    network: list[str] = []
    opaque: list[str] = []
    dangerous: list[tuple[str, str]] = []

    # Pipe-to-shell is a property of the line, not of one segment.
    flat = " ".join(tokens)
    if re.search(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|da|fi)?sh\b", flat) or re.search(
        r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?python3?\b", flat
    ):
        dangerous.append(("pipe-to-shell", "downloads code and runs it unseen"))
    if re.search(r":\s*\(\s*\)\s*\{", command):
        dangerous.append(("fork-bomb", "a recursive function bomb"))

    for segment in _split(tokens):
        # Redirections first: they apply whatever the program is.
        args: list[str] = []
        i = 0
        while i < len(segment):
            tok = segment[i]
            fd_prefixed = (
                tok.isdigit() and i + 1 < len(segment) and segment[i + 1] in {">", ">>", ">&"}
            )
            if fd_prefixed:
                i += 1
                tok = segment[i]
            if tok in {">&", "<&"}:  # 2>&1, <&3: a descriptor, not a file
                i += 2
                continue
            if tok in _REDIRECT_OUT:
                target = segment[i + 1] if i + 1 < len(segment) else ""
                if target and target not in _NULL_TARGETS and not target.startswith("&"):
                    writes.append(target)
                i += 2
                continue
            if tok in _REDIRECT_IN:
                if i + 1 < len(segment):
                    reads.append(segment[i + 1])
                i += 2
                continue
            args.append(tok)
            i += 1

        # Leading assignments, then wrappers, then the program.
        while args and _ASSIGNMENT.match(args[0]):
            m = _ASSIGNMENT.match(args[0])
            assert m is not None
            assignments.append((m.group(1), m.group(2)))
            args = args[1:]
        if not args:
            continue
        if _base(args[0]) == "export":
            for a in args[1:]:
                m = _ASSIGNMENT.match(a)
                if m:
                    assignments.append((m.group(1), m.group(2)))
            continue
        while args and _base(args[0]) in _WRAPPERS | _PRIVILEGE:
            name = _base(args[0])
            if name in _PRIVILEGE:
                dangerous.append(("privilege", f"{name} runs as another user"))
            args = args[1:]
            while args and (args[0].startswith("-") or _ASSIGNMENT.match(args[0])):
                m = _ASSIGNMENT.match(args[0])
                if m:
                    assignments.append((m.group(1), m.group(2)))
                args = args[1:]
            if name == "timeout" and args and re.fullmatch(r"[0-9.]+[smhd]?", args[0]):
                args = args[1:]
        if not args:
            continue

        program = _base(args[0])
        rest = args[1:]
        programs.append(program)
        positional = _non_options(rest)
        reads.extend(a for a in positional if "/" in a or "." in a)

        if program in _NETWORK or (program == "rsync" and any(":" in a for a in positional)):
            network.append(program)
        if program in {"eval", "source", "."}:
            opaque.append(program)
        flags = _INTERPRETERS.get(program) or _INTERPRETERS.get(re.sub(r"[0-9.]+$", "", program))
        if flags and any(a in flags for a in rest):
            opaque.append(program)
        if program == "perl" and any(a.startswith("-i") or a == "-pi" for a in rest):
            writes.extend(positional[1:] if positional else [])

        if program in _ALL_ARGS_WRITE:
            writes.extend(positional)
            if program == "rm" and any(
                re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*", a) or a == "--recursive" for a in rest
            ):
                for target in positional:
                    if target in {"/", "/*", "~", "~/", "$HOME", "${HOME}", ".", "..", "*"}:
                        dangerous.append(("destroy-root", f"rm -r {target}"))
        elif program in _FIRST_IS_MODE:
            writes.extend(positional[1:])
            if program == "chmod" and positional and positional[0] in {"777", "a+rwx", "o+w"}:
                dangerous.append(("world-writable", f"chmod {positional[0]}"))
        elif program in _LAST_IS_DEST:
            if len(positional) >= 2:
                writes.append(positional[-1])
        elif program == "mv" or program == "tee":
            writes.extend(positional)
        elif program == "sed" and any(
            a == "-i" or a.startswith("-i") or a.startswith("--in-place") for a in rest
        ):
            script_flags = {"-e", "-f", "--expression", "--file"}
            files: list[str] = []
            skip = False
            for a in rest:
                if skip:
                    skip = False
                elif a in script_flags:
                    skip = True
                elif not a.startswith("-"):
                    files.append(a)
            has_script_flag = any(a in script_flags for a in rest)
            writes.extend(files if has_script_flag else files[1:])
        elif program == "dd":
            for a in rest:
                if a.startswith("of="):
                    target = a[3:]
                    writes.append(target)
                    if target.startswith("/dev/"):
                        dangerous.append(("disk", f"dd of={target}"))
                elif a.startswith("if="):
                    reads.append(a[3:])
        elif program.startswith("mkfs") or program in {"fdisk", "parted", "wipefs"}:
            dangerous.append(("disk", program))
        elif program in {"shutdown", "reboot", "halt", "poweroff"}:
            dangerous.append(("power", program))
        elif program == "git" and positional:
            sub = positional[0]
            if sub in _GIT_WRITES:
                writes.append(".")
            if sub == "push" and any(
                a in {"-f", "--force"} or a.startswith("--force") for a in rest
            ):
                dangerous.append(("git-push-force", "git push --force rewrites shared history"))
        elif program == "patch":
            writes.append(".")

    return ShellAnalysis(
        writes=tuple(dict.fromkeys(writes)),
        reads=tuple(dict.fromkeys(reads)),
        words=tuple(tokens),
        programs=tuple(programs),
        assignments=tuple(assignments),
        variables=raw_vars,
        network=tuple(dict.fromkeys(network)),
        opaque=tuple(dict.fromkeys(opaque)),
        dangerous=tuple(dict.fromkeys(dangerous)),
    )
