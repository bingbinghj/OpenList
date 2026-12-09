# OpenList Lite

用于小内存 VPS 的精简 OpenList 风格站点。登录页的布局、配色、输入框、按钮与图标对齐 OpenList-Frontend v4.2.10，保留主题切换和中英文界面。默认进入登录页，游客不能访问文件页、个人资料或目录接口；登录后可以查看空文件列表、修改用户名和密码、退出账号。

Go 后端独立实现，只使用标准库；页面资源内嵌在一个二进制中。没有注册、网盘驱动、文件上传下载、搜索索引、媒体处理、任务队列或 WebDAV。页面不显示不存在的文件操作。

## 伪装站与 HTTPS：运行部署管理脚本

`script/reality-site.sh` 是 Debian/Ubuntu 上的独立部署管理脚本，负责精简站点、acme.sh 证书、Nginx SNI 入口、已安装 S-UI 的独立管理，以及附加 IPv6、主机名、上海时区和家里联通与 VPS 的网络测绘调优。交互操作完成、取消或一般失败后返回菜单，主菜单输入 `0` 才退出；主菜单只显示简短选项，选中功能后再提示相关端口，菜单 `22` 保留完整端口快照。

首次下载或更新到仓库最新版，使用 root 执行：

```sh
curl -fL --retry 3 https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/reality-site.sh -o /root/reality-site.sh
sh /root/reality-site.sh
```

再次运行下载的脚本、检查版本，或打开已安装的本地管理入口：

```sh
sh /root/reality-site.sh
sh /root/reality-site.sh --version
reality-site
```

首次部署依次选择 `1` 安装站点、`2` 申请并安装证书、`3` 配置 Nginx；每项结束后可直接选择下一项。主菜单按功能相邻排列，编号连续：

| 编号 | 功能 |
| --- | --- |
| 1–3 | 安装站点、申请证书、配置 Nginx |
| 4 / 5 | 屏蔽 / 取消屏蔽代理回国流量 |
| 6 / 7 | 配置 / 取消 YouTube 路由 |
| 8 / 9 | 关闭 / 恢复 S-UI 面板公网监听 |
| 10 | 自然月流量重置、到期延期与状态 |
| 11 / 12 | 开启 DNS 解锁 / 使用普通 DNS |
| 13 / 14 | 解决 / 取消解决 GitHub IPv6 访问 |
| 15 | 配合 Win11 客户端测绘与调优 |
| 16–18 | 检查内核、升级内核、清理旧内核 |
| 19 / 20 | 修改主机名 / 设置上海时区 |
| 21 | 分配附加 IPv6 地址 |
| 22 / 23 | 查看端口 / 查看状态 |
| 24 | 恢复备份 |
| 0 | 退出 |

主菜单 `6` 内的 `1` 配置 YouTube，`2` 配置 YouTube Music，`0` 返回。两项分别选择出站，已有另一项配置保留。使用 `senshinya/singbox_ruleset` 的两份规则集，Music 始终排在 YouTube 前面。主菜单 `7` 取消本脚本创建的整组配置。

每次进入功能重读该功能相关、可核验的 OpenList、托管 Nginx 或 S-UI 配置，实际端口、域名及完整 SNI 映射作为本次默认值；显式参数和本轮输入随后应用。旧状态里已删除的映射不会被补回，未知配置结构、归属不明确或运行进程不符时停止该动作并保留原文件，独立 S-UI 动作不因无关站点的问题失败。

所有操作确认只接受 `y/n`，回车按 `n` 取消；旧的 `APPLY/INSTALL/REPLACE/UPGRADE/PURGE` 等确认词不再接受。多选列表回车全选本次实时列出的可选项；菜单 `4/6` 不选停用或其他类型的入站，月度用户列表可手工输入 ID 子集。确认、域名、密码和单选出站不适用“回车全选”。路由与面板操作不显示账单补查提示，账单菜单保留提示；共享锁释放后的补查仍按原计划、timer 和账本规则继续。

菜单 `4/5`、`6/7`、`8/9`、`10 → 1/2` 统一发现当前 S-UI 运行实例的原生面板地址；当前数据库优先，同实例私有记录补缺项，只有缺少的域名、端口、路径、协议或本机连接 IP 才单独询问。显式 `--sui-url`、`--sui-connect` 可覆盖发现结果，仍核对原生面板和实际监听进程。

API 令牌依次使用 `--sui-token-file`、`SUI_API_TOKEN`、经配置与安装回执共同核验的同实例月度令牌文件，最后才隐藏输入。`--sui-new-token` 跳过环境变量和旧令牌重新隐藏输入，与 `--sui-token-file` 互斥。新输入仅在确认并成功安装/更新月度计划后保存；路由和面板操作不另存令牌。更换月度令牌并核对当前用户和账期、保留完整账本，可运行：

```sh
sh /root/reality-site.sh sui-monthly-setup --sui-new-token
```

菜单 `10 → 1` 每次列出实时用户，回车全选本轮存在的用户，包括新增用户；输入 ID 可明确保留子集，已删除的旧 ID 不会被补回。用户和日期仍符合原计划时保留原始账单日号及历史首次边界；发生变化时按当前共同到期审核候选，最终输入 `y` 才保存，回车取消。已完成、归档记录及每位用户已处理的自然月记录保留，旧日期不能覆盖回面板；未决请求仅允许同实例连接和凭据更新。取消或 API 失败不安排未核验旧计划的补查，原已停用的 timer 保持停用。

`10 → 2` 或 `reality-site sui-monthly-status` 先显示已保存计划、账本和 timer，再通过当前原生 API 只读核对实时用户、当前到期及入口差异；不改用户、计划、Token 或账本，也不安排补查。API 不可读会明确报错，保存摘要不会冒充实时状态。

`19` 交互修改静态和瞬态主机名：回车保留全部原状态并返回菜单、`0` 取消，保留所有原 hosts 条目，缺少新名称映射时追加回环记录；新名称已有非回环或无法识别的 hosts 映射时停止修改。`20` 一键设置上海时区 `Asia/Shanghai`（UTC+8），缺少时区数据库时安装 `tzdata`。两项均保存受影响文件的备份并核验结果。上海时区只作为主机的系统时区，月度账单计划独立保存的 IANA 时区保持原值。

名称先验证为 ASCII，再统一为小写；交互输入会整理首尾空白，显式 `--hostname` 参数严格拒绝首尾空白和非 ASCII 字符。

```sh
# 省略 --hostname 时交互输入新主机名，也可以明确指定目标名称。
sh /root/reality-site.sh hostname
sh /root/reality-site.sh hostname --hostname vps-example
# 上海时区是固定动作，无需再输入时区名称。
sh /root/reality-site.sh timezone-shanghai
```

菜单 `4` 要求 S-UI 实际内置核心为 sing-box `1.14.0` 或更新的稳定版本；脚本使用同版本检查器校验新增规则片段与规则集，不自动升级 S-UI。

菜单 `6 → 1/2` 显示出站序号和 tag。Music 选择无 `detour` 的 Direct，YouTube 可选本台 VPS 的 Direct 或现有代理；走澳门时选实际澳门出站。新版使用 `YouTubeMusic.srs` 和 `YouTube.srs`，不单独添加媒体规则；保存时可迁移有回执的旧版规则。`googlevideo.com` 等按上游 YouTube 规则匹配，两个 App 若访问相同目标则使用相同出站。已有中国屏蔽、前置拒绝和 DNS 规则继续优先。

菜单 `5/7` 从当前 API 配置仅剥离有私有回执证明归属的规则块，保留手工配置及其相对顺序；仍被其他配置引用的规则集或 DNS、物理规则种子和审计备份保留。配置响应未知时只读检查原未决请求，不自动重发，也不会把历史完整配置覆盖回去。

```sh
# 每项仍展示具体计划，最终 y/n 确认；令牌复用与其他 S-UI 菜单相同。
sh /root/reality-site.sh sui-route-remove
sh /root/reality-site.sh sui-youtube --sui-music-outbound direct --sui-youtube-outbound macau-node
sh /root/reality-site.sh sui-youtube-remove
```

HTTP-01 申请及自动续期都需要持续放行公网 **TCP 80**，申请成功后也不能关闭；启用 AAAA 记录时，IPv6 的 TCP 80 同样必须可达。Nginx 保留 `/.well-known/acme-challenge/` 验证路径，普通请求按站点配置跳转或拒绝。脚本不执行防火墙关端口操作。

菜单 `2` 每次确认申请域名，实际托管入口的域名优先作为默认值，没有该入口时才使用可信保存值；显式传入 `--domain` 时不重复询问，已有站点的域名迁移保护仍然保留。仅 IPv6 的服务器可用 AAAA 完成域名验证，不要求 A 记录。

证书算法和密钥长度由官方 acme.sh 的默认值自动选择，证书与私钥仍安装到原来的固定路径。

系统解析可能包含 `/etc/hosts` 和本机 DNS 的结果，同一域名作为 VPS 主机名时，回环 hosts 映射可以合法保留。系统解析失败或返回非公网地址时，脚本自动通过 HTTPS 查询公网 A/AAAA（Google，Cloudflare 备用），直连并校验 HTTPS 证书；确认仅有公网地址后继续 HTTP-01，公网查询失败或含非公网地址才停止。原 hosts、localhost 及系统 DNS 保持原样。

DNS 配置中的 `nameserver 127.0.0.53` 或 `nameserver 127.0.0.1` 是本地解析器地址，不等于目标域名的 A 记录。主动连接 `127.0.0.1` 的本机 HTTP 自检用于检查 Nginx 验证路径，与域名解析不同；公网 DNS 查询或本机自检成功，都不能代替 CA 的实际公网 HTTP-01 验证。

Nginx 部署支持普通 HTTPS 443 迁移复用、空／未知 SNI 拒绝和新站 HTTP Host 校验。REALITY 入站仍需在 S-UI 中设置本机监听与握手目标；端口识别保留现有 SSH、FRP、EasyTier 等服务，不自动关闭未知监听。完整操作、端口复用和各项验证范围见 [部署教程](script/reality-site-src/README.zh-CN.md)。

创建 VLESS 遇到 `0.0.0.0:443: bind: address already in use`，按 [第 4 节：监听与订阅端口设置](script/reality-site-src/README.zh-CN.md#4-默认端口与面板衔接) 核对占用；Nginx 使用公网 TCP 443，VLESS 使用本机 1443，订阅通过“客户端 → 多域名”公布公网 443。

## DNS、GitHub IPv6 与备份恢复

`11/12` 默认只修改系统 DNS，不读取 S-UI 令牌。先确定当前实际来源，再按系统管理方式修改 Netplan、networkd、resolved 或普通 resolv.conf。需要联动 S-UI 核心 DNS 时才显式添加 `--dns-sui`。恢复旧的复合 DNS 备份同样需要先确认两个组件。

仅 IPv6 的 VPS 在 GitHub API 获取版本失败时，可选择 `13`。它先使用保留原域名和 TLS 校验的 IPv6 入口验证 API、Release 校验文件和原生安装脚本，再确认有限修改。只映射 `api.github.com`、`github.com`、`release-assets.githubusercontent.com`；Cloud-init 管理 hosts 时同步实际模板。`14` 取消本功能，恢复开启前这三个域名的映射。它不更改 WARP 或普通 DNS，也不增加通用 IPv4 出网。无需 S-UI 令牌。

`1.9.1` 将 API 的 HTTP 状态、curl 状态和公开限额信息分开诊断。Danwin 共享入口已出现 `HTTP 403`、剩余额度 `0`、TLS 校验结果 `0` 的响应，应据此核对 API 配额。只有主 API 入口返回 `HTTP 403/429` 且 TLS 校验通过，或确属未收到 HTTP 回执的连接故障时，才仅为 `api.github.com` 获取动态 DNS64/NAT64 候选，最多验证六个不同地址。证书错误、主入口的无效发布 JSON、校验和下载或 raw 验证失败均不触发备用查询；其他映射和普通 DNS 保持不变。

`1.9.2` 保存 nat64.net 官方五个 DNS64 解析器、四个静态 NAT64 前缀及 Danwin 入口的有限候选目录。成功确认后的开启操作将目录与解析缓存写入 `/var/lib/reality-site/github-ipv6-candidates.json`（`0600`），地址遵循 DNS TTL 且最多缓存五分钟；当前入口失败时先尝试有效缓存，成功即停止，无可用缓存才查询下一解析器。已知相同网关的多个地址去重并记录额度/连接冷却状态；不会把多条地址堆进 hosts，也不承诺不同前缀一定有独立配额。最终选中的入口仍须通过原域名 TLS、API、校验和下载与 raw 验证。没有后台切换任务，入口失效时重新运行菜单 `13`。

`1.9.3` 对已有可用映射也补齐缺失或较旧的候选目录：单独输入 `y` 确认后，只备份并写入固定候选文件，不重写 hosts、Cloud-init 模板和取消回执，不遍历全部候选。旧缓存保留原到期时间，完整目录的重复开启不写文件或新增备份。GitHub IPv6 历史按映射或候选目录类型显示恢复范围；目录恢复只处理本机固定文件及原有 TTL，不发 DNS/HTTPS 请求，原先不存在时恢复为不存在。两类备份合计正常保留最近五份。

候选文件保存两个来源公布的完整目录（含 13 个 DNS64 IPv6 地址、6 家服务商信息、Danwin 的 8 个入口和别名）。Google/Cloudflare 等 DNS64-only 服务需要自有 NAT64；目录只是保存其资料。实际 hosts 只写验证通过的入口。遇到 API 额度错误时重跑菜单 `13`，由脚本按需尝试候选，普通 GitHub 请求不会因收到 HTTP 403 而自行切换。

候选通过原域名 TLS 和完整发布链路验证后才采用；确认后的应用、验证和恢复固定使用已确认地址，失败时停止。缺少 `dig` 时另行确认是否安装 Debian 的 `dnsutils`，安装后重新读取实际来源再确认映射修改。所有候选失败时保留原配置。

```sh
reality-site github-ipv6-enable
reality-site github-ipv6-disable
```

成功后可重新运行 S-UI 官方安装命令。每次开启都会重测 HTTPS；地址表不能代替可达性验证，访问失败不会直接写入配置。详细来源、取消边界及测试范围见 [GitHub IPv6 说明](script/reality-site-src/GITHUB-IPV6-DESIGN.zh-CN.md)。

只有确认实际修改时创建该功能的备份；正常终态各功能保留最近五份。`24` 先列出功能，选择功能后列出该功能的备份，再输入单个备份序号查看候选并用 `y` 确认恢复。恢复重新读取实际来源，保留无关设置与后续管理员改动；不回放旧 S-UI 整库、用户流量、到期时间或未决账本。清理旧内核等无法完整回放的记录仅作审计，界面会明确其恢复范围。备份序号单选不支持回车全选。

## 分配附加 IPv6：菜单 21

脚本自动读取实际网卡、Preferred 公网 IPv6 和 `/64`：只有一个候选时显示并采用，多个候选时选择，无法检测时才要求手工输入。再填写起始地址和数量，回车分别选择当前前缀内的空闲地址和 `1` 个；单次最多 `32` 个，累计最多管理 `256` 个。最终输入 `y` 才执行，回车取消且不创建本次备份。

`/64` 有 `2^64` 个数学地址，但网卡显示 `/64` 不能证明服务商允许使用整段。必须先核对服务商的分配范围和登记要求；最终确认同时要求已确认该权限。脚本排除保留地址和本机全部网卡上的冲突，对新增 `/128` 等待 DAD、核对源地址路由，并用指定源地址验证 HTTPS。它不会提高套餐带宽，也不会自动修改 S-UI 入站、出站或订阅。

当前持久化支持经过实际服务、启动命令和配置图验证的传统 Debian ifupdown；Netplan、networkd、NetworkManager、ifupdown2 及来源不明确的配置会停止操作。原 `/etc/network/interfaces` 和包括 `50-cloud-init` 在内的所有来源保持只读；地址写入原生 `/etc/network/if-up.d/reality-ipv6`（`0700`），回执写入 `/var/lib/reality-site/ipv6-addresses.json`（`0600`）。保留主地址、RA、网关、MTU 和 cloud-init，启动钩子只添加地址，不配置自动删除。

```sh
# 不带参数时自动检测，再交互填写所需信息。
sh /root/reality-site.sh ipv6-allocate

# 必须替换为服务商明确允许使用的真实前缀；2001:db8 是文档地址，正式操作会拒绝。
sh /root/reality-site.sh ipv6-allocate --ipv6-interface eth0 \
  --ipv6-prefix 2001:db8:1234:5678::/64 \
  --ipv6-address 2001:db8:1234:5678::100 --ipv6-count 2
```

撤销使用 `24 → 分配 IPv6 → 选择分配前的备份`；恢复只处理该网卡、该前缀内本脚本管理的地址，保留其他前缀和手工地址。运行时验收不代表已完成外部入站或重启验收，需结合实际监听服务另行验证。完整边界和隔离测试见 [IPv6 分配设计说明](script/reality-site-src/IPV6-ADDRESS-DESIGN.zh-CN.md)。

## 家里联通与 VPS：菜单 15 测绘调优

先在 Win11 保留 `D:\iperf3` 中已有的 iperf3 和 DLL，再下载配套原生 EXE。运行客户端不需要 Go 或 Python：

```powershell
Invoke-WebRequest -Uri 'https://github.com/bingbinghj/OpenList/releases/download/reality-site-v1.7.0/network-tune-client-win-amd64.exe' -OutFile 'D:\iperf3\network-tune-client-win-amd64.exe'
$tuneClientSha256 = (Get-FileHash -LiteralPath 'D:\iperf3\network-tune-client-win-amd64.exe' -Algorithm SHA256).Hash
if ($tuneClientSha256 -ne '0072B3F80A9106EF2848689D576A3647AFCEBF07746D2170E58F8425DEFCCE16') { throw '客户端 SHA-256 不一致，请停止运行并核对发行文件。' }
& 'D:\iperf3\network-tune-client-win-amd64.exe' --version
```

该资产 SHA-256 为 `0072B3F80A9106EF2848689D576A3647AFCEBF07746D2170E58F8425DEFCCE16`，先核对再运行。当前管理脚本版本为 `1.9.5`，客户端发行资产沿用 `reality-site-v1.7.0`，客户端自身版本为 `1.0.0`，测试协议为 `1`；独立发行标签 `reality-site-v1.7.0` 不替换 OpenList Lite 的 `latest`。

然后在 VPS 用 root 运行脚本、选择 **`15. 一键测试与调优`**，或直接执行：

```sh
sh /root/reality-site.sh network-tune \
  --tune-vps-mbps 1000 --tune-down-mbps 1000 --tune-up-mbps 200 --tune-devices 10
```

这里按联通下行 1000 Mbps、上行 200 Mbps、最多 10 个设备填写；VPS 为 2000 Mbps 时把 `--tune-vps-mbps` 改为 `2000`。脚本显示本轮一次性连接码后，在 Win11 启动：

```powershell
& 'D:\iperf3\network-tune-client-win-amd64.exe' --iperf 'D:\iperf3\iperf3.exe'
```

隐藏粘贴完整连接码，按回车，两端保持运行。先核对爱快直连联通及 TUN/透明代理绕过；客户端只读检查 Windows 路由，不自动改变路由。连接码使用临时 HMAC 认证，有效期最多 45 分钟，报告不包含密钥。

程序分家族测 IPv4/IPv6、TCP 单流/四流双向、分级 UDP 和 RTT，再按 BDP、物理 RAM 与实测内存压力分别预算窗口和 Swap。网络候选通过同条件复测后才提交；提交前明显退化、缺测或取消时处理回滚。Swap 随后独立分配，失败时报告部分完成状态，已经验收并提交的网络配置保留。参考脚本只提供受 RAM 限制的备用候选，Linux BBR 不替代 Hysteria2/TUIC 的 QUIC 算法。

只要基线、算法对比与报告时，添加 `--tune-dry-run`，它不临时写全机 sysctl、不持久化网络参数、不新增 Swap；`--tune-no-swap` 单独禁止新增 Swap。准备阶段可能安装缺少的 Debian 原生依赖、加载当前内核自带的 BBR 模块，软件包和原生日志保留。完整步骤、依赖、直连判断、复测条件、报告位置和回滚边界见 [第 16 节：网络测绘调优](script/reality-site-src/README.zh-CN.md#16-家里联通与-vps-的一键测绘调优)。

## 单独安装 OpenList Lite

支持使用 systemd 的 Debian/Ubuntu，预编译包支持 Linux amd64 和 arm64。使用 root 执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/v4.sh) install
```

`script/v4.sh` 根据用户指定的官方 OpenList-Resource `v4.sh` 改造，下载本仓库的 Lite 发行包，并验证 SHA-256。也可以使用仓库根目录的 `install.sh` 入口。安装过程需要 Python 3；安装结束后只有 Go 站点进程常驻。

默认位置：

| 项目 | 默认值 |
| --- | --- |
| 程序 | `/opt/openlist-lite/openlist-lite` |
| 账号与配置 | `/var/lib/openlist-lite` |
| 服务 | `openlist-lite.service` |
| 管理命令 | `ol-lite` |
| 监听地址 | `127.0.0.1:5244` |

首次安装会在当前终端打印 `admin` 的随机初始密码。密码不以明文保存在账号数据文件中。站点只接受回环监听地址；安装后可通过 SSH 隧道查看：

```bash
ssh -L 5244:127.0.0.1:5244 root@服务器地址
```

然后在本机打开 `http://127.0.0.1:5244`。本次安装器只部署精简站点，HTTPS 和对外接入可后续另行配置。

## 登录与账号资料

1. 访问站点根路径 `/`，未登录时会由服务器跳转到 `/@login`；使用安装时生成的账号和密码登录。
2. 登录后打开右上角“个人资料”，路径为 `/@manage/profile`。
3. 修改用户名时填写新用户名和当前密码；修改密码时填写当前密码、新密码和确认密码，然后在对应表单点击“保存”。保存成功后原有会话全部失效，需要重新登录。

用户名支持字母、数字、点、下划线和连字符，最多 64 字节；不能为空、包含空白或与其他账号重名。新密码至少 12 个字符且不超过 128 字节。“记住账号”只在浏览器保存用户名，不保存密码或会话令牌。

精简版统一要求真实账号登录。旧配置中的 `guest_enabled` 字段保留以兼容升级，但只能为 `false`；1.0.1 启动或使用安装器升级时会把旧的 `true` 原子改为 `false`，保留原有账号、端口和站点设置。未认证的 `/api/me` 和 `/api/fs/list` 返回 HTTP 401。登录页只公开表单和必要静态资源，不包含文件页或资料页的 HTML。

## 管理

```bash
ol-lite                 # 打开菜单
ol-lite status          # 查看状态
ol-lite start           # 启动
ol-lite stop            # 停止
ol-lite restart         # 重启
ol-lite logs            # 最近 40 条日志
ol-lite update          # 更新到最新 lite-v* 正式发行版，保留账号
ol-lite passwd          # 修改密码，输入留空则随机生成
ol-lite uninstall       # 卸载程序，默认保留账号数据
```

清除程序及账号数据使用 `ol-lite uninstall --purge`，脚本仍会要求确认；自动执行时可添加 `--yes`。

安装到其他目录或端口：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/v4.sh) install \
  --prefix /opt/openlist-lite --data /var/lib/openlist-lite --port 5244
```

可用 `--version lite-v1.0.1` 指定版本。已有安装的 `ol-lite` 会记住程序与数据目录，更新时复用保存的端口。新包校验失败时不会停止原服务；替换后的启动检查失败时会恢复原程序和配置。

离线安装需同时提供发行包及校验文件：

```bash
bash script/v4.sh install \
  --artifact /root/openlist-lite-linux-amd64.tar.gz \
  --sha256-file /root/sha256sums.txt
```

## 内存与验证

1.0.0 在 1 核、512 MiB 内存的 Debian 测试机上，站点进程空闲 RSS 约 5.8 MiB；16 并发、300 次页面请求后 RSS 约 9.4 MiB。实际占用随请求和登录次数变化；1.0.1 的本地功能与浏览器验收没有重新测量 Debian 内存。详见 [测试记录](lite/TESTING.md)。

服务以专用非 root 用户运行，设置 `GOMAXPROCS=1`、`GOGC=50` 和 `GOMEMLIMIT=32MiB`。`GOMEMLIMIT` 是 Go 运行时的软内存目标，并非进程 RSS 的硬上限。登录计算、会话和请求并发设有容量限制。

## 源码与发行

```bash
cd lite
go test ./...
go vet ./...
python3 -m unittest discover -s install -p 'test_*.py' -v
cd ..
bash -n install.sh script/v4.sh
python3 lite/tools/package.py --output lite/dist
```

构建需要 Go 1.24 或更新版本，安装器测试需要 Linux。CI 检查独立 Lite 模块，并在 `lite-v*` 标签推送时发布 amd64/arm64 发行包和校验文件。

## 来源与许可

本项目经过精简和修改，并非官方 OpenList 发行版。Go 后端不包含完整 OpenList 后端及其依赖。仓库保留上游 AGPL-3.0 许可证，独立 Lite 模块采用 MIT 许可证。前端资源及安装脚本来源、原始许可和改动说明见 [第三方声明](lite/THIRD_PARTY_NOTICES.md)。
