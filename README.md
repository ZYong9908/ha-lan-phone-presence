# LAN Phone Presence

[简体中文](README.zh-CN.md)

Observe whether a phone is reachable over the local network from Home Assistant. Each configured phone has its own **Presence Observation** sensor. A phone can be at home while asleep, disconnected from Wi-Fi, or using an address that changed. Treat the sensor state as an observation of network presence.

## Requirements

- Home Assistant 2026.12.0 or later running on Linux. Home Assistant and the phone need direct access to the same IPv4 segment through an ARP-capable interface. Routed VLANs, most isolated container bridges, and Wi-Fi client isolation can prevent a direct observation.
- The Home Assistant runtime needs `ip` and, when ICMP is enabled, `ping`. The integration supports iproute2 and iputils as well as the BusyBox commands shipped in Home Assistant Container. It has zero additional Python dependencies.
- UDP and direct ARP confirmation use Linux packet sockets and kernel receive timestamps. The Home Assistant process needs `CAP_NET_RAW` for these modes. On Home Assistant Container, host networking commonly provides access to the phone's local segment. Check the capability and executable availability in the actual Core container, including on Home Assistant OS. This version was tested on standalone Linux Core.
- Reserve an IPv4 address in DHCP or configure a stable address. For an optional expected MAC, use the actual address shown by the phone for its home Wi-Fi network. If the phone rotates its private address, update the reservation, address and expected MAC. For a phone that uses different addresses on multiple networks, each entry observes one address independently.

## Install and configure

**Marketplace** · Open **Settings → Marketplace** and search for **LAN Phone Presence**. Before catalog inclusion, use the Marketplace menu to add this project's GitHub URL as a custom repository. Open the repository page and select **Install**.

**HACS** · On the HACS page, open **Custom repositories**, enter the URL of this project's GitHub repository, and choose **Integration**. Download **LAN Phone Presence**, then restart Home Assistant.

**Manual** · Copy `custom_components/lan_phone_presence` into the Home Assistant configuration directory under `custom_components`. Restart Home Assistant.

Go to **Settings → Devices & services → Add integration → LAN Phone Presence**. Enter a phone name, the reserved IPv4 address, and optionally the Wi-Fi MAC. For example, use `192.0.2.10` and `02:00:00:00:00:10` as documentation placeholders. Repeat for each phone. Use **Configure** for probe settings and **Reconfigure** for the name, IP, or MAC. The entity stays registered when those values change.

You can save or reconfigure an entry while the phone is offline. The background scanner checks the route after the entry is saved. See **Download diagnostics** for any route or interface problem.

| Option | Default |
| --- | --- |
| ICMP | Enabled, one ping per active check with a 1 s reply deadline |
| UDP | Enabled, targeted mDNS query on port 5353 |
| Direct ARP confirmation | Enabled while pending, at least 30 s apart except at the departure deadline |
| Home polling | 20 s after each completed scan, with local neighbor checks while recently confirmed |
| Away, unknown, or pending polling | 5 s after each completed scan |
| First arrival recheck | 3 s after the first fresh result when confirming arrival |
| Arrival | Two fresh scans within 30 s |
| Departure | 90 s since the last valid reply or kernel reconfirmation, followed by an active recheck |
| Minimum UDP interval | 15 s per phone, doubled while stably home, with an exception for the final departure check |
| ARP and mDNS receive window | 1 s per probe, configurable from 0.1 to 1 s |

Open **Configure** for any phone and choose **Shared polling and confirmation** to set the intervals and confirmation thresholds for all phones. Saving reloads the active phone entries so they use the new settings. Each phone schedules and completes its own scans. Choose **This phone's probes** to adjust ICMP, UDP or ARP for an individual phone.

The first arrival recheck runs once per confirmation window. Further scans use the away or pending interval until arrival is confirmed. Set the recheck delay to 0 to use the regular interval throughout.

Restart Home Assistant after upgrading from 0.1.4 to 0.1.5. Your phones, entities and polling settings carry over. For best results configure the phone's Wi-Fi MAC. If omitted, the integration learns an address from a valid reply while home and must learn it again after a restart.

## How the observation works

**Arrival requires replies in separate scans.** By default, two scans within 30 seconds must receive valid ICMP, ARP or mDNS replies. Multiple replies in one scan count once. The neighbor table alone cannot change an away or unknown phone to home.

**While home, check the local neighbor table first.** During the first half of the departure window after a valid confirmation (45 seconds by default), a matching `REACHABLE` MAC lets the scanner skip ping, UDP and direct ARP. With 20-second polling and an unchanged reachable mapping, checks at 20 and 40 seconds are local and the 60-second check is active. A missing or unhealthy mapping prompts an active check immediately.

The kernel can confirm reachability outside the scanner's receive windows. The integration uses the confirmation age from `ip neigh` to date each new confirmation. When the age is unavailable, the same MAC must move from `STALE`, `DELAY` or `PROBE` to `REACHABLE`. Repeated reads of an old mapping, `DELAY` alone and successful sends cannot extend presence. Proxy replies on the network can still affect the result.

1. **Ping first.** If UDP or direct ARP is enabled and the system needs to resolve or probe the neighbor, the integration also listens for ARP during ping. A phone can answer address resolution while ignoring echo requests.
2. **Try mDNS if needed.** After an unanswered ping or when ICMP is disabled, the scanner can send a rate-limited, direct unicast query for `_services._dns-sd._udp.local.` to the phone on UDP 5353 and listen for ARP at the same time. A reply must come from the target IP and port 5353, repeat the transaction ID and question, and contain a valid service-type PTR answer with a positive TTL. Other UDP ports only trigger an ARP observation window.
3. **Check with direct ARP.** During a pending decision, the scanner can send a direct ARP request if the earlier probes yielded no fresh evidence. An ARP reply must come from the target IP, match the optional expected MAC and be addressed to the local interface. If configured, the expected MAC must also match the current neighbor mapping for ICMP and mDNS replies to count.
4. **Recheck before departure.** At the deadline the scanner retries enabled probes in order, bypassing the normal mDNS and direct ARP intervals as needed. The sensor publishes `away` only after a valid unanswered recheck with no new kernel confirmation. A probe error without fresh evidence restarts the timer on the next valid miss.

Some phones have no advertised services or ignore unicast queries while asleep. A single unanswered mDNS query cannot confirm departure. For ICMP-only observation, disable both UDP and direct ARP in the options.

| State | Meaning |
| --- | --- |
| `unknown` | No confirmed observation yet. |
| `home` | Observed on the local network. |
| `away` | The departure window elapsed and the active recheck completed without a reply. |

The sensor reports the last confirmed state, its confirmation time, and the evidence. Pending arrival and departure appear in diagnostics. After a restart, the sensor restores its last confirmed state and starts a new departure window for a previously home phone.

## Diagnostics and device coverage

Choose **Download diagnostics** on the phone entry. `latest_scan` shows the latest scan and `last_departure_recheck` shows the most recent active recheck. Each confirmed departure saves up to 120 scans from the preceding 180 seconds, including the final check, in `last_departure_scans`. This snapshot survives a return home until the next confirmed departure, entry reload or Home Assistant restart. It stays in memory. Diagnostics omit the phone IP, MAC and advertised service names.

Check `mdns_sent` and `mdns_reply` to distinguish sending a query from accepting a reply. `arp_observed_in` indicates whether an ARP reply arrived during `icmp`, `udp` or `direct_arp`. Compare `checked_at`, `neighbor_before`, `neighbor_after` and `valid_no_reply` to reconstruct the scans leading up to departure.

`icmp_attempts` and `passive_checks` count ping attempts and local-only checks since the entry loaded. `passive_check` identifies a local-only scan. `neighbor_confirmed_age_s` gives seconds since kernel confirmation, and `neighbor_matches_expected_mac` compares the mapping with the configured MAC. Either can be `null` when unavailable. `last_neighbor_renewal_at` records when the integration accepted a new kernel confirmation. `last_fresh_reply_at` still tracks direct replies only. These fields stay in diagnostics.

- `arp_capture_denied` indicates socket access was denied. Check `CAP_NET_RAW`. `arp_capture_failed` indicates the capture or kernel timestamps are unavailable.
- `ping_missing`, `ping_failed`, and `ping_timeout` indicate a missing command, a process error, or a timeout of the process itself.
- `icmp_mac_unverified` or `mdns_mac_unverified` indicates that the neighbor mapping could not confirm the expected MAC. Check the phone's private Wi-Fi address and DHCP reservation.
- `mdns_receive_failed` indicates a system error while receiving mDNS replies.
- `route_unavailable`, `interface_unavailable`, and `not_on_link` point to the interface or network path from the Home Assistant runtime to the phone.

Synthetic Linux peers exercise the real ICMP, ARP and mDNS paths. Lock-screen and deep-sleep behavior on physical phones remains unverified. The plain UDP payload follows the behavior of [iPhone Device Tracker 2.5.0](https://github.com/mudape/iphonedetect/tree/2.5.0). See [RFC 6762 section 5.5](https://www.rfc-editor.org/rfc/rfc6762#section-5.5) and [RFC 6763 section 9](https://www.rfc-editor.org/rfc/rfc6763#section-9) for the directed mDNS query.

[Development and verification](docs/validation.md) · [License](LICENSE)
