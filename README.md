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
| ICMP | Enabled, one ping with a 1 s reply deadline |
| UDP | Enabled, port 5353 |
| Direct ARP confirmation | Enabled in pending states, at least 30 s apart |
| Home polling | 20 s after each completed scan while home |
| Away, unknown, or pending polling | 5 s after each completed scan |
| First arrival recheck | 3 s after the first fresh result when confirming arrival |
| Arrival | Two fresh scans within 30 s |
| Departure | 90 s without fresh evidence, completed by a valid unanswered scan |
| Minimum UDP interval | 15 s per phone, doubled while the sensor is `home` |
| ARP receive window | 1 s per probe, configurable from 0.1 to 1 s |

Open **Configure** for any phone and choose **Shared polling and confirmation** to set the intervals and confirmation thresholds for all phones. Saving reloads the active phone entries so they use the new settings. Each phone schedules and completes its own scans. Choose **This phone's probes** to adjust ICMP, UDP or ARP for an individual phone.

The first arrival recheck runs once per confirmation window. Further scans use the away or pending interval until arrival is confirmed. Set the recheck delay to 0 to use the regular interval throughout.

On upgrade from 0.1.1, the shared defaults take effect for existing phones, including phones with customized timing. Enter any timing you want to use for all phones under **Shared polling and confirmation**.

## How the observation works

1. A successful ICMP echo reply is fresh evidence. When an expected MAC is set, the current neighbor mapping must also match it for the ICMP result to count.
2. When ICMP supplies no accepted reply, the scan can send four ASCII bytes, `ping`, to the configured UDP port. This is an arbitrary UDP datagram. The integration listens for Ethernet ARP replies during that window. It verifies the sender IPv4, the optional expected sender MAC, and that the reply is addressed to the local interface. The response it uses is ARP. The UDP socket only sends.
3. A pending observation can request direct ARP when ICMP and the UDP window provide insufficient evidence. A previously cached neighbor entry is diagnostic context. Only fresh replies update the arrival count or reset the departure timer.
4. If a working probe receives no valid reply, it can advance the departure timer. A system failure interrupts the unattended interval. While ARP capture is unavailable, neighbor snapshots remain visible in diagnostics, and working ICMP can still confirm presence. For ICMP-only observation, disable both UDP and direct ARP in the options.

| State | Meaning |
| --- | --- |
| `unknown` | No confirmed observation yet. |
| `pending_home` | Waiting for the remaining fresh scans within the arrival window. |
| `home` | Observed on the local network. |
| `pending_away` | Awaiting confirmation after a missed reply or a restart. A fresh reply returns it to `home`. |
| `away` | The configured window elapsed with valid unanswered probes. |

The sensor publishes the last confirmed state, confirmation time and evidence, and the reason for a pending state. Routine polls keep those attributes stable. On a restart the sensor restores its own last confirmed observation. A previous `home` starts at `pending_away` with a fresh departure window. A previous `away` waits for the normal arrival confirmation.

## Diagnostics and device coverage

From the integration entry, choose **Download diagnostics** to view the selected interface, latest evidence, kernel neighbor states and probe error codes. The diagnostics omit the phone IP and MAC. State and diagnostics live in Home Assistant.

- `arp_capture_denied` indicates socket access was denied. Check `CAP_NET_RAW`. `arp_capture_failed` indicates the capture or kernel timestamps are unavailable.
- `ping_missing`, `ping_failed`, and `ping_timeout` indicate a missing command, a process error, or a timeout of the process itself.
- `icmp_mac_unverified` indicates that the neighbor mapping could not confirm the expected MAC. Check the phone's private Wi-Fi address and DHCP reservation.
- `route_unavailable`, `interface_unavailable`, and `not_on_link` point to the interface or network path from the Home Assistant runtime to the phone.

Synthetic Linux peers exercise the real ICMP, UDP and ARP paths. Lock-screen and deep-sleep behavior on physical phones remains unverified. The UDP payload is based on the observable behavior of iPhone Device Tracker 2.5.0. [Upstream project](https://github.com/mudape/iphonedetect/tree/2.5.0)

[Development and verification](docs/validation.md) · [License](LICENSE)
