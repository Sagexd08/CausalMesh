# Adopting CausalMesh in your own project

CausalMesh's experiment harness (`causalmesh doctor`, `experiment run`,
`verify`, `analyze`) needs a checkout of this repository -- it reads
`tasks/` and `fixtures/`, which are this project's own research material.

The policy plane does not. `Contract.load(...)` and `Gate(...).check(...)`
work in any directory, and so do the CLI commands built on them:
`causalmesh init`, `causalmesh policy check`, and `causalmesh serve`. This
page shows two ways to check a real agent's actions against your contract
in your own project, using nothing but those. Read "What this does and does
not cover" in section 2 before relying on either.

## 1. Declare a contract

In your own project's root:

```bash
pip install causalmesh
causalmesh init
```

Reads your project's own `AGENTS.md` (if you have one) and writes one role
per top-level path its Layout table names. With no `AGENTS.md`, it writes
a starter template with one empty `agent_a` role for you to fill in. Either
way, it is deliberately permissive: nothing is refused until you declare
`owns`, `contested`, or a `budget`.

Check what it decided: `causalmesh policy show`.

## 2. Gate a real agent's tool calls (per-call hook)

For a harness like Claude Code that calls a hook before every tool use.

**Recommended: the native hook, `causalmesh hook claude-code`** (built
2026-12-20). It runs the enforcement layer (`docs/enforcement.md`) on every
tool call: `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, the read tools,
`Bash` and `WebFetch`. Wire it for every tool:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [{ "type": "command", "command": "causalmesh hook claude-code" }]
      }
    ]
  }
}
```

and start each session with its own identity (and, on a shared host, its
own account; `docs/accounts.md`):

```bash
causalmesh accounts exec rohit --agent lead -- claude
# or, single user:  CAUSALMESH_AGENT_ID=lead claude
```

What it enforces:

- Every write, including the files a `Bash` command writes (`echo > f`,
  `sed -i`, `cp`, `mv`, `rm`, `tee`, `git checkout`...), goes through
  ownership, contested paths and the shared claim registry
  (`enforcement.claims.database`), so another session's live lease refuses it
  and the denial is recorded.
- Writes stay inside the workspace root (after `..` and symlinks); protected
  files (`.env`, keys) are neither read nor written; dangerous commands
  (`sudo`, `rm -r /`, `curl | sh`, raw disk, `git push --force`...) are
  refused unless allowed by name.
- With an accounts file, a session can neither act as another account nor
  read, name or switch to another account's Claude login or key.
- Each session is its own agent (`CAUSALMESH_AGENT_ID`), never `claude-code`
  for everyone; with accounts in force a session without one is refused.
- On allow it prints nothing, so Claude Code's own permission prompts stay
  in charge (answering `allow` would auto-approve the call). On refusal it
  prints the `deny` decision with the protocol, rule and reason. Every
  failure inside it is a refusal. It needs only `causalmesh` (no `jq`).

What is still unproven: whether a real Claude Code session honours the
`deny` (backlog entry (g)); `tests/integration/test_native_hook.py` drives
the hook as a subprocess with synthesized payloads.

**Legacy: the shell adapter.** `causalmesh policy check --stdin` reads one
JSON object and prints a verdict, exiting 0 (allowed) or 1 (refused):

```bash
echo '{"agent_id": "claude-code", "kind": "path", "name": "src/config.py"}' \
  | causalmesh policy check --stdin --json
```

[`docs/examples/claude-pretooluse.sh`](examples/claude-pretooluse.sh) adapts
it to Claude Code. It gates `Write` and `Edit` only, under the one identity
`claude-code`, without leases, and needs `jq`; it is kept for existing
setups and fails closed as before
(`tests/integration/test_adoption_hook.py::TestHookFailsClosed`). Use the
native hook for anything new.

## 3. Gate a real agent's model traffic (OpenAI-compatible endpoint)

For anything that speaks the OpenAI chat-completions wire protocol for its
whole model traffic, rather than calling a per-tool-call hook.

**`causalmesh serve`** starts a gate-and-record endpoint against your
`causalmesh.yaml`, standalone, no experiment harness required:

```bash
causalmesh serve --upstream https://api.openai.com
```

By default it only gates and records `/v1/chat/completions`. `--tools MODULE:FUNC`
(or `FILE.py:FUNC`) also loads your own tool registrations, so `/v1/tools` and
`/v1/tools/NAME/execute` are live; that imports and runs your code with the server's
privileges, so name only code you would deploy. `--ssl-certfile` and `--ssl-keyfile`
serve HTTPS (a non-loopback bind without them warns, and `--require-tls` refuses).
See `docs/security.md` for what is and is not protected.

For a signed, task-scoped run, provide the issuer's public key ring and the signed
mandate. The SDK creates the mandate; the seed stays with the issuer:

```python
import json
from pathlib import Path

from causalmesh import TaskMandate
from causalmesh.crypto.keys import KeyPair

issuer = KeyPair.from_seed_file("identity.keys/alice.key", actor_id="alice")
mandate = TaskMandate.issue(
    signing_key=issuer,
    mandate_id="mandate-42",
    task_id="fix-parser-bug",
    allowed_tools=frozenset({"write_file"}),
    allowed_paths=("src/parser/",),
    expires_at_us=100_000_000,
)
Path("mandate.json").write_text(json.dumps(mandate.to_dict()), encoding="utf-8")
Path("trusted").mkdir(exist_ok=True)
Path("trusted/alice.pub").write_text(issuer.public_key_hex + "\n", encoding="ascii")
```

Then start `serve` with a real agent-bound token and the registered tool:

```bash
CAUSALMESH_AGENT_TOKENS="agent=${CAUSALMESH_AGENT_TOKEN}" causalmesh serve \
  --runtime-instance-id coding-node-01 \
  --tools ./causalmesh_tools.py:register \
  --mandate mandate.json --trusted-principals trusted \
  --evidence-dir evidence/run-42 --public-keys-dir verification-keys/run-42
```

Set `CAUSALMESH_AGENT_TOKEN` to a generated random value before running this
command. `evidence/run-42` and `verification-keys/run-42` must be new or empty
directories. Choose a stable, unique `--runtime-instance-id` for each running
gateway instance; it is recorded in signed events as an operator-assigned label,
not as hardware attestation.

`--evidence-dir` flushes signed records as actions happen and writes `run.json`
after a graceful shutdown. Send the public key directory to the reviewer over a
separate trusted channel, then verify with
`causalmesh verify --run evidence/run-42 --keys verification-keys/run-42
--require-keys`. The mandate's expiry uses the SDK logical clock (call sequence),
not elapsed wall time. The gateway only controls calls that pass through its
registered tools; it does not prove the agent's real-world identity or capture
actions taken outside that boundary. A forced process kill leaves the durable
JSONL chain but does not produce `run.json` for the offline verifier.

While the gateway is running, a caller in an authenticated deployment can
inspect its actual coverage at `GET /v1/coverage`. The response distinguishes
gate enforcement mode from whether restrictions are configured, and reports
the active contract arm, mandate enforcement, identity posture for that request, the
registered tools routed through the gateway, checkpoint rules and handler
posture (including whether trusted reviewer attestations can authorize an
approval), whether the evidence chain is durable, and explicit uncovered paths.
Tool mutability and resource declarations are operator configuration; the
gateway does not inspect handler behavior. The report identifies tools declared
non-mutating that bypass contract policy checks (a signed task mandate may still
restrict them) and tools relying on the deprecated path-only resource fallback,
which cannot infer non-path argument names.
Rules with no handler use fail-closed auto-denial. It omits mandate path scopes, key
material, filesystem locations, and tool argument schemas. The response is
always marked `partial`: it cannot prove completeness outside the gateway or
prove a physical person's identity from a signing key. `/health` and `/readyz`
remain unauthenticated and do not reveal this inventory.

### With Docker Compose

In your own project, next to your `causalmesh.yaml`:

```yaml
# docker-compose.yml
services:
  causalmesh:
    build:
      context: https://github.com/Sagexd08/CausalMesh.git
      dockerfile: docker/Dockerfile
    # Once a published image exists, this replaces the build: block:
    #   image: causalmesh/causalmesh:latest
    ports:
      - "8420:8420"
    volumes:
      - ./causalmesh.yaml:/app/causalmesh.yaml:ro
    environment:
      - CAUSALMESH_UPSTREAM_API_KEY=${CAUSALMESH_UPSTREAM_API_KEY:-}
      # --host 0.0.0.0 is never localhost, so --dev is refused and a real
      # token is required -- see "What this does not do yet" below.
      - CAUSALMESH_API_TOKEN=${CAUSALMESH_API_TOKEN}
    command: ["causalmesh", "serve", "--host", "0.0.0.0", "--upstream", "https://api.openai.com"]
```

```bash
docker compose up
```

Point your agent's OpenAI-compatible client at `http://localhost:8420` and
its calls are gated and recorded against your contract before they reach
the real API.

The contract is bind-mounted read-only from your own project directory --
never baked into the image, so editing `causalmesh.yaml` never requires a
rebuild, and the same image works for every project that adopts it.

## What this does not do yet

- No published registry image (`causalmesh/causalmesh:latest`) -- the
  Compose example above builds from the Git repository until one exists.
- No persistence of verdicts from either path above. `policy check` (and
  the hook that wraps it) is stateless by design; `serve` gates and
  forwards but this adoption path does not yet wire its recording to a
  location outside a CausalMesh checkout.
- No adapter for any harness other than Claude Code. The `PreToolUse`
  JSON shape in `docs/examples/claude-pretooluse.sh` is specific to it;
  another harness's hook protocol needs its own adapter script, following
  the same pattern.
