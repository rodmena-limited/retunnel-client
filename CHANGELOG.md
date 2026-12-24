# Changelog

## 3.6.1 (2026-12-24)

- **Header values keep their bytes.** An app that sent a Latin-1 character in a
  header, as Node does with `filename="größe.pdf"`, made the whole response a
  502. UTF-8 values arrived damaged in both directions. The client now passes
  the bytes on as they are. Only a visitor's header that is not UTF-8 changes:
  your app receives it as UTF-8.
- **A POST no longer fails when your app closes an idle connection.** The client
  kept connections to your app open longer than many servers do. If your app
  closed one while a request was on its way, the visitor got a 502. The client
  now stops using a connection after 1.5 seconds without a request.
- **A cookie that your app sets on a WebSocket upgrade reaches the visitor**,
  with the other headers of that answer.
- **Slow uploads of one visitor leave room for the others.** One address could
  fill the 64 MiB that the client keeps for unfinished uploads, and the uploads
  of other visitors got a 502. One address now gets half, and the answer above it is 503.
- After a lost connection the client tries again within half a second, if the
  connection had worked for at least 30 seconds. Before, it waited up to 1.5
  seconds.
- It works with `websockets` 17.

## 3.6.0 (2026-12-24)

- **Python 3.11 is the oldest supported version.** Python 3.9 and 3.10 no
  longer get security fixes. On those versions pip installs 3.5.0, which stays
  available and gets no more fixes.
- **Connecting from Python keeps your account.** `ReTunnelClient(url, "")`
  followed by `connect()` registered a new account and replaced the token in
  `~/.retunnel.conf`. It now uses the saved token. The command line was not
  affected.
- `ReTunnelClient()` needs no arguments and works with `async with`.
- **Your WebSocket app no longer receives a close code it must not get.** When a
  visitor closed a WebSocket without a code, which is what `socket.close()` does
  in a browser, the client passed the reserved code 1005 to your app. A Node
  server on the `ws` package without an `error` handler exited on it. Your app
  now gets 1000, and 1001 when the visitor's connection dropped.
- **`retunnel start` refuses a file it does not fully understand.** An unknown
  key was ignored, so a tunnel with `basic_auth:` in place of `auth:` was open
  to everyone. The client now names the key and exits with code 2. The message
  never contains a password or a token from the file.
- A variable that is not set stops `retunnel start` with its name. Earlier
  versions sent the text `${RETUNNEL_AUTH_TOKEN}` as the token.
- `${NAME}` also works inside a longer value, for example
  `auth: demo:${PASSWORD}`.
- `retunnel start` connects to `wss://retunnel.net` when the file has no
  `server_addr`. It used to try `localhost:6400`. `RETUNNEL_SERVER` and
  `log_level` in the file now work with `start`.
- `retunnel config --example` prints a file that works with the hosted service.
- The first run waits up to 30 seconds for the registration instead of 2.
- A client with several tunnels resets a request for a tunnel it does not have.

## 3.5.0 (2026-12-23)

- **A slow or stalled visitor no longer holds up the others.** Earlier
  versions stopped serving the whole tunnel when one caller stopped reading
  a large response. The client and server now track how much each request has
  read and pause only that one (protocol v3). It needs protocol v3 on
  the server too. With an older server the client behaves as 3.4.0 did.
- **Busy tunnels start reliably.** A request that arrived while the client was
  still registering its tunnels made the start fail, and a client with several
  busy names could give up with exit code 75.
- **WebSocket bursts are delivered.** A visitor who sent about 1,000 messages
  faster than the local app read them was disconnected. The client now makes
  the sender wait.
- **WebSocket connections to your app are closed when the visitor leaves.** An
  app that sends without ever reading its socket kept a connection open for
  each such visitor until the client stopped. The client now waits 5 seconds
  for the app to answer the close and then drops the connection.
- **Much faster transfers.** Traffic between client and server is no longer
  compressed. On our test machine a download that is already compressed went
  from 11 MiB/s to over 500 MiB/s. Uncompressed text now uses more bandwidth on the
  uplink, so serve large text files with gzip from your own app if that
  matters.
- **Faster recovery after a server restart.** When the server cannot be
  reached, the client waits at most 5 seconds between attempts for the first
  10 minutes. It used to back off to 60 seconds. If the server's proxy
  answers 502, 503 or 504, the limit is still 10 seconds.
- A response header of up to 32 KB from the local app is relayed. One over
  8 KB used to give the visitor a 502.
- `retunnel hostname verify` says that the certificate is issued
  automatically. It used to tell you to wait for an operator.
- Requires aiohttp 3.14.4 and msgpack 1.2.3 on Python 3.10 and newer, because
  earlier versions have known vulnerabilities. No fixed aiohttp exists for
  Python 3.9, so use a newer Python if you can.

## 3.4.0 (2026-11-22)

- **`retunnel account email <address>`, `retunnel account verify <code>` and
  `retunnel account show`.** Accounts created by the CLI have no e-mail
  address. These commands send a 10-character code to an address you give
  and record the address on the account once you enter the code. When the
  server starts requiring it, a verified address is needed to claim a new
  custom hostname. Hostnames you already hold are not affected.
- **`--token` no longer stays in the process list.** On Linux and macOS the
  client restarts itself at launch with the token moved into
  `RETUNNEL_AUTH_TOKEN`. After that restart, which takes a fraction of a
  second, `ps` shows the command without the token. A wrapper that started the client (sudo, `uv run`,
  `docker exec`) still shows the token in its own command line. On Windows,
  or when run as `python -m`, the client prints a warning instead.
- A session that took a name over from another session of the same account
  keeps it while it stays connected, as long as the claims against it come
  less than 120 s apart. The server answers each of them with `NAME_BUSY`.
  The client retries as it does for other refusals and stops with exit code
  75 when its retries run out.

## 3.3.3 (2026-11-21)

- **A second session on the same account no longer fights the first one.**
  When two `retunnel` processes on one account ask for the same subdomain,
  the server now closes the older control connection with WebSocket code
  4409. 3.3.3 stops with exit code 69 and names the URL it lost. Earlier
  versions reconnected, took the name back and were closed again, every second
  or two, for as long as both ran.
- `--token` help now says that other users on the machine can read it in
  `ps`, and points to `RETUNNEL_AUTH_TOKEN` and the saved config instead.
- The README links https://retunnel.com for documentation. The unused
  `VERSION` file (it still said 3.1.2) is gone.
- Removed an unused fallback for websockets versions older than 14 (the
  supported range is 14-16). No behaviour change. Tests now pin the refusal
  message shown to users, the backoff doubling and the jitter range (found by
  a mutation-testing trial, #102).

## 3.3.2 (2026-09-27)

- **Back within 10 s of a server restart, not up to 60 s.** When the edge
  answers a reconnect with 502, 503 or 504 (it is up, the tunnel server
  behind it is restarting), the client retries at most every 10 s, even if
  its backoff had already grown to 60 s. Every other failure (host
  unreachable, 429, a refusal) keeps the 60 s cap. Measured on the
  2026-09-27 reboot: tunnels on 3.3.1 came back 36-44 s after the server.

## 3.3.1 (2026-09-27)

- `retunnel.core.exceptions.handle_api_error` is removed. Nothing in the
  package used it.
- A local app that restarts on the other loopback family (127.0.0.1 <-> ::1)
  is followed without restarting `retunnel`. Before, the first family that
  answered was the only one tried for the rest of the process, so every
  request failed after such a restart.
- A REST reply whose body is JSON but not an object (for example a list) now
  raises `APIError` instead of being returned to callers that expect a dict.

## 3.3.0 (2026-09-27)

Behaviour changes that matter to anyone running `retunnel` under a supervisor
(systemd, supervice, a shell loop).

- **The client no longer gives up on a server that says "try again later".**
  `SERVICE_UNAVAILABLE` (database blip), `POOL_EXHAUSTED`,
  `TUNNEL_CREATE_FAILED` and `HOSTNAME_NO_CERTIFICATE` (certificate still
  being issued) are now retried forever, once a minute at most. Before, six
  such refusals in a row made the client exit.
- **Retry-budget exhaustion now exits 75 (EX_TEMPFAIL), not 69.** 69 still
  means a real refusal (bad token, name not yours, invalid request) that
  restarting cannot fix. 75 means "restart me later". Configure supervisors to
  restart on 75 and not on 69.
- **Reconnect backoff never exceeds 60 s** (jitter used to stretch it to 90 s).
- **A slow or hung local app can no longer freeze the tunnel.** HTTP and
  WebSocket traffic use separate connection pools (256 each, the server's own
  stream limit). Waiting for a pool slot or a local connection times out after
  30 s. A request the server has abandoned is cancelled locally.
- **Request bodies buffered at once are capped at 64 MiB per process.** Past
  that, new requests are refused instead of exhausting memory on a small
  machine.
- Dependency floors raised to releases with no known advisories, and ceilings
  added at the next major version. `aiofiles` removed (unused).
- Removed `APIClient.verify_token` and `APIClient.reactivate_token`: both
  called server endpoints that no longer exist.

## 3.2.4

- `--spa` tunnels are served on their own origin, `https://<id>.retunnel.net`.
  The shared-origin warning is gone.

## 3.2.3

- Group options work after nested subcommands, e.g. `retunnel hostname list --json`.

## 3.2.2

- The client never overwrites or deletes an unreadable `~/.retunnel.conf`
  (exit 78). Basic auth compared per RFC 7617. Registration throttling is
  reported clearly.
