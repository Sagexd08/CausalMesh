"""`causalmesh serve` — an OpenAI-compatible endpoint that gates and records.

Routes through `server/app.py:create_app` (FastAPI). See `server/app.py`
for the scope decision (gate-and-record, not a full proxy, by default).

A stdlib `http.server` implementation of this command (`adapters/serve.py`)
existed before the FastAPI migration. It was removed on 2026-09-30: nothing
reached it, it had no authentication, and it still carried defects fixed here.
"""

from __future__ import annotations

import json
import signal
import sys
import time
from pathlib import Path
from typing import Annotated, Any

import typer

from causalmesh.cli._output import Exit, fail, note, out_console, warn
from causalmesh.gateway.tool import is_async_callable

app = typer.Typer(help="Run an OpenAI-compatible gate-and-record endpoint.", no_args_is_help=False)


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, OSError, ValueError):
        return False


@app.callback(invoke_without_command=True)
def serve_command(
    ctx: typer.Context,
    host: Annotated[str, typer.Option("--host", envvar="CAUSALMESH_HOST")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", envvar="CAUSALMESH_PORT")] = 8420,
    root_option: Annotated[Path | None, typer.Option("--root")] = None,
    run_id: Annotated[str, typer.Option("--run-id")] = "serve",
    runtime_instance_id: Annotated[
        str | None,
        typer.Option(
            "--runtime-instance-id",
            envvar="CAUSALMESH_RUNTIME_INSTANCE_ID",
            help="Stable operator-assigned id for this gateway instance; recorded in signed events.",
        ),
    ] = None,
    mandate_file: Annotated[
        Path | None,
        typer.Option("--mandate", help="Signed TaskMandate JSON file to enforce for tool actions."),
    ] = None,
    principal_keys: Annotated[
        Path | None,
        typer.Option("--trusted-principals", help="Public key ring that anchors mandate issuers."),
    ] = None,
    checkpoint_prompt: Annotated[
        bool,
        typer.Option(
            "--checkpoint-prompt",
            help="Ask an authenticated reviewer for matched checkpoint decisions.",
        ),
    ] = False,
    reviewer_id: Annotated[
        str | None, typer.Option("--reviewer-id", help="Reviewer identity for --checkpoint-prompt.")
    ] = None,
    reviewer_key: Annotated[
        Path | None, typer.Option("--reviewer-key", help="Raw 32-byte reviewer seed file.")
    ] = None,
    trusted_reviewers: Annotated[
        Path | None, typer.Option("--trusted-reviewers", help="Separate public reviewer key ring.")
    ] = None,
    evidence_dir: Annotated[
        Path | None,
        typer.Option(
            "--evidence-dir", help="Persist the chain here and export run.json on shutdown."
        ),
    ] = None,
    public_keys_dir: Annotated[
        Path | None,
        typer.Option(
            "--public-keys-dir", help="Write public verification keys for separate distribution."
        ),
    ] = None,
    upstream: Annotated[
        str | None,
        typer.Option(
            "--upstream", help="Base URL to forward allowed calls to, e.g. https://api.openai.com."
        ),
    ] = None,
    upstream_api_key: Annotated[
        str | None, typer.Option("--upstream-api-key", envvar="CAUSALMESH_UPSTREAM_API_KEY")
    ] = None,
    accounts_file: Annotated[
        Path | None,
        typer.Option(
            "--accounts",
            envvar="CAUSALMESH_ACCOUNTS_FILE",
            help="Accounts file: each agent's own upstream key and daily limits. Agents share "
            "the chain and claims, never a credential. Replaces --upstream-api-key.",
        ),
    ] = None,
    claims_db: Annotated[
        Path | None,
        typer.Option(
            "--claims-db",
            help="Serve this lease registry at /v1/claims, for agents on several machines.",
        ),
    ] = None,
    claims_run_id: Annotated[
        str,
        typer.Option(
            "--claims-run-id", help="Lease namespace (matches enforcement.claims.run_id)."
        ),
    ] = "shared",
    usage_db: Annotated[
        Path | None,
        typer.Option(
            "--usage-db",
            help="SQLite file for per-account usage, so a restart does not reset daily limits.",
        ),
    ] = None,
    api_token: Annotated[
        str | None,
        typer.Option(
            "--api-token",
            envvar="CAUSALMESH_API_TOKEN",
            help="A token any client may use, naming any agent it likes (asserted, not proven).",
        ),
    ] = None,
    api_token_expires: Annotated[
        str | None,
        typer.Option(
            "--api-token-expires",
            envvar="CAUSALMESH_API_TOKEN_EXPIRES",
            help="When --api-token stops working: ISO 8601 (2026-12-31T00:00:00Z) or unix seconds.",
        ),
    ] = None,
    agent_token: Annotated[
        list[str] | None,
        typer.Option(
            "--agent-token",
            envvar="CAUSALMESH_AGENT_TOKENS",
            help=(
                "AGENT=TOKEN[@EXPIRY], repeatable. A token bound to one agent: the server "
                "takes the agent from the token and refuses a request that names another. "
                "EXPIRY is ISO 8601 (2026-12-31T00:00:00Z) or unix seconds; after it the "
                "token gets 401. Use --tokens-file for a token that itself ends in @ and a date."
            ),
        ),
    ] = None,
    tokens_file: Annotated[
        Path | None,
        typer.Option(
            "--tokens-file",
            envvar="CAUSALMESH_TOKENS_FILE",
            help=(
                "YAML or JSON file of credentials (id, token, agent, expires), re-read when it "
                "changes or on SIGHUP (POSIX), so a token can be revoked, added or rotated "
                "without a restart. A bad edit keeps the last good set. On POSIX it must not "
                "be accessible to group or other (chmod 600). See docs/security.md."
            ),
        ),
    ] = None,
    max_body_bytes: Annotated[
        int,
        typer.Option("--max-body-bytes", help="Refuse request bodies larger than this (413)."),
    ] = 1_048_576,
    rate_limit: Annotated[
        int | None,
        typer.Option(
            "--rate-limit",
            help="Requests per minute allowed per credential, in this process (429 beyond it).",
        ),
    ] = None,
    ssl_certfile: Annotated[
        Path | None,
        typer.Option(
            "--ssl-certfile",
            envvar="CAUSALMESH_SSL_CERTFILE",
            help="PEM certificate (chain) to serve HTTPS with. Needs --ssl-keyfile.",
        ),
    ] = None,
    ssl_keyfile: Annotated[
        Path | None,
        typer.Option(
            "--ssl-keyfile",
            envvar="CAUSALMESH_SSL_KEYFILE",
            help=(
                "PEM private key. If it is encrypted, put its passphrase in the environment "
                "variable CAUSALMESH_SSL_KEYFILE_PASSWORD (never on the command line)."
            ),
        ),
    ] = None,
    require_tls: Annotated[
        bool,
        typer.Option(
            "--require-tls",
            envvar="CAUSALMESH_REQUIRE_TLS",
            help="Refuse to start on a non-localhost host without --ssl-certfile/--ssl-keyfile.",
        ),
    ] = False,
    tools: Annotated[
        list[str] | None,
        typer.Option(
            "--tools",
            help=(
                "MODULE:FUNC or FILE.py:FUNC, repeatable. FUNC(mesh) registers tools with "
                "mesh.register_tool. This IMPORTS AND RUNS operator code at startup, with "
                "the server's privileges; only name code you would deploy."
            ),
        ),
    ] = None,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            help="Only 1 is supported: evidence and the chain are per process, calls are serial.",
        ),
    ] = 1,
    timeout_keep_alive: Annotated[
        int,
        typer.Option("--timeout-keep-alive", help="Seconds an idle keep-alive connection is held."),
    ] = 5,
    timeout_graceful_shutdown: Annotated[
        int,
        typer.Option(
            "--timeout-graceful-shutdown",
            help="Seconds to let in-flight requests finish after SIGINT/SIGTERM before closing.",
        ),
    ] = 10,
    log_level: Annotated[
        str, typer.Option("--log-level", help="debug, info, warning, error or critical.")
    ] = "info",
    dev: Annotated[bool, typer.Option("--dev")] = False,
) -> None:
    """Start the endpoint. Ctrl-C to stop."""
    if ctx.invoked_subcommand is not None:
        return

    if workers != 1:
        fail(
            f"--workers {workers} is not supported",
            hint=(
                "Each worker process would hold its own evidence chain and its own rate "
                "limits, and tool calls are serialised by design. Run one process."
            ),
        )
        raise typer.Exit(Exit.USAGE)
    if log_level.lower() not in ("debug", "info", "warning", "error", "critical"):
        fail(f"--log-level {log_level!r} is not one of debug, info, warning, error, critical")
        raise typer.Exit(Exit.USAGE)
    if timeout_keep_alive < 1 or timeout_graceful_shutdown < 1:
        fail("--timeout-keep-alive and --timeout-graceful-shutdown must be at least 1 second")
        raise typer.Exit(Exit.USAGE)

    try:
        import uvicorn
    except ImportError:
        fail("uvicorn is required: pip install 'causalmesh[server]'")
        raise typer.Exit(Exit.USAGE) from None

    from causalmesh.crypto.keyring import KeyRingError, load_key_ring
    from causalmesh.crypto.keys import KeyPair
    from causalmesh.policy import SignedCheckpointHandler, TerminalCheckpointHandler
    from causalmesh.policy.contract import Contract, ContractError
    from causalmesh.sdk.config import load_sdk_config
    from causalmesh.sdk.errors import ConfigurationError
    from causalmesh.sdk.mandate import TaskMandate
    from causalmesh.sdk.mesh import CausalMesh
    from causalmesh.server.app import create_app
    from causalmesh.server.credentials import (
        Credential,
        agent_token_label,
        parse_expiry,
        split_token_expiry,
    )
    from causalmesh.server.observability import configure_logging
    from causalmesh.server.tls import TlsConfigError, is_loopback, key_password, validate_tls
    from causalmesh.server.tools import ToolLoadError, load_tools

    try:
        contract = Contract.find(root_option or Path.cwd())
    except ContractError as exc:
        fail(str(exc), hint="Fix causalmesh.yaml, then run this again.")
        raise typer.Exit(Exit.USAGE) from None
    if contract is None:
        fail(
            "no causalmesh.yaml found",
            hint="Run `causalmesh policy init` to write one, or pass --root.",
        )
        raise typer.Exit(Exit.USAGE)

    if checkpoint_prompt:
        if not contract.checkpoints:
            fail("--checkpoint-prompt requires policy.checkpoints rules")
            raise typer.Exit(Exit.USAGE)
        if contract.arm != "C3":
            fail("--checkpoint-prompt requires enforcing C3 policy")
            raise typer.Exit(Exit.USAGE)
        if not reviewer_id or reviewer_key is None or trusted_reviewers is None:
            fail(
                "--checkpoint-prompt requires --reviewer-id, --reviewer-key and --trusted-reviewers"
            )
            raise typer.Exit(Exit.USAGE)
        if public_keys_dir is None:
            fail("--checkpoint-prompt requires --public-keys-dir to export reviewer trust roots")
            raise typer.Exit(Exit.USAGE)
        if not _stdin_is_tty():
            fail("--checkpoint-prompt requires an interactive stdin terminal")
            raise typer.Exit(Exit.USAGE)
    elif any(value is not None for value in (reviewer_id, reviewer_key, trusted_reviewers)):
        fail("--reviewer-id, --reviewer-key and --trusted-reviewers require --checkpoint-prompt")
        raise typer.Exit(Exit.USAGE)

    if checkpoint_prompt and reviewer_key is not None and public_keys_dir is not None:
        reviewer_seed_path = reviewer_key.resolve()
        export_path = public_keys_dir.resolve()
        if reviewer_seed_path == export_path or reviewer_seed_path.is_relative_to(export_path):
            fail("--reviewer-key must be outside --public-keys-dir")
            raise typer.Exit(Exit.USAGE)

    # An empty token (`--api-token "$UNSET_VAR"`) is no token: passing it on
    # would leave the server with no valid tokens and authentication off.
    if api_token is not None and not api_token.strip():
        api_token = None

    if dev and not is_loopback(host):
        fail("--dev mode disables authentication and is only allowed on localhost/127.0.0.1")
        raise typer.Exit(Exit.USAGE)

    # Tokens with no expiry go through `create_app`'s plain arguments exactly
    # as before; one with an expiry is a labelled `Credential` (`agent-token:NAME`,
    # `api-token`: stable, from configuration, never from the secret).
    bound: dict[str, str] = {}
    expiring: list[Credential] = []
    seen_agents: set[str] = set()
    now = time.time()
    for pair in agent_token or []:
        agent, separator, secret = pair.partition("=")
        if not separator or not agent.strip() or not secret.strip():
            fail(
                "--agent-token must look like AGENT=TOKEN, with both parts non-blank",
                hint="For example: --agent-token coder=s3cret-value",
            )
            raise typer.Exit(Exit.USAGE)
        if agent in seen_agents:
            fail(f"--agent-token names {agent!r} twice")
            raise typer.Exit(Exit.USAGE)
        seen_agents.add(agent)
        try:
            secret, expires_at = split_token_expiry(secret)
        except ValueError as exc:
            fail(f"--agent-token for {agent!r}: {exc}")
            raise typer.Exit(Exit.USAGE) from None
        if expires_at is None:
            bound[agent] = secret
            continue
        if expires_at <= now:
            fail(f"--agent-token for {agent!r} is already expired")
            raise typer.Exit(Exit.USAGE)
        try:
            expiring.append(Credential(agent_token_label(agent), secret, agent, expires_at))
        except ValueError as exc:
            fail(str(exc))
            raise typer.Exit(Exit.USAGE) from None

    if api_token_expires is not None:
        if api_token is None:
            fail("--api-token-expires needs --api-token")
            raise typer.Exit(Exit.USAGE)
        try:
            api_expires_at = parse_expiry(api_token_expires)
        except ValueError as exc:
            fail(f"--api-token-expires: {exc}")
            raise typer.Exit(Exit.USAGE) from None
        if api_expires_at <= now:
            fail("--api-token is already expired (--api-token-expires is in the past)")
            raise typer.Exit(Exit.USAGE)
        expiring.append(Credential("api-token", api_token, None, api_expires_at))
        api_token = None
        expiring_api = True
    else:
        expiring_api = False

    if tokens_file is not None and not tokens_file.is_file():
        fail(f"--tokens-file {tokens_file} is not a file")
        raise typer.Exit(Exit.USAGE)

    authenticated = bool(api_token or expiring_api or bound or expiring or tokens_file)
    if not dev and not authenticated:
        fail(
            "a token is required when not in --dev mode: --api-token, --agent-token, --tokens-file"
        )
        raise typer.Exit(Exit.USAGE)

    passphrase = key_password()
    try:
        tls_on = validate_tls(ssl_certfile, ssl_keyfile, passphrase)
    except TlsConfigError as exc:
        fail(str(exc))
        raise typer.Exit(Exit.USAGE) from None

    if not tls_on and not is_loopback(host):
        if require_tls:
            fail(
                f"--require-tls: refusing to serve on {host} without TLS",
                hint="Pass --ssl-certfile and --ssl-keyfile, or bind to 127.0.0.1.",
            )
            raise typer.Exit(Exit.USAGE)
        warn(
            f"serving bearer tokens over plain HTTP on {host}: anyone on the network path can "
            "read them. Use --ssl-certfile/--ssl-keyfile, or terminate TLS in a reverse proxy "
            "and keep this port private. --require-tls turns this warning into a refusal."
        )

    # The default agent is the contract's `agent.id` when it names one, so the
    # file means the same thing here as in `CausalMesh.from_config`.
    default_agent = "agent"
    if contract.source is not None:
        try:
            default_agent = load_sdk_config(contract.source)[1].agent_id or default_agent
        except ConfigurationError as exc:
            fail(str(exc), hint="Fix causalmesh.yaml, then run this again.")
            raise typer.Exit(Exit.USAGE) from None

    if mandate_file is not None and principal_keys is None:
        fail("--mandate requires --trusted-principals")
        raise typer.Exit(Exit.USAGE)
    if principal_keys is not None and not principal_keys.exists():
        fail(f"--trusted-principals: no key ring at {principal_keys}")
        raise typer.Exit(Exit.USAGE)
    if mandate_file is not None and not mandate_file.is_file():
        fail(f"--mandate: no file at {mandate_file}")
        raise typer.Exit(Exit.USAGE)
    if (
        evidence_dir is not None
        and evidence_dir.exists()
        and (not evidence_dir.is_dir() or any(evidence_dir.iterdir()))
    ):
        fail(
            f"--evidence-dir must be empty so existing run data is not overwritten: {evidence_dir}"
        )
        raise typer.Exit(Exit.USAGE)
    if (
        public_keys_dir is not None
        and public_keys_dir.exists()
        and (not public_keys_dir.is_dir() or any(public_keys_dir.iterdir()))
    ):
        fail(
            f"--public-keys-dir must be empty so existing trust material is not overwritten: {public_keys_dir}"
        )
        raise typer.Exit(Exit.USAGE)
    if evidence_dir is not None and public_keys_dir is not None:
        evidence_path = evidence_dir.resolve()
        keys_path = public_keys_dir.resolve()
        if (
            evidence_path == keys_path
            or evidence_path.is_relative_to(keys_path)
            or keys_path.is_relative_to(evidence_path)
        ):
            fail("--evidence-dir and --public-keys-dir must be separate directory trees")
            raise typer.Exit(Exit.USAGE)
    mandate = None
    trusted_principals = None
    checkpoint_handler = None
    trusted_reviewer_keys = None
    try:
        if principal_keys is not None:
            trusted_principals = load_key_ring(principal_keys).keys
        if mandate_file is not None:
            raw_mandate = json.loads(mandate_file.read_text(encoding="utf-8"))
            if not isinstance(raw_mandate, dict):
                raise ValueError("mandate JSON must be an object")
            mandate = TaskMandate.from_dict(raw_mandate)
        if checkpoint_prompt:
            assert reviewer_key is not None and reviewer_id is not None
            if not reviewer_key.is_file() or reviewer_key.stat().st_size != 32:
                raise ValueError("--reviewer-key must be a raw 32-byte seed file")
            if trusted_reviewers is None or not trusted_reviewers.exists():
                raise ValueError("--trusted-reviewers must name a separate public key ring")
            private_path = reviewer_key.resolve()
            trust_path = trusted_reviewers.resolve()
            if private_path == trust_path or (
                trust_path.is_dir() and private_path.is_relative_to(trust_path)
            ):
                raise ValueError("reviewer private seed and public trust ring must be separate")
            signing_key = KeyPair.from_seed_file(reviewer_key, actor_id=reviewer_id)
            trusted_reviewer_keys = load_key_ring(trusted_reviewers).keys
            trusted_reviewer_key = trusted_reviewer_keys.get(reviewer_id)
            if (
                trusted_reviewer_key is None
                or trusted_reviewer_key.lower() != signing_key.public_key_hex.lower()
            ):
                raise ValueError("reviewer seed does not match the --trusted-reviewers trust root")
            checkpoint_handler = SignedCheckpointHandler(
                TerminalCheckpointHandler(require_tty=True), signing_key
            )
    except (OSError, ValueError, KeyRingError) as exc:
        fail(f"cannot load mandate/trust input: {exc}")
        raise typer.Exit(Exit.USAGE) from None
    mesh = None
    try:
        mesh = CausalMesh(
            contract=contract,
            run_id=run_id,
            agent_id=default_agent,
            task_id=mandate.task_id if mandate else "sdk-task",
            mandate=mandate,
            trusted_principals=trusted_principals,
            trusted_reviewers=trusted_reviewer_keys,
            checkpoint_handler=checkpoint_handler,
            persist_to=evidence_dir,
        )
        if public_keys_dir is not None:
            mesh.export_public_keys(public_keys_dir)
    except (ConfigurationError, OSError, ValueError) as exc:
        if mesh is not None:
            mesh.close()
        fail(f"cannot initialize evidenced session: {exc}")
        raise typer.Exit(Exit.USAGE) from None

    # Imports and runs operator code, by explicit request only (server/tools.py).
    loaded: list[str] = []
    for index, spec in enumerate(tools or []):
        try:
            loaded.extend(load_tools(mesh, spec, index=index))
        except ToolLoadError as exc:
            mesh.close()
            fail(str(exc), hint="See `causalmesh serve --help` for the --tools forms.")
            raise typer.Exit(Exit.USAGE) from None
    if checkpoint_prompt and any(
        is_async_callable(mesh.get_tool(name).handler) for name in mesh.registered_tools()
    ):
        mesh.close()
        fail(
            "--checkpoint-prompt cannot be used with async registered tools; terminal decisions would block the event loop"
        )
        raise typer.Exit(Exit.USAGE)

    # A token that was given is always enforced, `--dev` or not: `--dev` only
    # permits running without one, it does not switch a supplied one off.
    tokens = {api_token} if api_token else None
    account_book = None
    usage_meter = None
    claims_registry = None
    if claims_db is not None:
        from causalmesh.claims import ClaimRegistry

        claims_registry = ClaimRegistry(claims_db)
    if accounts_file is not None:
        from causalmesh.accounts import AccountBook, AccountError, UsageMeter

        try:
            account_book = AccountBook.load(accounts_file)
        except AccountError as exc:
            mesh.close()
            fail(str(exc), hint="Run `causalmesh accounts check` against the file.")
            raise typer.Exit(Exit.USAGE) from None
        usage_meter = UsageMeter(usage_db)
    try:
        fastapi_app = create_app(
            mesh=mesh,
            api_tokens=tokens,
            agent_tokens=bound or None,
            credentials=expiring or None,
            tokens_file=tokens_file,
            auth_disabled=not authenticated,
            runtime_instance_id=runtime_instance_id,
            upstream_base_url=upstream,
            upstream_api_key=upstream_api_key,
            max_body_bytes=max_body_bytes,
            rate_limit_per_minute=rate_limit,
            accounts=account_book,
            usage=usage_meter,
            claims_registry=claims_registry,
            claims_run_id=claims_run_id,
        )
    except ValueError as exc:
        mesh.close()
        fail(
            str(exc),
            hint="Check --upstream (an http:// or https:// URL), --agent-token and --tokens-file.",
        )
        raise typer.Exit(Exit.USAGE) from None

    store = fastapi_app.state.credentials
    if any(len(secret) < 16 for secret in store.secrets()):
        note(
            "a token shorter than 16 characters can be guessed; use a long random one "
            '(for example `python -c "import secrets; print(secrets.token_urlsafe(32))"`)'
        )

    scheme = "https" if tls_on else "http"
    out_console.print(
        f"causalmesh serve  [bold]{scheme}://{host}:{port}[/bold]  arm={contract.arm}"
    )
    if loaded:
        note(f"tools loaded by --tools: {', '.join(sorted(loaded))}")
    if tokens_file is not None:
        reload_hint = "on change or SIGHUP" if hasattr(signal, "SIGHUP") else "on change"
        note(f"credentials are re-read from {tokens_file} ({reload_hint}); a bad edit is ignored")
    if account_book is not None:
        note(
            f"accounts: {len(account_book.accounts)} from {accounts_file}; each chat call uses "
            "its own agent's account key and limits"
        )
    elif upstream and upstream_api_key:
        note(
            "one --upstream-api-key serves every agent: everyone's calls spend that one account. "
            "Use --accounts when more than one person's agents connect."
        )
    if upstream:
        note(f"forwarding allowed calls to {upstream}")
    else:
        note("no --upstream set; calls are gated and recorded, and get a stub reply")
    note("POST /v1/chat/completions, /v1/tools/NAME/execute  |  GET /health, /readyz  |  Ctrl-C")
    if evidence_dir is None:
        note("evidence is held in this process only; use --evidence-dir to persist and export it")
    else:
        note(f"signed events persist under {evidence_dir}; run.json exports on shutdown")
    if mandate is not None:
        note(f"enforcing signed mandate {mandate.mandate_id} for task {mandate.task_id}")

    # Access logging is ours (method, path, status: never headers or bodies),
    # so uvicorn's is off. Every configured secret is scrubbed from what is written.
    # The credential store is asked on every record, so a token added by a
    # reload is scrubbed from the next line, and a revoked one stays scrubbed.
    restore_logging = configure_logging(
        level=log_level,
        secrets=lambda: [*store.secrets(), upstream_api_key or "", passphrase or ""],
    )
    # SIGHUP asks for a re-read on the next request. Only set when there is a
    # file to re-read, so the default action (terminate) is otherwise untouched.
    restore_sighup = None
    if tokens_file is not None and hasattr(signal, "SIGHUP"):
        try:
            previous_handler = signal.signal(signal.SIGHUP, lambda *_: store.request_reload())
            restore_sighup = (signal.SIGHUP, previous_handler)
        except ValueError:  # not the main thread: the mtime check still works
            pass
    ssl_options: dict[str, Any] = {}
    if tls_on:
        ssl_options = {
            "ssl_certfile": str(ssl_certfile),
            "ssl_keyfile": str(ssl_keyfile),
            "ssl_keyfile_password": passphrase,
        }
    try:
        uvicorn.run(
            fastapi_app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            timeout_keep_alive=timeout_keep_alive,
            timeout_graceful_shutdown=timeout_graceful_shutdown,
            **ssl_options,
        )
    finally:
        export_error = None
        if evidence_dir is not None:
            try:
                mesh.export(evidence_dir)
            except (OSError, ValueError) as exc:
                fail(f"could not export run evidence: {exc}")
                export_error = exc
        mesh.close()
        if restore_sighup is not None:
            signal.signal(*restore_sighup)
        restore_logging()
        if export_error is not None:
            raise typer.Exit(Exit.FAILED) from export_error
    raise typer.Exit(Exit.OK)
