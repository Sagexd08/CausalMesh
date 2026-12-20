# Accounts: shared context, separate credentials and usage

A team running agents on one host shares **context**: the contract
(`causalmesh.yaml`), the signed chain, the claim registry. It must not share
**credentials** or **usage**. One person's agents must never run on another
person's Claude login, API key or daily allowance.

## What went wrong without this

Two paths handed every agent the operator's credentials:

- `causalmesh serve --upstream-api-key KEY` forwarded every agent's chat call
  with that one key. Every teammate's agents spent the operator's account.
- The `claude` and `codex` connectors started the CLI with the operator's whole
  environment, `HOME` included, so the CLI found the operator's
  `~/.claude/.credentials.json` and `ANTHROPIC_API_KEY`.

On a shared VPS that meant a teammate's session ran on the operator's
subscription, and both people hit their limits together.

## The accounts file

`causalmesh.accounts.yaml` (or any path given to `--accounts` /
`CAUSALMESH_ACCOUNTS_FILE`). It holds **no secrets**: it names where each
account's credential lives, so it can be reviewed and committed.

```yaml
version: 1
accounts:
  - id: sohom
    agents: [agent_a, agent_b]
    credentials:
      upstream_api_key_env: SOHOM_ANTHROPIC_KEY     # serve: this account's key
      claude_config_dir: /home/sohom/.claude        # claude -p: this account's login
    limits:                                         # per UTC day; absent = unlimited
      requests_per_day: 2000
      tokens_per_day: 3000000

  - id: rohit
    agents: [lead]
    credentials:
      upstream_api_key_file: /home/rohit/.causalmesh/anthropic.key   # must be chmod 600
      claude_config_dir: /home/rohit/.claude
      home: /home/rohit
    limits:
      requests_per_day: 1000
      usd_per_day: "15.00"                          # quoted: money is never a float
```

Credential fields: `upstream_api_key_env`, `upstream_api_key_file` (for
`serve`); `claude_config_dir`, `home`, `anthropic_api_key_env`,
`openai_api_key_env` (for agent CLIs).

Three rules are checked when the file loads:

1. **An agent has exactly one account.**
2. **A credential source has exactly one account.** Two accounts naming the
   same environment variable, key file, Claude config directory or home is an
   error. This is the rule the VPS incident broke.
3. **No fallback.** An agent with no account, or an account with no usable
   credential for the call, is refused. It is never handed the operator's.

`causalmesh accounts check` validates the file and reports which credentials
are reachable from the current shell, without printing any of them.

## `serve --accounts`

```bash
causalmesh serve --accounts causalmesh.accounts.yaml --usage-db data/usage.sqlite \
    --upstream https://api.anthropic.com --tokens-file tokens.yaml
```

- Each chat call is forwarded with **the calling agent's own account's key**.
- A chat call needs a token **bound to an agent** (`agent:` in the tokens
  file). An unbound token could name any agent, so it could spend anyone's
  account; with accounts on it is refused (`account-binding`, 403).
- A token bound to one agent cannot name another (403, as before), so a
  teammate cannot name the operator's agent.
- `--upstream-api-key` together with `--accounts` is refused at start-up.
- Daily limits are per account. One account at its limit gets 429
  (`account-limit`); other accounts are unaffected. `--usage-db` keeps the
  counts across restarts; `causalmesh accounts usage --db ...` shows them.
- The chain records `account_id` on every chat and `/execute` event. Usage
  counts are wall-clock data and stay out of the signed chain.

## Running a teammate's agent on their own login

```bash
causalmesh accounts exec rohit --agent lead -- claude
```

starts `claude` with every credential removed from the environment
(`ANTHROPIC_*`, `CLAUDE_CODE_*`, `CLAUDE_CONFIG_DIR`, `*_API_KEY`, `*_TOKEN`,
`*SECRET*`, `GITHUB_TOKEN`, `AWS_*` keys, `SSH_AUTH_SOCK`, ...) and only the
`rohit` account's put back. It also sets `CAUSALMESH_AGENT_ID=lead` and
`CAUSALMESH_ACCOUNT_ID=rohit`, which the PreToolUse hook uses as the agent's
identity. Programmatically: `invoke(spec, prompt, workspace=..., account=...,
agent_id=...)` does the same, and refuses an `env` override that names a
credential.

## On a shared VPS

Accounts stop CausalMesh from handing out one person's credentials. They do
not stop a person who has a shell as the same Unix user from reading another
person's files. The strongest setup is:

- one Unix user per person, each with their own `~/.claude` login;
- the shared context (repository, `causalmesh.yaml`, the claim database,
  the evidence directory) in a group-writable directory both users belong to;
- `serve` run by a service user that can read each account's key file
  (or key environment variable), never a person's login shell.

If everyone shares one Unix user, `accounts exec` with a separate
`claude_config_dir` per person still keeps each `claude` session on its own
login, but anyone with that shell can read every directory.

## What this does not do

- It does not log anyone in. Each person runs `claude login` once with their
  own `CLAUDE_CONFIG_DIR` (`CLAUDE_CONFIG_DIR=/home/rohit/.claude claude login`).
- Usage limits on the chat path count requests and tokens. Dollars are
  counted only where the agent reports a cost (the `claude` connector).
- Limits are per process. Two `serve` processes on one `--usage-db` share the
  SQLite counts; on different files they do not.
