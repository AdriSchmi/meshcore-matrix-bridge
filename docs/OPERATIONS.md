# Operator guide

## Bot session

Use a new local account reserved for this bridge. Do not reuse your personal access token, a device from a client that has already uploaded encryption keys, an admin token or a bot shared with another bridge. The bot needs permission to create rooms and invite the owner. It does not need to be a server administrator.

- **Synapse with password login:** create a non-admin account, then use a trusted local Matrix tool to make a fresh [client login](https://spec.matrix.org/latest/client-server-api/#post_matrixclientv3login) without starting an encryption client. Use the `access_token` and `device_id` from that *same* login. Do not request a refreshing session. The bridge does not refresh expiring tokens.
- **Synapse with Matrix Authentication Service:** use your server's `mas-cli manage issue-compatibility-token --help`. On MAS 1.31 the positional arguments are the dedicated bot's localpart and a new device ID. Follow your installation's configuration-file convention. Do not grant the Synapse admin flag. Treat the result as a password. Run the command only from a private administrator console without session recording.

Use a unique alphanumeric device ID. Do not log out that device after provisioning. The bridge checks `whoami` against the bot and device IDs before it connects to the radio. Stop and investigate a mismatch rather than deleting the store.

## Files and permissions

The default private directory sits next to the repository. `python3 -m meshbridge.setup --help` lists the options. If you choose a different directory, change both paths in your local Compose override. Never give the application access to the whole directory.

| Relative path | Purpose | Mount |
| --- | --- | --- |
| `config/config.json` | Matrix identities, radio pin, origin, policy | `/cfg/config.json`, read-only |
| `config/service.json` | Bot device, access token and a random local encryption key | `/cfg/service.json`, read-only |
| `config/senders.json` | Optional scoped application service credential | `/cfg/senders.json`, read-only |
| `synapse/registration.yaml` | Optional server registration, including both service tokens | Synapse only |
| `state/live/` | Room bindings, queue, replay records, health, device stores and lock | `/state/live`, writable |

Use private directories (`0700`) and single-link regular files (`0600`) owned by the process reading them. The example uses UID 991 inside the bridge container. Adapt the **host** owner if rootless Docker or a user namespace remaps that UID. Do not fix permission failures with `chmod 777` or by disabling container hardening. The `check` command does not log in, inspect the radio, or prove the token works.

### Settings

The setup command writes all settings. Never commit your generated files. For reference, the configurable fields are:

| Field | Meaning |
| --- | --- |
| `owner`, `bot` | Distinct local Matrix IDs, for example `@pilot:example.org` and `@relay:example.org`. `mcrf_` is reserved. |
| `homeserver` | Client API origin, e.g. `https://matrix.example.org`, no path or redirect. Use the internal service origin only on a trusted isolated network. |
| `allow_insecure_http` | `false` unless `--internal-http` is explicitly selected. Plain HTTP exposes credentials to observers. |
| `radio_host`, `radio_port` | Reachable Companion hostname or IPv4 address and TCP port (default `5000`). Container `localhost` is not the Docker host. |
| `radio_sha256` | SHA-256 of the **32 decoded bytes** of the public key. Setup computes it locally. Not a password or a private key. |
| `radio_name` | Extra exact display-name check, optional. Changing a pinned name blocks the connection until the configuration matches. |
| `allow_tx` | Boolean. Default `false`. Applies to both channel and direct transmissions. |
| `virtual_senders` | Boolean. Set at provisioning. Requires the matching private registration. |
| `marker` | Custom Matrix state type used to bind rooms to the local ledger. Leave it unchanged. |

## Virtual senders

This opt-in feature is intended for Synapse operators. It uses an application service with no inbound URL and `io.element.msc4190` device support. On a new installation:

1. Run `python3 -m meshbridge.setup --senders` instead of the default setup. Keep the two generated token files together and private.
2. Inspect the generated user namespace locally. It matches only `@mcrf_` followed by 40 lowercase hex digits on your own domain. The technical sender is `mcrf_bridge`. Confirm the namespace is unused and does not overlap another registration.
3. Install **only** `../meshcore-runtime/synapse/registration.yaml` for the Synapse process, read-only and accessible to its UID. JSON syntax in this file is valid YAML. Append the file's path inside Synapse to the existing list; do not replace other registrations:

   ```yaml
   app_service_config_files:
     # keep any existing entries here
     - /data/meshcore-senders.yaml
   ```

4. Validate the server configuration and restart Synapse in a maintenance window. No inbound bridge port, webhook, reverse proxy or OAuth client is needed. Complete the [installation](../README.md#install).

On plain channel messages with a usable `Name: text` prefix, the bridge assigns one virtual Matrix user per name **and channel**. Names can be spoofed. Equal names in a channel can represent different people. Nicknames become server-visible membership data. The bot handles DMs, control traffic, ambiguous or reserved names and new names over the limits (12 new identities per ten minutes, 100 per channel, 240 overall). The limits count identities, not messages. Do not remove the registration or change sender mode while enrolled identities or pending sends exist.

**Profile privacy:** The bridge sets each virtual user's **global Matrix display name** to the radio nickname. Room encryption and disabled room federation do not hide that profile. Depending on Synapse policy, people outside the room may be able to look it up. The loopback tests use these server-wide settings:

```yaml
require_auth_for_profile_requests: true
limit_profile_requests_to_users_who_share_rooms: true
allow_profile_lookup_over_federation: false
```

Review the impact on other users before changing these settings. Test profile access from an unrelated account before enabling virtual senders, or leave them disabled if the names must stay private.

## Delivery and recovery

The Companion has one TCP client. This program only supports Companion firmware 1.19.0 on the M7 and checks 40 channel slots. It does not configure the device. It reads the pending inbox rather than a history archive. An interruption between reading a frame and storing it can lose that frame. Non-text frames are skipped. A full local queue stops further reads at 9,000 entries. The Companion's own buffer is finite.

Receive-only still drains the inbox. Join every intended room to let it deliver messages. For a known contact with an unambiguous six-byte prefix, a DM opens or reuses its own room. If the sender cannot be resolved **on receipt**, the text goes to the control room without a reply route. If a DM is already queued for a specific contact but its room is missing, it stays queued under the original full key while that contact is missing or ambiguous. A pending room creation blocks other new DM rooms, not delivery to existing rooms. With exactly one eligible contact at initial setup, the bridge also opens that DM automatically.

The bridge rechecks membership, encryption, power levels and the opaque room binding. It validates the destination, channel fingerprint or contact and clock again before sending. A display-name change never redirects a conversation. Changes in channel configuration block connection rather than silently reassigning an old room. There is no automatic remapping. Restore the original radio configuration or provision a separate installation with a fresh bot session and state after taking a backup.

### Backup, upgrade and rollback

1. Wait until pending deliveries have drained. Send `!pause` in the control room and wait for confirmation. Stop the container and confirm it exited. Never run two instances or clone a live device store.
2. Back up `config/`, `state/` and, if enabled, `synapse/` together while stopped. Encrypt the backup. Protect your homeserver, its signing keys and database separately. The bridge state is not a copy of your entire Matrix history.
3. Read the release notes. Pin `BRIDGE_IMAGE` to the chosen tag or `ghcr.io/adrischmi/meshcore-matrix-bridge@sha256:…` and use the same setting for `docker compose pull`, `docker compose run --rm --no-deps meshcore check` and `docker compose up -d`. A local image archive can be loaded instead. Recheck health, then `!resume` with the other TCP client disconnected.
4. If necessary, stop the new container and use the previous image **only if** it supports the current state format. Never restore an older crypto database over a newer session. Do not use `down -v` to repair a failed start.

### Troubleshooting

| Symptom | Check |
| --- | --- |
| `BRIDGE_START_FAILED` | Verify private file modes, UID, JSON types, state path and absence of another running instance. |
| `BRIDGE_RETRY` | Check the bot session, exact client API origin, TLS, homeserver support, service registration and original room bindings. A room creation with an uncertain result stops rather than duplicating a room. |
| `M7_LINK` | Check TCP reachability from the container, sole client, model, firmware, public key pin and optional display name. Do not open a second connection to test it. |
| `M7_WRITER` | Verify the appservice, device support, membership and active owner devices. A pending sender transaction is not resent as the bot. |
| Healthy but no messages | Check `!status`, invitations and whether the bridge is paused. Health only checks a recent Matrix sync plus a connection or explicit pause. |
| Replies do not transmit | Check `allow_tx`, membership, clock (90 s maximum skew), message age (115 s), byte lengths, device keys and the five-second guard. Do not retry blindly. |

Health checks read local aggregate state. `docker compose exec meshcore /opt/venv/bin/python -EB -m meshbridge health` exits zero on success. Never post raw state, configuration, tokens, radio frames or logs in an issue.
