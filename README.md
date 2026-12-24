# reTunnel client

[![PyPI](https://img.shields.io/pypi/v/retunnel.svg)](https://pypi.org/project/retunnel/)
[![Python versions](https://img.shields.io/pypi/pyversions/retunnel.svg)](https://pypi.org/project/retunnel/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/rodmena-limited/retunnel-client/blob/main/LICENSE)

`retunnel` gives a web server on your own machine a public HTTPS address. Use it to receive webhooks while you
debug, or to show someone work that is not deployed yet.

```bash
pipx install retunnel
retunnel http 3000
```

```
Connecting to ReTunnel server...
https://cheerful-lovelace.retunnel.net

Forwarding https://cheerful-lovelace.retunnel.net -> localhost:3000

Press Ctrl+C to stop
```

The first run creates an account for the machine and saves its token in `~/.retunnel.conf`. You do not enter an
email address.

The client needs Python 3.11 or newer. On an older Python, pip installs version 3.5.0, which gets no more fixes.

## Common tasks

| Task | Command |
|---|---|
| Ask for the name you had before | `retunnel http 3000 --subdomain cheerful-lovelace` |
| Ask visitors for a password | `retunnel http 3000 --auth demo:choose-a-password` |
| Use your own domain | `retunnel http 3000 --hostname dev.example.com` |
| Print the address as JSON | `retunnel --json http 3000` |
| Start every tunnel in `retunnel.yml` | `retunnel start` |

`--subdomain` works with a name that your account already has. For a name of your choice,
[use your own domain](https://retunnel.com/docs/custom-domains/).

Your app sees visitors as local connections, so a rule that trusts `localhost` lets everyone in. Read
[what a tunnel exposes](https://retunnel.com/docs/security/) before you leave one running.

## Several tunnels

```yaml
# retunnel.yml
tunnels:
  - name: web
    protocol: http
    local_port: 3000
  - name: preview
    protocol: http
    local_port: 5173
    auth: demo:${PREVIEW_PASSWORD}
```

A value written as `${NAME}` is read from the environment. `retunnel config --example` prints a file to start from.

## From Python

```python
import asyncio

from retunnel import ReTunnelClient, TunnelConfig


async def main():
    async with ReTunnelClient() as client:
        tunnel = await client.request_tunnel(TunnelConfig("http", 3000))
        print(tunnel.url)
        await asyncio.sleep(60)


asyncio.run(main())
```

## Documentation

- [Quick start](https://retunnel.com/docs/)
- [Configuration and environment variables](https://retunnel.com/docs/configuration/)
- [Run as a service](https://retunnel.com/docs/run-as-a-service/)
- [Limits](https://retunnel.com/docs/limits/)
- [Error messages and exit codes](https://retunnel.com/docs/errors/)
- [Changelog](https://retunnel.com/changelog/)

## Work on the client

```bash
git clone https://github.com/rodmena-limited/retunnel-client
cd retunnel-client
make install-dev
make check
```

`make check` runs the formatters, the linters, mypy in strict mode and the tests.

## Licence

MIT. reTunnel is a product of [RODMENA LIMITED](https://rodmena.com).
