# 0004. Force IPv4 DNS resolution for database connections

- Status: Accepted
- Date: 2026-11-28
- Module: M1

## Context
The first real connection attempt to our Neon Postgres instance failed with a bare `TimeoutError` and no further detail. Before changing any connection code, we isolated the cause at the network layer: `Test-NetConnection` showed the hostname resolves to three IPv6 addresses, all three of which **failed** a raw TCP connect, while the IPv4 address succeeded instantly. The network advertises IPv6 (DNS returns `AAAA` records) but IPv6 isn't actually routable from this machine — a common failure mode on home networks/ISPs with a broken IPv6 tunnel.

This matters beyond this one laptop: Python's `asyncio` has no built-in Happy-Eyeballs (RFC 8305) behavior. Given multiple DNS results, it tries them in order and lets each one hit its *full* connect timeout before trying the next, rather than racing them. One black-holed IPv6 address is therefore enough to make a connection effectively unusable even though a working IPv4 address exists right next to it in the same DNS answer.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Do nothing, ask the user to fix their router/ISP IPv6 | Not our problem to patch | Not actionable for a reader of this project; also a real production deployment can land on a network with the same issue |
| Connect directly to the resolved IPv4 literal instead of the hostname | Simple | Breaks TLS SNI: Neon's proxy routes connections by hostname, so connecting by bare IP can misroute or fail the TLS handshake entirely |
| Increase the connect timeout so IPv6 eventually fails and IPv4 is tried | No code structure change | Just makes every connection slow (multiple seconds), rather than fixing the actual problem |
| **Monkeypatch `socket.getaddrinfo` to return IPv4 results only** ✅ | Fixes the root cause (never attempts the black-holed address) without touching TLS/SNI — the hostname string still flows through to `server_hostname` unchanged | Process-wide and somewhat blunt; must be toggleable, since a real deployment platform may have working IPv6 |

## Decision
`dispatch.db.session.prefer_ipv4_dns()` monkeypatches `socket.getaddrinfo` once per process to force `AF_INET`, called from `create_engine()` when `settings.force_ipv4_dns` is `True` (the default). It only affects which IP address gets dialed — the hostname itself is untouched, so TLS SNI and certificate verification still work correctly against the real hostname. The setting exists specifically so this can be turned off on a hosting platform where IPv6 actually works.

## Consequences
- Positive: the app connects reliably on a network with broken IPv6, without needing the user to change router/OS settings.
- Positive: diagnosed with the right method — TCP-level testing (`Test-NetConnection`) to isolate network vs. application-code failure *before* writing a fix, rather than guessing at the connection string or credentials.
- Negative: this is a process-wide patch (it affects all DNS resolution in the process, not just the DB connection) because asyncio's resolver gives no clean per-call hook to scope it narrower.
- Revisit when: deploying to a platform with confirmed working IPv6 — set `FORCE_IPV4_DNS=false`. If Python/asyncio ever ships real Happy-Eyeballs support, this patch becomes unnecessary and should be removed, not just disabled.

## Interview talking point
"A database connection was timing out with no useful error. Instead of guessing at the connection string, I isolated it at the network layer first — a raw TCP test showed all three IPv6 addresses for the host failing while IPv4 succeeded instantly, which told me it was a routing problem, not a credentials or code problem. asyncio has no Happy-Eyeballs fallback, so I fixed it by forcing IPv4-only DNS resolution for that process, scoped through a config flag so it can be disabled wherever IPv6 actually works. The fix only changes which IP gets dialed; the hostname still flows through to TLS, so it doesn't break Neon's SNI-based connection routing."
