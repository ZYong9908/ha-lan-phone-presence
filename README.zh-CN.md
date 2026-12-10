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
| ICMP | 启用，每轮 Ping 一次，等待应答最多 1 秒 |
| UDP | 启用，目标端口 5353 |
| 直接 ARP 复核 | 启用，仅待确认时触发，每台手机至少间隔 30 秒 |
| 轮询 | 每轮结束后等待 5 秒 |
| 到家确认 | 30 秒内有两轮新鲜证据，两轮至少间隔 5 秒 |
| 离家确认 | 90 秒没有新鲜证据，到期后经一次有效无应答确认 |
| UDP 最短发送间隔 | 每台手机 15 秒，处于 `home` 时加倍 |
| ARP 接收窗口 | 每次最多 1 秒，可设为 0.1 至 1 秒 |

## 判定方式

1. 收到本轮 ICMP Echo 应答时，可作为新鲜证据。设置了期望 MAC 时，还会核对当前内核邻居映射。
2. ICMP 未提供有效应答时，集成可以向配置的 UDP 端口发送四字节 `ping`。这个探测使用普通的 UDP 数据报。随后集成在短时接收窗里查看以太网 ARP 应答，核对发送端 IPv4、配置的期望 MAC 和接收方网卡。UDP 套接字只负责发送。
3. 处于待确认状态时，如果 ICMP 和 UDP 窗口没有提供足够证据，集成可以发送直接 ARP 请求。已有的内核邻居缓存进入诊断。只有新鲜应答可计入到家轮数或重置离家计时。
4. 正常完成的探测无应答时，可以推进离家确认。探测故障会中断连续无应答计时。无法捕获 ARP 时，诊断仍可显示缓存，但无法确认 ARP 回复的新鲜度。有效 ICMP 仍可确认在家。若只需 ICMP，可在选项中关闭 UDP 和直接 ARP。

| 状态 | 含义 |
| --- | --- |
| `unknown` | 尚无已确认观察。 |
| `pending_home` | 正在窗口内等待其余新鲜证据。 |
| `home` | 已观察到手机在局域网上。 |
| `pending_away` | 无有效回复或重启后等待复核。恢复任一新鲜应答时回到 `home`。 |
| `away` | 已经在设定的时间窗内完成有效的无应答探测。 |

传感器公开上次确认的状态、时间、证据及待确认原因，这些属性随状态决策更新。HA 重启时恢复该传感器自身的上次确认值。上次为 `home` 时，进入 `pending_away` 并从启动时重新计时。上次为 `away` 时，保持到新证据启动到家确认。

## 诊断和设备覆盖

在集成条目中选择**下载诊断**，可以查看实际网卡、最近证据、内核邻居状态和探测错误。诊断输出省略手机 IP 与 MAC。状态和诊断由本地 Home Assistant 保存和提供。

- `arp_capture_denied` 表示抓包权限不足。检查 `CAP_NET_RAW`。`arp_capture_failed` 表示抓包或内核接收时间戳不可用。
- `ping_missing`、`ping_failed` 和 `ping_timeout` 分别表示命令缺失、进程异常和进程执行超时。
- `icmp_mac_unverified` 表示当前邻居映射无法确认期望 MAC。请检查手机针对本 Wi-Fi 的私有地址和 DHCP 保留设置。
- `route_unavailable`、`interface_unavailable` 和 `not_on_link` 指向 HA 运行环境到手机的路由或网卡问题。

ICMP、UDP 和 ARP 的实包验证使用隔离 Linux 模拟设备。真实手机在锁屏和深度睡眠时的响应表现仍待验证。UDP 载荷参考了 iPhone Device Tracker 2.5.0 的公开实现行为。[上游项目](https://github.com/mudape/iphonedetect/tree/2.5.0)

[开发与验证](docs/validation.md) · [许可证](LICENSE)
