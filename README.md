# MeshCore Matrix Bridge

[![Container tests](https://github.com/AdriSchmi/meshcore-matrix-bridge/actions/workflows/container.yml/badge.svg?branch=main)](https://github.com/AdriSchmi/meshcore-matrix-bridge/actions/workflows/container.yml) · [Releases](https://github.com/AdriSchmi/meshcore-matrix-bridge/releases) · [Deutsch](docs/DE.md)

Read MeshCore channels and direct messages in encrypted Matrix rooms. One bridge connects **one Matrix owner to one TCP Companion**. It creates a private Space, a control room and separate rooms for radio conversations. You can use any compatible Matrix client. Clients that read `m.bridge` can also group these rooms under MeshCore.

```text
Matrix client ↔ Synapse ↔ bridge container ↔ Companion on your LAN ↔ radio
                  encrypted rooms         plain TCP             LoRa
```

**Receive-only on first start.** Receiving consumes the Companion's pending inbox, even if you have not joined the rooms yet. When you enable sending, a text in a channel room can become a public radio transmission. Matrix encryption ends at the bridge. Do not treat a channel nickname as proof of identity.

## What you need

- An Elecrow ThinkNode M7 running MeshCore Companion **1.19.0**, with TCP enabled, a working clock and channels configured. The driver deliberately checks the M7 model, protocol layout and firmware. Other devices, firmware versions, BLE, USB and repeater firmware are not supported by this release.
- The Companion's full **public** key from a trusted copy of its contact information. Never export its private key for setup. Close the MeshCore app before starting the bridge. A second TCP client can disconnect the first.
- A Synapse homeserver supporting private non-federated room version 11, two local accounts (your own and a dedicated, non-admin bot), and an unused bot device session. The Matrix server name must be a DNS name or IPv4 address without a port. The client API origin may include a port. See [getting a bot session](docs/OPERATIONS.md#bot-session).
- Linux with Docker Compose v2 and Python 3.11+ for the offline setup command. The container runs Python 3.13 as UID/GID `991:991`. The examples assume standard rootful Docker without user namespace mapping.

## Install

```sh
git clone --branch v0.1.0 --depth 1 https://github.com/AdriSchmi/meshcore-matrix-bridge.git
cd meshcore-matrix-bridge
python3 -m meshbridge.setup
```

Setup prompts for your Matrix IDs, the HTTPS origin (for example `https://matrix.example.org`), the Companion address, public key and bot session. The token prompt is hidden. It runs offline and creates a new private directory **outside** the checkout: `../meshcore-runtime/`. It refuses to overwrite an existing installation.

By default the bot posts channel text including the nickname. For a different Matrix sender per nickname and channel, run setup **once with `--senders` instead** and follow [the Synapse registration steps](docs/OPERATIONS.md#virtual-senders) before starting. You don't need an application service for the default mode.

```sh
sudo chown -R 991:991 ../meshcore-runtime/config ../meshcore-runtime/state
docker compose config --quiet
docker compose pull
docker compose run --rm --no-deps meshcore check
docker compose up -d
docker compose ps
```

If the registry requires authentication, use the [public release archive](#install-without-a-registry-login) instead of `docker compose pull`. A local build also works: `docker build --target release -t ghcr.io/adrischmi/meshcore-matrix-bridge:0.1.0 .`.

`check` only checks local settings and permissions. Once the service is healthy, accept the invitations in your Matrix client, **including each chat**. Joining the Space alone doesn't join the rooms. Send `!status` in **MeshCore · Steuerung**. The control room never forwards commands to the radio as messages. The bot's notices are in German; English aliases are listed below.

| Control room | What happens |
| --- | --- |
| `!status` | Shows the link, traffic counters and pending deliveries. |
| `!pause` | Releases the TCP connection. Wait for confirmation before opening another app. |
| `!resume` or `!weiter` | Reconnects after you close the other app. Pause survives restarts. |
| `!contacts` or `!kontakte` | Lists uniquely addressable chat contacts in the control room. |
| `!dm 1` | Opens the first listed contact's private room. This sends nothing over the air. |
| `!help` or `!hilfe` | Shows the command summary. |

## Enable replies

Check your local rules for radio operation and verify the rooms first. Stop the service, edit `../meshcore-runtime/config/config.json` locally, change `"allow_tx": false` to `true`, preserve ownership and mode `0600`, then run `docker compose up -d`. To prevent transmission, reverse the change. Never put tokens or channel keys in Compose.

Only recent, decrypted text messages from the configured owner in the bound room are eligible. A reply stays in the same room. Edits, attachments, commands, multi-line text and ambiguous destinations are not transmitted. The limit is **152 UTF-8 bytes** in channels, **160** in DMs, with at least five seconds between sends. Failed or uncertain radio sends are not automatically repeated. A radio acknowledgement is not a read receipt.

## Install without a registry login

GitHub Releases includes the same tested Docker images. On the Docker host, choose `amd64` for x86-64 or `arm64` for a 64-bit ARM system. Run this from the checkout after the ownership step:

```sh
(
  set -eu
  arch=amd64  # change to arm64 if needed
  url=https://github.com/AdriSchmi/meshcore-matrix-bridge/releases/download/v0.1.0
  file=meshcore-matrix-bridge-$arch.tar.gz
  dir=$(mktemp -d)
  cd "$dir"
  curl -fsSLO "$url/SHA256SUMS"
  curl -fsSLO "$url/$file"
  grep -F "  $file" SHA256SUMS | sha256sum --check -
  docker load -i "$file"
  docker tag "ghcr.io/adrischmi/meshcore-matrix-bridge:0.1.0-$arch" ghcr.io/adrischmi/meshcore-matrix-bridge:0.1.0
)
docker compose run --rm --no-deps --pull never meshcore check
docker compose up -d --pull never
```

Checksums detect download corruption. Both files come from the same GitHub release. For production, pin an independently reviewed image digest instead of tracking `latest`.

## Further reading

- [Setup details, upgrades, backup and troubleshooting](docs/OPERATIONS.md)
- [Security boundaries and private reporting](SECURITY.md)
- [Building and running the offline integration suite](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md) · [MIT license](LICENSE)

This is an independent project. It is not affiliated with MeshCore, Elecrow, Matrix or the makers of any Matrix client.
