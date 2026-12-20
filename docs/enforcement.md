# The enforcement layer

`causalmesh.enforcement` takes a whole tool call (what it writes, reads,
runs and reaches) and hands it to an ordered list of **protocols**. Any
protocol can refuse; the first refusal is the answer; a protocol that raises
is a refusal. Refusals are returned as data (`Decision`), never raised.

## The three built-in protocols

| Protocol | Holds | Refuses |
|---|---|---|
| `account-boundary` | an agent acts only as its own account | no account / wrong account; reading, naming or switching to another account's Claude login, key file or key variable (`CLAUDE_CONFIG_DIR=...`, `$OTHER_KEY`, `cat /home/other/.claude/...`, `causalmesh accounts exec other`) |
| `execution-boundary` | what may run, and where writes may land | writes outside the workspace root (after `..` and symlinks); protected files; dangerous commands; unparsable commands; network and opaque inline code when the contract says so; any write under `shell: readonly`; any shell under `shell: deny` |
| `contract` | the contract and the shared leases | writes another role owns, contested paths without a lease, budgets, endpoints off a role's allowlist, and writes to a path another session holds a live lease on (recorded as a denial) |

## Adding the rest

Every other protocol comes in through one door, the protocol registry:

```python
from causalmesh.enforcement import Decision, register_protocol

class NoWritesOnFriday:
    name = "no-friday-writes"
    def evaluate(self, call, context):
        ...  # return Decision(False, self.name, "friday", "...") to refuse, None to abstain

register_protocol("no-friday-writes", NoWritesOnFriday)
```

or, from an installed package, an entry point in the `causalmesh.protocols`
group. A registered protocol runs only where the contract names it:

```yaml
enforcement:
  protocols: [account-boundary, execution-boundary, contract, no-friday-writes]
```

A protocol is never loaded from a file path in the contract: the contract
names policy, not code (the same rule `serve --tools` follows).

## Configuration

```yaml
enforcement:
  protocols: [account-boundary, execution-boundary, contract]   # the default
  boundary:
    root: .                    # relative to causalmesh.yaml
    writable: [/tmp]           # default: the system temp directory
    protected: [.env, .env.local, "*.pem", ".causalmesh/keys/*"]
    shell: gate                # gate | readonly | deny
    network: allow             # allow | deny
    opaque: allow              # allow | deny (python -c, bash -c, eval)
    allow_dangerous: []        # privilege, destroy-root, disk, pipe-to-shell,
                               # world-writable, git-push-force, power, fork-bomb
  claims:
    database: .causalmesh/claims.sqlite
    run_id: shared
```

## Where it runs

- `causalmesh hook claude-code`: the Claude Code PreToolUse hook
  (`docs/adoption.md`).
- `causalmesh.enforcement.build_context(root)` and
  `EnforcementLayer.evaluate(call, context)`: any other harness.
- `causalmesh claims acquire|renew|release|list`: leases in the shared
  registry the `contract` protocol consults.

## What it does not do

- **It reads a command line; it is not a sandbox.** `enforcement.shell`
  parses what a command writes. Code it cannot see through (`python -c`,
  `bash -c`, `eval`, a script file the agent wrote) is reported as opaque
  and is allowed unless `opaque: deny`. A process-level jail is
  `isolation/` (L1/L2 in `docs/isolation.md`), not this layer.
- **Account protection is by path and name.** A credential copied to an
  unlisted path first is not recognised. One Unix user per person remains
  the strong boundary (`docs/accounts.md`).
- **Repository-wide git commands** (`git checkout`, `git reset`) are checked
  as a write to `.`; ownership of individual files inside is not computed.
