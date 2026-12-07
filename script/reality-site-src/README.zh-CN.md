# Debian：精简 OpenList、acme.sh 和 Nginx 一键部署

交付文件是单个 `reality-site.sh`，在 Debian 上用 `sh` 执行，入口自动切换到 Bash。脚本安装必要依赖，提供中文菜单，也支持参数运行。精简 OpenList 使用 `bingbinghj/OpenList` 的 Lite 发行包，仅保留页面和登录等功能。

脚本负责伪装站、证书和 Nginx，也可为已经安装的 S-UI 面板、订阅绑定现有证书，或收回面板的直接公网监听。它不安装 S-UI、不创建代理入站；这些独立管理动作不加入 OpenList 程序。

版本 `1.3.0` 保留 Debian 官方内核维护、S-UI 证书绑定和公网面板开关，新增菜单 `12` 管理所选 S-UI 用户的自然月流量重置与到期延期。网站的一键安装 `all` 只执行站点、证书和 Nginx；S-UI、月度计划及内核动作由操作者单独选择。

## 1. 准备域名和服务器

推荐 Debian 12 或 Debian 13，使用 systemd，以 root 运行。

1. 准备一个域名，例如 `files.example.com`。
2. 将 A 记录指向服务器公网 IPv4。如果设置 AAAA，也必须指向这台服务器可用的公网 IPv6。
3. 域名使用直接 DNS 解析，不开启 CDN 代理。
4. 确认公网 TCP 80 能到达服务器。HTTP-01 申请和后续续期都需要它；已有 Nginx 的 HTTP 网站可保留。
5. TCP 443 用于网站和 VLESS+REALITY。UDP 443 可给已有的 TUIC 使用，两者是不同的端口占用。

如果 TCP 80 或 TCP 443 已被 Nginx 以外的程序占用，先按第 5 节安排复用。脚本不会停止占用它们的其他服务，也不会清空防火墙。

## 2. 下载并运行 `.sh`

在服务器上执行：

```bash
curl -fL --retry 3 \
  https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/reality-site.sh \
  -o /root/reality-site.sh
sh /root/reality-site.sh
```

菜单如下：

```text
1. 一键安装伪装站
2. 安装 acme.sh、申请并安装证书
3. 一键配置 Nginx
4. 按顺序全部执行
5. 查看状态
6. 检查 Debian 官方内核候选
7. 升级 Debian 官方内核（预演后确认）
8. 清理旧内核（预演后确认）
9. 为已安装 S-UI 面板、订阅绑定证书和密钥
10. 关闭公网面板（仅监听本机）
11. 恢复公网面板（还原原监听）
12. S-UI 自然月账单、流量重置与到期延期
0. 退出
```

首次部署输入 `4`，然后输入域名、ACME 账户邮箱。如果没有额外的 TLS 服务需要复用，SNI 映射提示直接回车。

也可直接传入参数，替换下面的域名和邮箱：

```bash
sh /root/reality-site.sh all \
  --domain files.example.com \
  --email you@example.com
```

交付文件可使用 Debian 的 `sh reality-site.sh` 运行，入口自动切换到 Bash；也可直接使用 `bash reality-site.sh`。

部署期间可能需要下载软件包。Python 3 用于安全读取已有 Nginx 配置并保存备份，它由脚本安装；不需要另外下载或手动运行 `.py` 文件，也没有常驻 Python 进程。

## 3. 三个动作分别运行

### 安装精简 OpenList

```bash
sh /root/reality-site.sh site
```

使用已有精简版安装器进行下载、校验和 systemd 配置。站点使用独立用户运行，仅监听 `127.0.0.1:5244`。首次安装输出初始化账号和随机密码，请保存。

安装后可管理站点：

```bash
ol-lite status
ol-lite passwd
ol-lite restart
```

### 安装 acme.sh，申请并安装证书

```bash
sh /root/reality-site.sh acme \
  --domain files.example.com \
  --email you@example.com
```

脚本先配置 Nginx 的 HTTP-01 验证路径，然后安装官方 acme.sh，使用 Let's Encrypt 申请 ECC P-256 证书，并通过 `--install-cert` 安装到：

```text
证书：/etc/ssl/reality-site/fullchain.pem
私钥：/etc/ssl/reality-site/privkey.pem
```

私钥权限为 `0600`，证书目录仅 root 可访问。面板和 TUIC 可以直接使用这两个文件路径。

续期使用 acme.sh 自己安装的 cron 任务。脚本不创建另一套续期定时任务。证书安装时保存 Nginx 重载命令，续期后检查配置并重载正在运行的 Nginx。

如果证书申请失败，保留 HTTP 验证入口。修正 DNS、错误 AAAA 或公网 TCP 80 后，重新执行本动作即可。再次申请时不会强制重签尚未到续期时间的证书。

### 配置完整 Nginx 入口

安装站点和证书后执行：

```bash
sh /root/reality-site.sh nginx --domain files.example.com
```

完成后访问：

```text
https://files.example.com/
```

Nginx 按 TLS SNI 分流 TCP 443。自己的域名优先连接本机 REALITY；REALITY 未启动时自动提供 OpenList 网站。

## 4. 默认端口与面板衔接

| 入口或服务 | 默认监听 | 用途 |
| --- | --- | --- |
| Nginx HTTP | 公网 TCP 80，IPv4/IPv6 | HTTP-01 验证，其余请求跳转 HTTPS |
| Nginx stream | 公网 TCP 443，IPv4/IPv6 | 按 SNI 分流 TLS 连接 |
| 精简 OpenList | `127.0.0.1:5244` TCP | 网站后端 |
| VLESS+REALITY | `127.0.0.1:1443` TCP | 在 s-ui 中创建，脚本不创建代理入站 |
| Nginx 网站 TLS | `127.0.0.1:8443` TCP | REALITY 握手目标和网站 TLS 后端 |
| 迁移后的原 Nginx HTTPS | `127.0.0.1:9443` TCP | 仅存在需要迁移的原网站时使用 |
| TUIC | 公网 UDP 443 | 在 s-ui 中创建，Nginx 不接管此端口 |

在 s-ui 的 VLESS+REALITY 入站中填入：

```text
监听地址：127.0.0.1
监听端口：1443
TLS / REALITY 的服务器名称：files.example.com
REALITY 握手服务器：127.0.0.1
REALITY 握手服务器端口：8443
```

UUID、REALITY 私钥、公钥及 Short ID 继续由面板生成和管理。客户端仍连接服务器公网地址的 **TCP 443**，SNI 填 `files.example.com`。

脚本还保存供参考的入站字段片段：

```text
/var/lib/reality-site/sing-box-inbound.patch.json
```

这个片段不包含完整入站或用户信息，不应直接覆盖整个 sing-box 配置。

IPv4 和 IPv6 的 VLESS 客户端可使用不同服务器地址连接同一个 Nginx TCP 443 入口，不需要创建两个占用同一回环端口的 REALITY 服务。TUIC 需要由面板创建可用的 UDP 监听和订阅模板；本脚本不会修改面板订阅。

若内部端口已占用，首次部署时可指定：

```bash
sh /root/reality-site.sh all \
  --domain files.example.com --email you@example.com \
  --site-port 5245 --reality-port 1444 --tls-port 8444 --legacy-port 9444
```

端口不能彼此重复，也不能与 80、443 相同。已有 OpenList 的账号和端口不会被强制替换；后续应沿用已有参数。改变 REALITY 端口时，需要在面板中同步修改。

## 5. 已有业务占用 443：端口复用

### 原来就是 Nginx 的普通 HTTPS 网站

例如现有 `app.example.com` 在 Nginx 的 TCP 443 上提供网站，新增 `files.example.com` 提供 OpenList。

执行 `nginx` 或 `all` 时，脚本解析现有配置，将可安全迁移的 HTTPS 虚拟主机改为 `127.0.0.1:9443`，保留原证书、应用配置和 HTTP 80 入口。再由统一的 TCP 443 SNI 入口转发：

```text
files.example.com → 本机 REALITY 1443 → 本机网站 TLS 8443
app.example.com   → 原 Nginx HTTPS 网站 9443
未知或空 SNI       → 拒绝 TLS 握手
```

现有非 443 的 Nginx stream 服务继续保留。重复执行不会再创建第二个 `stream {}`。

新站点域名应与原业务域名不同。正则或动态 `server_name`、共享 include 中的 `listen 443`、非 TLS 的 TCP 443、PROXY protocol 等特殊监听，以及已经占用 TCP 443 的 stream 入口，需要先手工整理；脚本会说明原因并停止该次自动迁移。

### TCP 443 被另一个 TLS 程序使用

例如 Caddy 或其他标准 TLS 服务。先把它的 TLS 监听改到空闲的本机端口，例如 `127.0.0.1:9555`，保留它自己的证书和应用配置。

随后添加 SNI 映射：

```bash
sh /root/reality-site.sh all \
  --domain files.example.com --email you@example.com \
  --sni-backend app.example.com=127.0.0.1:9555
```

多个服务可重复指定：

```bash
reality-site nginx \
  --sni-backend app.example.com=127.0.0.1:9555 \
  --sni-backend other.example.com=127.0.0.1:9666
```

也支持 `[::1]:端口` 后端。只接受回环地址，避免意外转发到公网或形成回环。

需要移除映射时执行：

```bash
reality-site nginx --remove-sni-backend app.example.com
```

映射只处理客户端先发送标准 TLS ClientHello、且包含相应 SNI 的连接。无 TLS SNI 的 SSH、FRP 或 EasyTier 连接应保留原端口，或使用另一个 IP。它们不能同时满足“同一 IP 的 TCP 443 按 SNI 复用”与“拒绝空 SNI”。

### 已有 UDP 443 服务

脚本不会把 UDP 443 当作 TCP 443 冲突，也不会迁移或停止它。已有 TUIC、其他 UDP 或 QUIC 服务可继续使用 UDP 443；两个 UDP 服务之间仍须自己安排监听地址或端口。

## 6. 访问限制和业务兼容

- 新网站拒绝空 SNI 和未知 SNI。
- 新网站的 HTTPS 请求必须使用正确的 HTTP Host，错误或缺失 Host 返回 `421`。
- 新网站隐藏 Nginx 版本，内部站点及 TLS 端口仅绑定回环。
- 原业务的配置和证书保留；脚本不额外改变原业务的 Host 策略。
- 脚本不重置 iptables/nftables/UFW，不自动关闭 SSH、FRP、EasyTier 或其他已有监听。

自己的有效域名仍然可以被别人填作 REALITY 的握手目标。公开可访问的网站和合法 SNI 无法仅靠 Nginx 完全阻止这种用法；上述设置针对未知 SNI、错误 Host 和内部端口暴露。

## 7. 管理、备份和排查

安装后再次运行菜单：

```bash
reality-site
```

查看状态和日志：

```bash
reality-site status
nginx -t
journalctl -u nginx -u openlist-lite --no-pager -n 80
ss -lntup
```

主要文件：

```text
/etc/nginx/reality-site/http.conf
/etc/nginx/reality-site/stream.conf
/var/lib/reality-site/state.json
/var/lib/reality-site/backups/
/usr/local/lib/reality-site/reload-nginx.sh
```

`stream.conf` 是包含在 `stream {}` **内部**的配置，不要再套一个外层 `stream {}` 或把它放进 HTTP 的 `conf.d`。

Nginx 写入前保存受影响文件的备份。配置检查或启动失败时恢复本次修改；无关文件不会随之删除。保留历史备份，终端会输出备份位置。

申请成功后，Nginx 重载由 acme.sh 保存的 hook 处理。面板或其他服务直接引用证书时，是否需要重新加载证书取决于该服务本身；脚本只重载 Nginx。

## 8. 验证范围

16 项单元测试和 42 项 Debian 13 隔离检查通过。测试覆盖配置解析、输入校验、双栈监听迁移、已有 stream、SNI 映射、冲突保护和文件恢复。隔离检查使用独立网络命名空间，运行真实 Nginx 1.26.3、公开 OpenList Lite 二进制、官方 acme.sh 安装及证书安装流程，并验证原业务复用、REALITY 和 TUIC 的 IPv4/IPv6 连接。测试机原有 s-ui、SSH、监听和 nftables 规则保持不变。

测试中 systemd 由隔离的进程管理替代，公网 CA 的证书签发用短期自签证书替代。**没有使用用户的真实域名向公网 CA 申请证书**。实际签发仍取决于域名解析和公网 TCP 80 可达性。

## 9. Debian 官方内核升级与旧内核清理

以下动作只适用于 Debian，要求 root、systemd、原生 `python3`、`apt-get`、`apt-cache`、`dpkg`、`apt-mark`、有效 CA 证书及 `/usr/share/keyrings/debian-archive-keyring.gpg`。Ubuntu 的网站功能仍可使用，内核维护会明确停止。LXC、Docker 等共享宿主内核的容器不执行此功能。

这组动作不修改 BBR、队列规则、TCP/UDP 缓冲区、Swap 或防火墙，也不自动重启。内核维护不能替代网络测量，也不能视为已证明能修复线路问题；TCP 调优应另行依据有效的带宽、RTT 和资源测量。

### 9.1 查询当前 Debian 发行版的官方候选

运行：

```bash
sh /root/reality-site.sh kernel-check
```

脚本显示正在运行的内核、当前拥塞控制和默认 qdisc，然后独立查询当前 Debian `VERSION_CODENAME` 的官方内核元包。默认按运行内核后缀选择相应风格，例如 `linux-image-amd64` 或 `linux-image-cloud-amd64`。原来已经安装对应 headers 元包，或存在 DKMS 时，一并维护对应 headers 元包。

**即使内核已经支持 BBR，甚至当前已经启用 BBR，只要官方内核包有更高候选，仍会列出更新计划。** 同时检查元包及其直接指向的版本化 image/headers：元包版本未变但同 ABI 内核包有新补丁时，也能列出更新。检查依据是官方 apt 包版本，不使用“内核版本达到 4.9/5.4 就提前返回”的判断。没有更高候选时保持当前包版本，不降级。

查询使用专属临时 apt 索引和缓存，来源仅为：

```text
https://deb.debian.org/debian            当前发行版 main
https://deb.debian.org/debian            当前发行版-updates main
https://security.debian.org/debian-security 当前发行版-security main
```

显式使用 Debian 官方归档签名钥匙，要求有效签名及有效期，任一官方索引更新失败就停止。不改写 `/etc/apt/sources.list`、`sources.list.d` 或原有 pin，不读取其中的第三方候选，也不加入 backports、testing 或外部内核。临时索引和下载缓存在动作结束时清理；真实安装仍保留系统正常的 apt/dpkg 日志。

无法自动识别风格时，可明确指定官方元包：

```bash
sh /root/reality-site.sh kernel-check \
  --kernel-package linux-image-cloud-amd64
```

只有被当前发行版官方索引证明存在的候选才能进入计划。改变内核风格应先核查 VPS 的引导方式和驱动需求。

### 9.2 安装官方更新

先运行默认预演：

```bash
sh /root/reality-site.sh kernel-upgrade
```

核对元包、全部必要依赖的旧版本、新版本和架构。此命令只查询与模拟；不会因存在候选就自行安装。它不会执行全系统 `upgrade`、`dist-upgrade` 或第三方内核安装。

确认需要安装后运行：

```bash
sh /root/reality-site.sh kernel-upgrade --apply
```

脚本重新生成完整计划，显示具体包列表，并要求输入：

```text
UPGRADE
```

输入其他内容取消。菜单选项 `7` 等同于这一流程。被 `apt-mark hold` 锁定的内核元包保持锁定，不绕过锁定；升级模拟若要求删除软件包、混入其他发行版、降级或安装其他架构就停止。

安装会让 Debian 原生包脚本生成 initramfs、更新引导器。下载、解包和配置输出直接显示在终端；不会用短时超时强制杀死正在配置内核的 apt。`needrestart` 使用仅列出模式，不自动重启业务。

为锁定版本而明确传入 apt 的 image/headers 会恢复原有 auto/manual 标记；新增的版本化依赖保持 auto，新元包保持 manual。不会把本来手工安装的旧内核改成自动安装，也不顺带清理其他依赖。

安装后逐个核验计划包的版本，检查新 image 的镜像、非空 initramfs、modules 索引及可见 GRUB/BLS 启动条目。找不到启动材料或条目会报告“包已安装但启动核验未通过”，保留已有内核，不声称升级已可安全启动。VPS 使用提供商外部引导器时，需要按提供商实际方式检查。

本地材料检查不能替代真实启动验证。安排维护时间手动重启，重新连接后执行：

```bash
uname -r
uname -v
dpkg-query -W 'linux-image-*' 'linux-headers-*'
sysctl net.ipv4.tcp_congestion_control net.core.default_qdisc
systemctl --failed
```

同时检查 SSH、代理、FRP、EasyTier 等实际业务。新 ABI 内核安装完成但尚未重启时，`uname -r` 保持旧值属于正常情况；同 ABI 补丁重启后也可能保持相同 release 字符串，应结合 `uname -v` 的构建信息及 dpkg 包版本核验。只有真实启动和业务检查完成后，再考虑清理。

### 9.3 预演并精确清理旧内核

运行：

```bash
sh /root/reality-site.sh kernel-cleanup
```

脚本先读取完整 dpkg 状态和启动材料，输出保留原因，然后执行 `apt-get --simulate purge`。保护规则为：

1. 保留当前正在运行的内核；
2. 每个已安装、可识别的内核风格保留最新具备可验证启动材料的版本；
3. 每个风格至少保留一个较旧的回退版本；当前版本若更旧，额外保留；
4. 保留所有内核元包、共享 `*-common` headers、`linux-kbuild-*`、其他系统包；
5. 对缺少启动材料/引导条目、无法识别风格或被 hold 的 image/headers 保守保留。

“可验证启动材料”指本机 image、initramfs、modules 索引和 GRUB/BLS 条目，不能保证该版本已经实际重启测试通过。某个风格缺少可验证的旧回退版本时，该风格暂停自动清理。当前运行内核没有匹配的已安装 image 包、dpkg 状态不完整时，整次清理停止。

候选只包括符合上述条件的旧 `linux-image-具体版本` 及同一完整版本/风格的 `linux-headers-具体版本`。不会用名称模糊匹配来 purge，不手工删除 `/boot` 或 `/lib/modules`，不执行全局 `autoremove`。模拟如果多删除一个服务包、元包或依赖，或者要求安装/配置其他包，整次停止。

核对预演后运行：

```bash
sh /root/reality-site.sh kernel-cleanup --apply
```

重新查看本次具体删除包列表，然后输入：

```text
PURGE
```

菜单选项 `8` 同样先显示具体包列表，再要求此确认。没有跳过这一步的 `--yes` 参数；缺少可用终端时不会执行删除。

确认后重新核验包状态和启动保护集合，并添加本次专属 APT `Pre-Install-Pkgs` Version 3 守卫。守卫在 apt 最终事务中检查完整操作、名称、架构和版本：如果模拟与实际执行之间发生变化，或者实际事务出现计划外安装/删除，就在交给 dpkg 前拒绝执行。系统原有 APT 钩子和 Debian 引导器钩子继续保留。

### 9.4 维护源码与验证范围

维护源为 `manager.py`、`sui-monthly-reset.py` 和 `launcher.sh.in`。月度助手同样完整嵌入单文件，不在安装时从外部下载执行。同步发布脚本：

```bash
cd script/reality-site-src
python3 -B generate.py
python3 -B generate.py --check
python3 -B -m unittest -v test_manager test_kernel test_sui test_monthly test_monthly_setup
```

生成器只输出父目录的 `../reality-site.sh`（即仓库中的 `script/reality-site.sh`），采用 UTF-8/LF 并嵌入完整维护引擎和月度助手；部署时只需下载这个单文件，无需下载维护源码目录。

既有内核功能有 31 项本地 mock/解析测试，覆盖已启用 BBR 仍升级新候选、同 ABI 包补丁更新、官方源隔离、来源核验、auto/manual、hold、容器、回退保护、共享包保留及实际 APT 事务守卫；原配置功能有 16 项测试，均已通过。新增 31 项 S-UI 检查也已通过，合计 78 项。S-UI 检查覆盖四键部分更新、交互令牌不回显或额外保存、官方备份、响应丢失后恢复、真实 WAL 已提交变更的一致快照、实际 TLS 的 SNI/域名/叶证书验收、面板只改 Web 监听、重复关闭保留原值、通配监听显示、先关闭 HTTP 再绑定 HTTPS 后恢复，以及并发设置更新时的单键回滚。**新增功能没有在 VPS 上操作真实 S-UI 或内核；真实 TLS 检查仅运行本机临时服务。前述 42 项 Debian 13 隔离检查属于原网站部署验证，不包括新增 S-UI 或内核操作。**

单文件脚本另通过 Bash `-n` 语法检查和 `--version` 验证；`generate.py --check` 确认父目录发布脚本与维护源码一致。所有维护源和生成产物均经过 UTF-8 检查，没有替换字符。

1.3.0 另有 74 项月度助手和 22 项安装器/接线检查，完整套件共 174 项；本机 Windows 164 项通过、10 项按平台跳过。跳过项与 Linux CI 验证边界见第 11 节，不将 Windows 跳过记为已通过。

实现参考 Debian 官方文档：`apt-get(8)` 的模拟、`--no-remove`、认证和自动删除选项；`apt.conf(5)` 的 `Pre-Install-Pkgs` Version 3 协议；Debian kernel handbook 的原生 image/initramfs/引导器钩子。参考加速脚本只作只读对照，没有执行其代码或复制其固定 sysctl 参数。

## 10. 已安装 S-UI：绑定证书和公网面板开关

### 10.1 先确认面板与证书

1. S-UI 必须已经安装且由 systemd 运行。此功能按官方 `v1.6.10` 的原生 API 实现，也验收更新版本的实际接口；脚本不会安装或升级面板。
2. 先用菜单 `2` 或 `acme` 为站点域名申请并安装证书。绑定动作只使用本脚本保存的 `/etc/ssl/reality-site/fullchain.pem` 与 `privkey.pem`，不另行签发证书。
3. 保存当前面板完整地址，包括协议、端口和整个根路径。例如当前地址为 `http://你的地址:2095/8888/`，根路径就是 `/8888/`，不能替换成默认的 `/app/`。
4. 若原面板/订阅已经设置 `webDomain/subDomain`，它们也必须被现有证书覆盖。脚本不更改这些域名；证书不匹配时会在写入前停止。
5. 使用非 root 用户运行 S-UI 时，先使该服务用户可以读取证书及私钥。脚本不自动放宽私钥权限，也不改变服务的用户或隔离目录。

脚本从当前 systemd 主进程发现实际二进制和数据库目录，继承真实的 `SUI_DB_FOLDER`。安装位置可以不是 `/usr/local/s-ui`；存在多实例或服务被重命名时，用 `--sui-service` 明确选择实例。

### 10.2 在实际页面创建 API 令牌

1. 登录当前 S-UI 面板。
2. 点击左侧 **管理员**。
3. 点击页面上方 **令牌**。
4. 在令牌弹窗点击 **添加**，填写描述和到期天数，再点击 **添加**。
5. 立即复制新生成的完整令牌；以后列表仅显示遮罩。脚本需要完整令牌，不能填写 `****`。

如果面板根路径是 `/8888/`，管理员页面为 `/8888/admins`，没有 `#`。脚本运行时会要求输入令牌，输入不显示；无终端时可以使用 `SUI_API_TOKEN` 环境变量或 root 所有、权限 `0600` 的令牌文件。菜单 `9–11` 的证书和面板动作不额外保存输入令牌；菜单 `12` 经确认后将令牌保存为独立 root/`0600` 文件供无人值守月度任务使用，见第 11 节。令牌不写进日志、命令行参数、JSON 或 systemd 单元。

### 10.3 一键绑定面板与订阅 HTTPS

选择菜单 `9`，或运行：

```bash
sh /root/reality-site.sh sui-cert \
  --domain files.example.com \
  --sui-service s-ui.service \
  --sui-url http://127.0.0.1:2095/8888/
```

随后按隐藏输入提示粘贴令牌。上面的端口、根路径和服务名都要替换成已有面板的实际值。脚本实际连接本机，不使用 HTTP 代理环境变量，也不根据输入域名绕到公网。

若当前面板已限定 HTTP Host 或 HTTPS SNI，`--sui-url` 中使用该域名，例如 `https://panel.example.com:2095/8888/`；连接仍指向本机。若只监听 IPv6 本机地址，可追加 `--sui-connect ::1`；若只绑定本机某个公网 IP，指定该本机 IP。不能借此操作远程面板。

非交互运行可追加：

```bash
sh /root/reality-site.sh sui-cert \
  --sui-service s-ui.service \
  --sui-url http://127.0.0.1:2095/8888/ \
  --sui-token-file /root/s-ui-api.token
```

令牌文件需事先由 root 保存并设为 `0600`。当前 API 的旧 HTTPS 使用自签名 CA 时可指定 `--sui-ca-file /root/old-ca.pem`；若明确要替换本机旧自签名或过期证书，可使用 `--sui-api-insecure`。这个选项只用于访问旧 API；新 HTTPS 的验收始终校验系统 CA、域名和实际叶证书。

脚本执行步骤如下：

1. 用官方 Token API 读取已有设置，核对实际 Web/Sub 端口属于所选 S-UI 进程。
2. 校验证书有效期、证书与私钥匹配、系统 CA 信任及原面板/订阅域名。
3. 用实际 S-UI 二进制的官方 `backup -output` 命令制作完整一致备份，再以 SQLite 原生只读检查验收备份。
4. 通过原生 `apiv2/save` 在事务中只提交 `webCertFile/webKeyFile/subCertFile/subKeyFile` 四个路径；端口、路径、监听、域名、账号、订阅及核心配置保留。
5. 第一次改变证书路径后调用一次 `apiv2/restartApp`。官方操作会重建 Web、订阅和核心，已有代理连接可能短暂中断。
6. 等待新 HTTPS 上线，重新读取全部设置，并对面板和订阅分别做本机 TLS 握手，确认实际证书和域名。

完成后会打印原端口与原路径对应的 HTTPS 地址，例如：

```text
面板：https://files.example.com:2095/8888/
订阅基础路径：https://files.example.com:2096/sub/
```

面板直接加载证书，不经过 Nginx 反代。已有 `webURI/subURI` 保持原样；若其中手动固定了旧 HTTP 地址，应在面板内按实际 HTTPS 地址维护。已绑定同一组文件路径时重复执行不会再次请求应用重建。

### 10.4 续期与失败恢复

续期继续由 acme.sh 原有 cron 负责，原 `reload-nginx.sh` 钩子保持原样。S-UI `v1.6.10` 的 Web/Sub 在新 TLS 握手时检查固定证书/密钥文件的 mtime 并重新加载；加载失败时保留旧证书。无需添加 S-UI 续期重启或第二个定时器。

每次操作的备份位于 `/var/lib/reality-site/backups/时间-S-UI动作/`，目录权限 `0700`；完整数据库与设置回执为 `0600`。完整数据库可能包含原账号、已有认证令牌等敏感配置，只保存在 root 私有目录，不会输出其内容。菜单 `9–11` 的交互或 `SUI_API_TOKEN` 输入令牌不额外写入状态、回执或钩子；四键回执不包含该输入令牌。菜单 `12` 的独立令牌文件及备份另按第 11 节管理。证书绑定状态保存在 `/var/lib/reality-site/s-ui-tls.json`。

失败时优先通过仍可访问的本机 API 写回原四键；面板开关失败只写回原 `webListen`，保留其他管理员同期提交的设置。如果重建后 API 完全不可用，才停止该实例、保存故障数据库及 WAL/SHM 原始材料，并用 SQLite 原生备份生成第二份一致快照 `failed-database/s-ui-after.db`，纳入操作期间已提交但仍位于 WAL 的变更。第二份快照通过完整性检查后，才分块原样恢复操作前官方备份并重新启动。完整恢复会还原操作前的数据库状态；操作期间新增账号、流量等已提交数据保留在第二份快照中，不会自动合并，需按实际情况核对恢复。

### 10.5 关闭和恢复公网面板

关闭指 S-UI 原生 Web 仅监听 `127.0.0.1`；本机 Token API、订阅服务和节点配置继续保留。没有原生 `webEnable` 开关，因此采用单独更改 `webListen` 的方式。

选择菜单 `10`，或运行：

```bash
sh /root/reality-site.sh sui-panel-off \
  --sui-service s-ui.service \
  --sui-url https://files.example.com:2095/8888/
```

如果还没启用 HTTPS，填写现有 HTTP 地址即可。此动作独立于证书申请，不要求先安装 acme.sh。脚本保存原 `webListen`，只提交 `{"webListen":"127.0.0.1"}`，请求一次官方应用重建，并等待 `ss` 确认实际 Web socket 已收回到本机。重建过程中 Web/Sub/核心可能短暂中断，配置和订阅监听保持原值。

重复关闭不会把第一次保存的原值覆盖为回环地址。如果先关闭 HTTP 面板，再执行证书绑定，脚本会将该实例的恢复入口同步为 HTTPS，保留原监听和关闭状态。状态位于 `/var/lib/reality-site/s-ui-panel.json`，不包含令牌。

恢复时选择菜单 `11`，或运行：

```bash
sh /root/reality-site.sh sui-panel-on --sui-service s-ui.service
```

脚本从私有状态读取仍可用的本机入口，再次输入完整令牌即可；也可追加 `--sui-token-file`。恢复精确写回原监听，包括原先的空字符串、IPv4 或 IPv6 地址，不统一改成 `0.0.0.0`。没有本脚本保存的记录时会停止，不猜测公网地址。

正常开关不停止整个 S-UI 服务、不改变 Web 端口/路径/证书，不修改 `subListen/subPort`、核心或防火墙，也不拦截 FRP、EasyTier、SSH 等业务。`127.0.0.1` 只收回 S-UI 直接公网监听；已有专门指向面板的 Nginx/FRP/DNAT 映射仍能转发到本机，需按这些映射自身配置处理。

实现依据：[官方 v1.6.10 API](https://github.com/alireza0/s-ui/blob/v1.6.10/api/apiV2Handler.go)、[部分设置与 TLS 字段](https://github.com/alireza0/s-ui/blob/v1.6.10/service/setting.go)、[原生证书热加载](https://github.com/alireza0/s-ui/blob/v1.6.10/network/tls.go)、[应用重建](https://github.com/alireza0/s-ui/blob/v1.6.10/app/app.go)。

## 11. S-UI 自然月：重置流量并延长下一期有效期

### 11.1 先在面板确认本期已付截至日

这项功能面向自己管理的所选用户。它保留 UUID、密码、入站关联、节点链接和额度，每个自然月账单边界把本期 `up/down` 清零，并将 `expiry` 延至下一个账单边界。它不是支付系统，不会验证付款，也不会自动操作所有用户。

以北京时间 2026-12-07 配置为例：本期已付截至日为 **2026-12-20 00:00:00**，首次清零应在这一天发生，清零后延期到 **2027-01-20 00:00:00**。12 月 7 日安装不能提前清零，也不能先把有效期延到 1 月。`volume` 原有额度一直保留，只有本期统计归零。

1. 登录 S-UI，点击左侧 **用户**。根路径为 `/8888/` 时，页面是 `/8888/clients`。
2. 找到需要设置的用户，记录 **ID**。在用户编辑窗口核实额度和当前到期时间。
3. 将当前到期时间设为本期真实已付截至日，例如 `2026-12-20 00:00:00`。已有更长有效期不要为套用示例而缩短。
4. 多个所选用户必须具有同一个首次账单边界；不同账单日不能塞进同一计划。
5. 核实没有全局 `globalReset` 定时重置。脚本遇到全局任务会停止，不会替你修改全局规则。
6. 按第 10.2 节在 **管理员 → 令牌** 创建有足够有效期的 API 令牌，立即保存完整值。

如果当前 `expiry=0`、已过期或与输入边界不一致，首次安装会拒绝。所选用户的原生 `autoReset/delayStart` 会在安装确认后关闭，避免固定天数重置或首次连接延期与自然月任务冲突；其他用户保持原值。

### 11.2 选择菜单 12，逐项配置

运行 `reality-site` 或 `sh /root/reality-site.sh`，选择 `12`：

```text
1. 配置/更新计划
2. 查看日期、账本与 timer
3. 停用后续自动任务，保留账本
4. 人工确认已提交的未决请求，不再次清零
0. 返回/退出
```

第一次选择 `1` 后，依次操作：

1. 确认脚本发现的 S-UI systemd 服务。多个实例时明确指定 `--sui-service`。
2. 输入完整公网面板 URL，例如 `https://files.example.com:2095/8888/`。保留真实端口和路径，实际 TCP 连接仍为本机 `127.0.0.1`。
3. 按隐藏提示粘贴完整 API 令牌。
4. 输入所选用户 ID；多个 ID 用逗号分隔，例如 `1,2`。
5. 输入 IANA 时区，默认 `Asia/Shanghai`。不能依赖 VPS 默认时区猜账单日。
6. 输入首次账单/重置边界，例如 `2026-12-20T00:00:00`。它必须等于这些用户当前的到期时间。
7. 输入原始账单日号，例如 `20`。29、30、31 遇短月取月底，之后恢复原日号，不累计固定 30 天。
8. 选择是否在重置后重新启用所选停用用户：`yes` 包括手动停用账号，推荐仅用于自己管理的用户；`no` 保留禁用状态。不要误选不希望自动恢复的账号。
9. 核对用户、当前有效期、首次边界、下期边界、时区、重新启用策略和 timer 状态。
10. 输入 `INSTALL` 才保存并安装；其他输入取消。

若入站没有显式 **Addrs**，S-UI 原生恢复用户可能使用请求的 HTTP Host 重建节点链接，因此 URL 必须保留现有节点真实公网服务器域名/IP，不能填 `127.0.0.1`。面板域名与节点服务器不同的情况，先将入站 Addrs 明确设为已有节点服务器，再建立计划。脚本会在任何用户 POST 前检查 Host/Addrs 与现有链接是否一致。

当前 API 的 HTTPS 使用自签名 CA 时追加 `--sui-ca-file /root/old-ca.pem`。月度无人值守任务不接受 `--sui-api-insecure`；面板只监听 IPv6 本机地址时使用 `--sui-connect ::1`。

相同操作也可提供参数，完整令牌仍通过隐藏提示输入：

```bash
# 以下 ID、域名、服务名和日期均替换为自己的真实值。
sh /root/reality-site.sh sui-monthly-setup \
  --sui-service s-ui.service \
  --sui-url https://files.example.com:2095/8888/ \
  --sui-connect 127.0.0.1 \
  --sui-client-ids 1 \
  --sui-first-reset 2026-12-20T00:00:00 \
  --sui-timezone Asia/Shanghai \
  --sui-anchor-day 20 \
  --sui-reenable yes
```

提供全部参数也仍需要 `INSTALL` 确认，不存在跳过核对的 `--yes`。输入令牌经确认后保存到 `/etc/reality-site/s-ui-monthly.token`，root 所有、权限 `0600`；JSON、回执、单元和日志只保存令牌文件路径。root 私有安装备份包含所选完整用户对象和旧令牌文件，可能含协议凭据，不应公开。

### 11.3 查看、更新令牌和更换计划

```bash
# 不调用 API；显示日期、账本摘要及 systemd timer。
reality-site sui-monthly-status

# 更新连接或输入新令牌；原用户、日期、完成/未决账本全部保留。
reality-site sui-monthly-setup \
  --sui-url https://files.example.com:2095/8888/
```

再次执行默认只更新连接和令牌，不允许悄悄改变原用户、日期或账本。当前已过期的原计划会在释放锁后安排一次补查：可能当场处理最近账期，已经完成的账期和未决请求不会再清零。首次未来边界安装的补查只跳过，不提前修改有效期。

明确更换用户或账单日期时使用 `--sui-new-plan`，提供新的月度参数，再输入 `REPLACE`。旧计划和完整账本保存到本次私有备份；存在 `pending/uncertain/committed_unconfirmed` 等未决记录时拒绝替换。新日期同样必须在未来并等于所选用户当前到期时间。更换计划或更新令牌都保留原 timer 的启用/停用状态。

### 11.4 调度、停用和恢复

timer 使用带指定时区的 `OnCalendar`，另有开机 2 分钟补查和 `Persistent=true`，没有每分钟启动 Python 的轮询。29/30 补二月末，31 使用每月最后一天。账本记录每个用户已经完成或未决的账期，重启或跨过多个账期时只补最近周期一次。

每次执行先取得共享 flock，timer 最多等待 30 秒；等待期间配置发生变化时，拿锁后重读配置和令牌。安装或证书/监听动作释放锁后，只有允许调度、当前 timer 仍启用且配置/账本/回执一致，才安排一次非阻塞补查。它不停止或重启正在执行 API 请求的 oneshot。

```bash
# 停用后续调度，保留计划、令牌及完成/未决账本。
reality-site sui-monthly-stop

# 人工核对计划后，明确恢复已停用 timer。
systemctl enable --now reality-site-s-ui-monthly.timer

# 安排一次补查；日期和账本守卫仍有效，不能用来强制重复清零。
systemctl start --no-block reality-site-s-ui-monthly.service

# 查看执行结果；日志只输出安全摘要。
journalctl -u reality-site-s-ui-monthly.service --no-pager -n 50
```

停用时已有请求可继续完成，不强制终止它。菜单 `9–11`、令牌更新和 `REPLACE` 不会自动恢复原已停用 timer。

### 11.5 文件与失败处理

| 路径 | 用途 |
| --- | --- |
| `/etc/reality-site/s-ui-monthly.json` | 服务、API 入口、所选 ID、时区、账单边界 |
| `/etc/reality-site/s-ui-monthly.token` | 独立 root/0600 完整令牌 |
| `/var/lib/reality-site/s-ui-monthly-state.json` | 原子保存的完成/未决账本 |
| `/var/lib/reality-site/s-ui-monthly-setup.json` | 实例与数据库位置等安装回执 |
| `/run/lock/reality-site-s-ui-monthly.lock` | 与证书/监听动作共用的 flock |
| `/usr/local/lib/reality-site/sui-monthly-reset.py` | 安装时从单文件解出的助手 |
| `/etc/systemd/system/reality-site-s-ui-monthly.service` | 一次性执行单元 |
| `/etc/systemd/system/reality-site-s-ui-monthly.timer` | 自然月与开机补查调度 |

清零请求先持久化意图，再调用单元素 `clients/editbulk`，并读取完整用户核验。响应丢失或中途崩溃时只回读账本与服务端，不再次发送同一清零；数据库已提交但核心应用未证实的请求保持未决。缺失、空 `{}`、不匹配或损坏账本均停止 API 操作，不能删除账本让脚本“从头再来”。

未决请求先在 S-UI 与实际节点核实流量已归零、有效期已延至目标边界，并确认核心生效，再使用菜单 `12 → 4` 人工确认。仅状态证据充分的请求允许记录完成；没有提交证据时不得猜测。参数形式如下：

```bash
# ID 换成已经实际核验的未决用户；本命令只确认，不重新清零。
reality-site sui-monthly-acknowledge \
  --sui-ack-client 1 \
  --sui-confirm-core-applied
```

安装失败只按当前完整用户模型恢复原生开关，保留同期流量和有效期，不整库还原。证书/监听动作与月度助手共用锁，成功后同步本机入口与计划指纹，保留完成/未决记录；新证书替换时清除旧 CA，监听切换保留原 CA 和公网 Host。S-UI 已恢复但月度元数据同步失败时尝试停用后续 timer，明确提示人工核查，附属调度失败不会触发覆盖管理员并发设置的整库恢复。

月度功能以 S-UI `v1.6.10` 原生 API 和用户保存行为为基线。74 项助手测试与 22 项安装器/接线测试覆盖账单、重复执行、未知提交、Host/Addrs 竞争、Token、暂停计划、证书入口同步和锁外补查。本机 Windows 的月度检查为 86 项通过、10 项跳过；跳过项需要 Linux root 的真实 flock/私有权限、创建软链接权限或 `systemd-analyze`。真实 Linux 日历解析与 root 文件检查由 CI 执行。测试没有连接或修改实际 VPS 的 S-UI 用户。
