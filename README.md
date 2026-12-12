# Respire for Hermes Agent

Respire adds a locally encrypted cross-session memory store to Hermes. The plugin connects to the running Respire Runtime over its loopback HTTP API. The host CLI installs, initializes, and starts the Runtime.

## Install

1. Install a compatible Respire Runtime, unlock the intended account, and start the host service. The plugin requires the `/v1/` HTTP API, Bearer authentication, scoped writes, and operation receipts.
2. Install the release package into `$HERMES_HOME/plugins/respire`, with `plugin.yaml` at the plugin root. From a checkout, run `bash scripts/install.sh`.
3. Set `memory.provider: respire` in Hermes config and enable `respire` if the deployment uses a plugin enable list. You can also select the provider via `hermes memory setup`. Restart Hermes.
4. Run `hermes respire status`. The plugin reads Runtime discovery and authentication files from `RSRS_DATA_DIR` (default `~/.rsrs`), or uses `RSRS_RPC_TOKEN` for authentication. Without a discovered endpoint, it connects to `127.0.0.1:15169`; set `RSRS_RPC_PORT` to select a different port.

Hermes Agent v0.23.2 or newer is required for the pre-inference storage hook. See the [Runtime setup](https://docs.rsrs.rs/runtime) for the `/v1/` HTTP API.

## Memory hooks

- Before inference, the provider recalls relevant entries and loads selected bodies into the same turn. If a hit has been superseded, the provider tries its replacement. Start a message with `/nomem` or `#nomem` to skip automatic memory for that turn.
- `remember:`, `store:`, `记：`, and related prefixes route to the storage hook before model inference. The hook checks the Runtime workspace mode, reviews candidates, validates placement, and reads back a successful write. Example: `remember: [parent=0123abcd] The integration uses the local Runtime endpoint.` Use a relevant parent ID from the current account. An unresolved parent, update, or merge decision produces a pending result.
- After a primary turn with tool evidence, the provider reviews a short process record for diary storage. User text and the reported outcome pass through Hermes redaction and the plugin credential check.
- `respire_recall`, `respire_show`, and `respire_remember` remain available for targeted access. The write tool shares the storage hook's review and read-back path.
- The tool hook blocks unbound MCP memory mutations, legacy `rsrs` write commands, and direct Shell writes to the Runtime. Use the provider to keep writes within its review path.

Memory writes use the Runtime's account, instance, and generation. A write carries a unique operation ID and idempotency key. If the response is lost, the plugin queries the original operation receipt. An unresolved result is reported as unknown.

## Configuration and logs

With `show_status` enabled by default, supported Hermes gateways show a short Respire notice in the local session viewer and in direct Fluxer or WeChat chats. Recall reports distinct matching entries and the number of bodies read for the turn. An explicit body read has its own notice. A background save reports whether its read-back was verified. These counts describe operations, not whether the model relied on a memory in its answer. Notices include no titles, text, queries, or entry IDs. Set `"show_status": false` to hide them.

Copy `respire.config.example.json` to `$HERMES_HOME/respire.json` to override defaults. `enabled` controls plugin memory operations, `auto_recall` controls prefetch, and `skip_prefixes` excludes internal prompts. `recall_limit`, `recall_threshold`, and `budget_chars` control the injected context. The plugin does not invoke the host CLI or read `agent.json`; memory operations use the Runtime API.

With `log` enabled, the plugin logs outcomes to `$HERMES_HOME/respire/plugin.log` or `RESPITE_LOG`. A prefetch hit means Hermes received recalled context. A verified write means ID, title, and full body matched the read-back. Logs omit prompts and memory bodies.

## Verify

```sh
python scripts/validate_plugin.py
python tests/test_provider.py
python tests/test_ci.py
python -m unittest discover -s tests -p test_release.py -v
```

Local tests use scoped HTTP API fixtures with real network and subprocess calls disabled. For end-to-end verification, use a separate Runtime port and data directory and run an actual Hermes conversation against a synthetic memory library. GitHub Actions packages the exact release tag and publishes its checksum.
