# LAN Phone Presence

[English](README.md)

从 Home Assistant 观察手机在局域网上是否可达。每台手机有一个独立的**在离家观察**传感器。手机休眠、断开 Wi-Fi 或更换地址时，即使还在家也可能失去网络证据。传感器反映的是这台手机在局域网上的可达情况。

## 运行条件

- 使用在 Linux 上运行的 Home Assistant 2026.12.0 或更高版本。HA 与手机应通过支持 ARP 的网卡直接连接同一 IPv4 二层网段。经路由器转发的 VLAN、隔离的容器网桥和 Wi-Fi 客户端隔离都可能阻断探测。
- HA 的运行环境需要 `ip` 命令。启用 ICMP 时还需要 `ping`。集成支持 iproute2 和 iputils，也支持 Home Assistant Container 自带的 BusyBox 命令。集成额外安装的 Python 依赖为零。
- UDP 和直接 ARP 确认使用 Linux packet socket 及内核接收时间戳。HA 进程需要 `CAP_NET_RAW`。HA Container 可通过 host 网络访问手机所在的本地网段。使用 HA Container 或 HA OS 时，请以 Core 容器的实际命令和权限为准。首版已在独立的 Linux Core 环境验证。
- 建议在路由器中保留手机的 DHCP 地址。填写可选 MAC 时，请用手机为家中 Wi-Fi 显示的实际地址。手机轮换私有地址后，更新 DHCP 保留、IP 和期望 MAC。一台手机在多个网络使用不同地址时，每个条目独立观察一个地址。

## 安装和配置

**Marketplace** · 在 HA 的**设置 → Marketplace**搜索 **LAN Phone Presence**。目录收录前，可通过页面菜单添加本项目的 GitHub 地址，再打开仓库页面安装。

**HACS** · 在 HACS 中打开**自定义存储库**，填写本项目的 GitHub 仓库地址，类别选**集成**。下载 **LAN Phone Presence** 后重启 Home Assistant。

**手动安装** · 将 `custom_components/lan_phone_presence` 复制到 Home Assistant 配置目录的 `custom_components` 下，然后重启 Home Assistant。

打开**设置 → 设备与服务 → 添加集成 → LAN Phone Presence**，填写手机名称、保留 IPv4 地址和可选的 Wi-Fi MAC。`192.0.2.10` 和 `02:00:00:00:00:10` 是文档示例。每台手机分别添加一次。通过**配置**调整探测参数，通过**重新配置**修改名称、IP 或 MAC。修改后沿用原实体。

手机离线时也可以添加或重新配置。保存后，后台探测会检查到手机地址的路由。路由或网卡问题可在**下载诊断**中查看。

| 选项 | 默认值 |
| --- | --- |
| ICMP | 启用，主动探测时 Ping 一次，等待应答最多 1 秒 |
| UDP 探测 | 启用，默认通过 5353 端口向手机单播发送 mDNS 查询 |
| 直接 ARP 复核 | 启用，待确认期间至少间隔 30 秒，离家到期复核除外 |
| 在家轮询 | 每轮结束后等待 20 秒，符合条件时只读本机邻居表 |
| 离家、未知或待确认轮询 | 每轮结束后等待 5 秒 |
| 首次到家复查 | 获得首次新鲜到家证据后等待 3 秒 |
| 到家确认 | 30 秒内有两轮新鲜证据 |
| 离家确认 | 自最后一次有效回复或内核重新确认可达起算 90 秒，到期后主动复核 |
| UDP 最短发送间隔 | 每台手机 15 秒，稳定在家时加倍，离家到期复核可提前发送 |
| ARP 和 mDNS 接收窗口 | 每次探测最多 1 秒，可设为 0.1 至 1 秒 |

打开任意手机条目的**配置**，选择**全局轮询与确认**，即可统一设置所有手机的轮询间隔和确认阈值。保存后会重载已启用的手机条目，之后每台手机仍独立计时和探测。ICMP、UDP 和 ARP 探测方式可在**当前手机的探测方式**中单独设置。

每个到家确认窗只提前复查一次，后续按离家或待确认的间隔继续探测。把首次到家复查间隔设为 0，即可始终使用常规间隔。

从 0.1.4 升级到 0.1.5 后重启 HA 即可，原有手机、实体和轮询设置会保留。建议填写手机在家庭 Wi-Fi 下的 MAC。未填写时，集成只能根据当前在家期间的有效回复学习地址，重启后要重新获取。

## 判定方式

**到家仍需两轮回复。** 默认 30 秒内收到两轮有效的 Ping、ARP 或 mDNS 应答才确认到家。同一轮收到多种应答只计一次。邻居表本身不能把离家或未知改成在家。

**已在家时先读邻居表。** 离上一次有效确认不足离家窗口的一半（默认 45 秒），且对应 MAC 仍为 `REACHABLE` 时，本轮跳过 Ping、UDP 和直接 ARP。假设每 20 秒轮询，期间映射一直可达，也没有其他更新，则第 20、40 秒只读表，第 60 秒主动探测。映射丢失或状态异常时当轮就会主动探测。

内核可能在集成的接收窗口之外确认手机仍可达。集成读取 `ip neigh` 的确认年龄，按实际确认时间更新离家计时。若系统没有提供年龄，仅接受同一 MAC 从 `STALE`、`DELAY` 或 `PROBE` 恢复为 `REACHABLE`。反复读取旧映射、单独看到 `DELAY` 或发包成功都不能延长在家时间。家庭网络中的代理应答仍可能影响判断。

1. **主动探测先 Ping。** 如果启用了 UDP 或直接 ARP，且系统缺少目标 MAC 映射或正在重新探测邻居，集成会在 Ping 期间监听 ARP。这样即使手机不回 Ping，也能利用地址解析时的新应答。
2. **按需查询 mDNS。** 前一步没有有效回复且达到发送间隔时，集成向该手机的 IPv4 地址和 UDP 5353 端口单播查询 `_services._dns-sd._udp.local.`，同时监听 ARP。仅接受目标 IP 和 5353 端口发回、事务 ID 和问题匹配、含有效且 TTL 大于零的服务类型 PTR 记录的回复。其他 UDP 端口仅配合 ARP 观察。
3. **必要时直接请求 ARP。** 待确认期间仍无有效回复时，可按间隔主动请求 ARP。ARP 必须来自目标 IP、发给本机网卡，并匹配已配置的期望 MAC。若配置了期望 MAC，Ping 和 mDNS 回复还要通过当前邻居映射核对。
4. **离家前再复核。** 离家计时到期后依次使用已启用的探测方式，mDNS 和直接 ARP 可跳过最短间隔。只有复核正常完成、仍无有效回复且没有新的内核可达确认，才发布 `away`。若探测出错且无有效回复，从下一次有效无应答重新计时。

手机可能没有可公布的服务，也可能在锁屏时忽略单播查询。单次 mDNS 无回复不足以判断离家。若只需 ICMP，可在选项中关闭 UDP 和直接 ARP。

| 状态 | 含义 |
| --- | --- |
| `unknown` | 尚无已确认观察。 |
| `home` | 已观察到手机在局域网上。 |
| `away` | 离家确认窗已到期，并且主动复核正常完成且无应答。 |

传感器公开上次确认的状态、时间和证据。到家和离家的待确认过程可在诊断中查看。HA 重启时恢复传感器自身的上次确认值，并为上次在家的手机重新开始离家确认窗口。

## 诊断和设备覆盖

在手机条目中选择**下载诊断**。`latest_scan` 显示最近一轮，`last_departure_recheck` 显示最近一次离家复核。每次确认离家时，`last_departure_scans` 会保留截至该轮最近 180 秒的逐轮记录，最多 120 条。手机恢复在家后仍可查看，直到下次确认离家、重载条目或重启 HA。记录仅保存在内存中，诊断省略手机 IP、MAC 和服务名称。

查看 `mdns_sent` 和 `mdns_reply` 可区分是否发出了查询、是否接受了回复。`arp_observed_in` 标明在哪个阶段收到了 ARP，应答可能出现在 `icmp`、`udp` 或 `direct_arp` 阶段。对比 `checked_at`、`neighbor_before`、`neighbor_after` 和 `valid_no_reply` 可复核离家前各轮是否真的没有有效回复。

`icmp_attempts` 和 `passive_checks` 分别统计条目本次加载后的 Ping 尝试次数和只读轮次。`passive_check` 标明本轮是否只读。`neighbor_confirmed_age_s` 是内核上次确认可达距今的秒数，`neighbor_matches_expected_mac` 表示是否匹配已配置的 MAC。无法判断时相应字段为 `null`。`last_neighbor_renewal_at` 记录集成何时采纳了内核的新确认，`last_fresh_reply_at` 仍只记录直接回复。这些信息仅在诊断中提供。

- `arp_capture_denied` 表示抓包权限不足。检查 `CAP_NET_RAW`。`arp_capture_failed` 表示抓包或内核接收时间戳不可用。
- `ping_missing`、`ping_failed` 和 `ping_timeout` 分别表示命令缺失、进程异常和进程执行超时。
- `icmp_mac_unverified` 或 `mdns_mac_unverified` 表示当前邻居映射无法确认期望 MAC。请检查手机针对本 Wi-Fi 的私有地址和 DHCP 保留设置。
- `mdns_receive_failed` 表示接收 mDNS 回复时发生系统错误。
- `route_unavailable`、`interface_unavailable` 和 `not_on_link` 指向 HA 运行环境到手机的路由或网卡问题。

ICMP、ARP 和 mDNS 的实包验证使用隔离的 Linux 模拟设备。真实手机在锁屏和深度睡眠时的响应表现仍待验证。普通 UDP 探测参考了 [iPhone Device Tracker 2.5.0](https://github.com/mudape/iphonedetect/tree/2.5.0) 的行为。定向 mDNS 查询参考 [RFC 6762 第 5.5 节](https://www.rfc-editor.org/rfc/rfc6762#section-5.5) 和 [RFC 6763 第 9 节](https://www.rfc-editor.org/rfc/rfc6763#section-9)。

[开发与验证](docs/validation.md) · [许可证](LICENSE)
