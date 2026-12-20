"""`causalmesh accounts` - check the accounts file, and start an agent on its own account.

`check` validates the file and reports, per account, whether each credential
it names is actually reachable from here, without ever printing one.

`exec` is the fix for a shared host. Run as `causalmesh accounts exec rohit
--agent lead -- claude`, it starts the command with every credential removed
from the environment and only the `rohit` account's put back, and with
`CAUSALMESH_AGENT_ID` set so the PreToolUse hook knows which agent is asking.
A teammate's session started this way cannot pick up the operator's Claude
login from a shared `HOME`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer

from causalmesh.cli._output import Exit, emit, fail, note, out_console, table

app = typer.Typer(
    help="Accounts: shared context, separate credentials and usage limits.",
    no_args_is_help=True,
)


def _load(path: Path | None):  # type: ignore[no-untyped-def]
    from causalmesh.accounts import AccountBook, AccountError

    try:
        book = AccountBook.load(path) if path is not None else AccountBook.find(Path.cwd())
    except AccountError as exc:
        fail(str(exc), hint="Fix the accounts file, then run this again.")
        raise typer.Exit(Exit.USAGE) from None
    if book is None:
        fail(
            "no causalmesh.accounts.yaml found",
            hint="Write one (see docs/accounts.md), or pass --file.",
        )
        raise typer.Exit(Exit.USAGE)
    return book


FileOption = Annotated[
    Path | None,
    typer.Option("--file", "-f", envvar="CAUSALMESH_ACCOUNTS_FILE", help="The accounts file."),
]


@app.command("check")
def check_command(
    file: FileOption = None,
    json_output: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Validate the accounts file and say which credentials are reachable. Prints no secret."""
    from causalmesh.accounts import AccountError

    book = _load(file)
    rows: list[dict[str, object]] = []
    problems = 0
    for account in book.accounts:
        creds = account.credentials
        status: dict[str, str] = {}
        if creds.upstream_api_key_env or creds.upstream_api_key_file:
            try:
                status["upstream key"] = "found" if account.upstream_api_key() else "MISSING"
            except AccountError as exc:
                status["upstream key"] = f"REFUSED: {exc}"
        if creds.claude_config_dir is not None:
            status["claude config"] = "found" if creds.claude_config_dir.is_dir() else "MISSING"
        if creds.home is not None:
            status["home"] = "found" if creds.home.is_dir() else "MISSING"
        for name in (creds.anthropic_api_key_env, creds.openai_api_key_env):
            if name:
                status[name] = "set" if os.environ.get(name, "").strip() else "MISSING"
        if not status:
            status["credentials"] = "NONE"
        problems += sum(1 for v in status.values() if v != "found" and v != "set")
        rows.append(
            {
                "account": account.account_id,
                "agents": sorted(account.agents),
                "credentials": status,
                "limits": account.limits.to_dict() or "unlimited",
            }
        )
    if not emit(
        {"source": str(book.source), "accounts": rows, "problems": problems}, as_json=json_output
    ):
        rendered = table(
            f"accounts ({book.source})", ["account", "agents", "credentials", "daily limits"]
        )
        for r in rows:
            rendered.add_row(
                str(r["account"]),
                ", ".join(r["agents"]),  # type: ignore[arg-type]
                "; ".join(f"{k}: {v}" for k, v in r["credentials"].items()),  # type: ignore[attr-defined]
                str(r["limits"]),
            )
        out_console.print(rendered)
        if problems:
            note(
                f"{problems} credential(s) not reachable from this shell; an agent on such an "
                "account is refused, never given another account's"
            )
    raise typer.Exit(Exit.OK if not problems else Exit.FAILED)


@app.command("usage")
def usage_command(
    db: Annotated[Path, typer.Option("--db", help="The --usage-db file `serve` writes.")],
    file: FileOption = None,
    json_output: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Today's usage (UTC) per account, against its limits."""
    from causalmesh.accounts import UsageMeter

    book = _load(file)
    meter = UsageMeter(db)
    snaps = [meter.snapshot(a) for a in book.accounts]
    meter.close()
    if emit({"usage": [s.to_dict() for s in snaps]}, as_json=json_output):
        return
    rendered = table("usage today (UTC)", ["account", "day", "requests", "tokens", "usd", "limits"])
    for snap, account in zip(snaps, book.accounts, strict=True):
        rendered.add_row(
            snap.account_id,
            snap.day,
            str(snap.requests),
            str(snap.tokens),
            str(snap.usd),
            str(account.limits.to_dict() or "unlimited"),
        )
    out_console.print(rendered)


@app.command(
    "exec",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def exec_command(
    ctx: typer.Context,
    account_id: Annotated[str, typer.Argument(help="The account the command runs on.")],
    agent: Annotated[str, typer.Option("--agent", help="The agent id it runs as.")],
    file: FileOption = None,
) -> None:
    """Run a command (e.g. `claude`) on one account's credentials only.

    Everything after `--` is the command. Every credential in this shell is
    removed first; the account's own are added back.
    """
    from causalmesh.accounts import AccountError, agent_environment

    command = list(ctx.args)
    if not command:
        fail("no command given", hint="causalmesh accounts exec ACCOUNT --agent AGENT -- claude")
        raise typer.Exit(Exit.USAGE)
    book = _load(file)
    try:
        account = book.get(account_id)
    except AccountError as exc:
        fail(str(exc))
        raise typer.Exit(Exit.USAGE) from None
    if agent not in account.agents:
        fail(
            f"agent {agent!r} is not in account {account_id!r}",
            hint="An agent runs only on its own account's credentials.",
        )
        raise typer.Exit(Exit.USAGE)
    try:
        env = agent_environment(account, agent_id=agent, command=Path(command[0]).name)
    except AccountError as exc:
        fail(str(exc))
        raise typer.Exit(Exit.USAGE) from None
    if os.name == "posix":  # pragma: no cover - replaces the process
        os.execvpe(command[0], command, env)
    completed = subprocess.run(command, env=env, check=False)  # noqa: S603 - the operator's command
    sys.exit(completed.returncode)
