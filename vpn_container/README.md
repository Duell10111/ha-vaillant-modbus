# VPN container

Some installations reach the gateway's Modbus TCP server only through the
OpenVPN server that runs on the gateway itself. This Compose stack provides
that path:

- `gluetun` is the OpenVPN client. It owns the network namespace, the routes,
  and the firewall, and it publishes TCP port `5020` on the host.
- `modbus-forwarder` shares Gluetun's namespace and relays every incoming TCP
  connection unchanged to the gateway's Modbus port inside the tunnel
  (`10.3.0.1:5020`).
- `ntp` is an optional local NTP server for the gateway. It is off by default;
  see [Gateway clock](#gateway-clock).

Home Assistant then connects its Modbus TCP hub to `<docker-host>:5020`.

The CA certificate, client certificate, client key, and `modbus.ovpn` are
runtime mounts. Never commit or publish them. Give the key file mode `600`
on the host; otherwise OpenVPN warns that it is group or others accessible:

```bash
chmod 600 client1.key
```

## Gateway clock

The gateway's OpenVPN server checks the validity period of the client
certificate against its own clock. The gateway keeps poor time across a power
loss, and its web UI cannot set a default route or a DNS server for a static
IP address. So the clock needs attention.

### Symptom

After the heating system or the gateway lost power (for example, during heat
pump maintenance), every entity of the integration becomes unavailable and
stays unavailable, although the gateway and the heat pump run normally.

The gateway log (web UI) shows a date years in the past and rejects every VPN
handshake:

```text
openvpn0: VERIFY ERROR: depth=1, error=certificate is not yet valid: ... CN=emblinux ...
openvpn0: TLS Error: TLS handshake failed
```

Gluetun logs the client side of the same failure every 30 seconds:

```text
[openvpn] TLS Error: TLS key negotiation failed to occur within 20 seconds (check your network connectivity)
[openvpn] SIGUSR1[soft,tls-error] received, process restarting
```

### Immediate fix

Set the gateway's clock. Logging in to the gateway web UI set the date from
the browser in the observed case:

```text
webconfig: [user]: login, SID '...'
time.sh: Set date to '...'
```

The tunnel recovers on its own a few minutes later. Gluetun then logs
`Initialization Sequence Completed`, and the integration's entities return.
No container restart is needed.

### Permanent fix: NTP from the local network

Configure NTP in the gateway web UI so that the clock corrects itself after
every boot. With a static IP address, the gateway may have no default route and
no DNS server, and its web UI offers no network settings to add them. Then
external NTP servers fail in both forms:

| NTP server entered | Gateway log |
| --- | --- |
| Host name, e.g. `europe.pool.ntp.org` | `ntpdate: name server cannot be used: Temporary failure in name resolution` |
| Public IP address | `ntpdate: no servers can be used, exiting` |

In that case, serve NTP from a host in the gateway's own subnet, such as the
host running this stack:

1. Start the optional NTP service:

   ```bash
   docker compose --profile ntp up -d
   ```

   The container synchronizes with public servers and serves time on
   `123/udp`. Its healthcheck runs `chronyc tracking`.

2. Enter the Docker host's LAN address (for example `192.0.2.20`) as the NTP
   server in the gateway web UI and save.

3. Check the gateway log. A working setup shows:

   ```text
   systemd-timesyncd: Synchronized to time server for the first time 192.0.2.20:123 (192.0.2.20).
   ntpdate: adjust time server 192.0.2.20 offset 0.000201 sec
   time.sh: Time successfully synchronized!
   ```

To check the NTP server on its own, run these on the Docker host:

```bash
docker compose exec ntp chronyc serverstats
tcpdump -ni any udp port 123
```

`NTP packets received` must increase and `NTP packets dropped` must stay at
`0`. `tcpdump` must show a server reply for each client request. A query from
a desktop machine is not a reliable test: in the observed case, a macOS client
in the same subnet received no replies although the server sent them.

A gateway whose real-time clock battery is empty loses the time on every power
loss. NTP corrects it after boot, but the tunnel stays down until the first
successful synchronization.

## Gluetun log noise

The tunnel reaches only the gateway, so Gluetun's Internet-facing defaults fail
and fill the log. The Compose file already sets the following:

| Setting | Removes |
| --- | --- |
| `HEALTH_TARGET_ADDRESSES=10.3.0.1:5020` | `healthcheck failed: full periodic check` (TCP dial to cloudflare.com/github.com every 5 minutes) |
| `HEALTH_ICMP_TARGET_IPS=10.3.0.1` | `healthcheck failed: small periodic check` (every minute) |
| `PUBLICIP_ENABLED=off` | `getting public IP address information: ... all fetchers failed` |
| `VERSION_INFORMATION=off` | `cannot get version information` |
| `DNS_SERVER=off`, `BLOCK_MALICIOUS=off` | `downloading block lists failed`, `DNS server address ... is not in local subnets` |

`HEALTH_TARGET_ADDRESSES` uses the Modbus port. Gluetun performs a TLS
handshake only for port `443`, so the full check is a plain TCP connect. It
proves that the tunnel is up and that the gateway accepts connections. It is
not a Modbus protocol test. The small check sends a ping through the tunnel. If
Gluetun cannot send ICMP, it falls back to a DNS lookup of `github.com` against
hard-coded public resolvers, which always fails here.

`HEALTH_RESTART_VPN=off` keeps a failed check from restarting the tunnel. The
checks still run and log failures.

Older examples use `PUBLICIP_GET_PERIOD=0` and `FIREWALL_DEBUG=on`. Current
Gluetun ignores the first. It warns about the second as obsolete, and the
replacement `FIREWALL_IPTABLES_LOG_LEVEL` overrides it.

These messages remain and are harmless:

- `DNS upstream address ... is private`: Gluetun checks this while reading
  its settings, even with the DNS server off.
- `No server certificate verification method has been enabled`: adding
  `remote-cert-tls server` to `modbus.ovpn` would fix this. It was not tested
  against the gateway's server certificate and can prevent the tunnel from
  starting.
- `[MTU discovery] getting VPN routes: VPN route not found`: Gluetun has no
  setting to skip MTU discovery for OpenVPN. The tunnel uses MTU 1500.

## Serial link timeouts

The gateway talks to the heating system over an internal serial link. Its log
may show this sequence repeatedly:

```text
ISE: reconnect to ISE Modul
ISE: Timeout gefunden
ISE: Zu viele Timeouts
```

It reconnects on its own (`Everything is okay`). If the integration shows
gaps at the same times, check the interface module and its cable in the heat
pump, especially after maintenance work.
