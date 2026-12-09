# Debian：精简 OpenList、acme.sh 和 Nginx 一键部署

交付文件是单个 `reality-site.sh`，在 Debian 上用 `sh` 执行，入口自动切换到 Bash。脚本安装必要依赖，提供中文菜单，也支持参数运行。精简 OpenList 使用 `bingbinghj/OpenList` 的 Lite 发行包，仅保留页面和登录等功能。

脚本版本为 `1.9.5`。它负责伪装站、证书和 Nginx，也可管理已经安装的 S-UI 的回国流量屏蔽、YouTube/Music 分流、公网面板开关及自然月流量重置和延期；另提供 DNS 切换、GitHub IPv6 访问、附加 IPv6 分配、主机名、上海时区、网络测绘调优及按功能恢复备份。它不安装 S-UI、不从主菜单创建代理入站；这些独立管理动作不加入 OpenList 程序。面板与订阅证书按第 10 节手动填写。

脚本提供 24 项连续编号的持续交互菜单，每项操作完成、取消或一般失败后返回菜单，主菜单输入 `0` 退出。主菜单只显示简短选项，选中功能后再提示相关信息；菜单 `22` 保留完整端口快照。需要确认的操作只接受 `y/n`，回车按 `n`；多选列表回车全选当前实时可选项，域名、密码、单选出站和确认不适用全选。YouTube 与自然月计划各有一个子菜单，输入 `0` 返回主菜单。各项由操作者独立选择，菜单 `15` 的两端调优操作见第 16 节。

## 1. 准备域名和服务器

推荐 Debian 12 或 Debian 13，使用 systemd，以 root 运行。

1. 准备一个域名，例如 `files.example.com`。
2. 有公网 IPv4 时将 A 记录指向这台服务器；有可用公网 IPv6 时设置对应 AAAA。仅有 IPv6 的服务器使用可达的 AAAA 即可，域名验证不要求 A 记录；已有错误或不可达的 A／AAAA 记录需要先修正。
3. 域名使用直接 DNS 解析，不开启 CDN 代理。
4. 持续放行公网 TCP 80，申请成功后也不关闭。HTTP-01 申请和后续自动续期都需要它；启用 AAAA 时 IPv6 的 TCP 80 同样必须可达。已有 Nginx 的 HTTP 网站可保留。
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
1. 安装伪装站
2. 申请/安装证书
3. 配置 Nginx
4. 屏蔽回国流量
5. 取消回国屏蔽
6. 配置 YouTube / Music
7. 取消整组 YouTube / Music 配置
8. 关闭公网面板
9. 恢复公网面板
10. 自然月计划
11. 开启 DNS 解锁
12. 关闭解锁（普通 DNS）
13. 开启 GitHub IPv6 访问
14. 取消 GitHub IPv6 访问
15. 测试与调优
16. 检查内核更新
17. 升级内核
18. 清理旧内核
19. 修改主机名
20. 设置上海时区
21. 分配 IPv6
22. 检查在用端口
23. 查看状态
24. 恢复功能备份
0. 退出
```

首次部署依次选择 `1` 安装精简站点、`2` 输入域名和 ACME 账户邮箱申请证书、`3` 配置 Nginx。每项结束后回到主菜单，可继续选择下一项；如果没有额外的 TLS 服务需要复用，SNI 映射提示直接回车。

也可直接传入参数，替换下面的域名和邮箱：

```bash
sh /root/reality-site.sh site
sh /root/reality-site.sh acme --domain files.example.com --email you@example.com
sh /root/reality-site.sh nginx --domain files.example.com
```

交付文件可使用 Debian 的 `sh reality-site.sh` 运行，入口自动切换到 Bash；也可直接使用 `bash reality-site.sh`。

主菜单回车或无效选项只重新显示菜单，不默认安装。YouTube 和月度子菜单的 `0` 返回主菜单，恢复菜单中的 `0` 逐层返回；直接用参数执行的单项命令仍在完成后退出。终端关闭或输入流结束会结束交互，避免无限循环。

每次进入一个功能，脚本都会重新读取该功能相关、可核验的实际配置。已安装 OpenList 的默认端口以其当前配置为准；托管 Nginx 的域名、HTTP/TLS 后端端口和完整 SNI 映射以当前 `http.conf/stream.conf` 为准；S-UI 的原生 API 地址以当前运行实例为准。先核对实际值，再应用显式参数或本轮输入；不会把旧状态中已删除的 SNI 映射补回来。未知配置结构、文件归属不明确或运行进程与配置不符时停止该动作，保留原文件；S-UI 等独立动作不因无关站点的文件或监听问题失败。

部署期间可能需要下载软件包。Python 3 用于安全读取已有 Nginx 配置并保存备份，它由脚本安装；不需要另外下载或手动运行 `.py` 文件，也没有常驻 Python 进程。

## 3. 三个动作分别运行

### 安装精简 OpenList

```bash
sh /root/reality-site.sh site
```

使用已有精简版安装器进行下载、校验和 systemd 配置。站点使用独立用户运行，首次安装默认仅监听 `127.0.0.1:5244`。首次安装输出初始化账号和随机密码，请保存。已有安装从可信安装记录定位实际数据目录，再读取其中 `config.json` 的监听端口；运行中的站点还会核对进程、程序、数据目录和监听，不能用旧安装记录的端口覆盖实际设置。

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

菜单 `2` 每次都会确认本次申请或续期使用的域名；存在可核验的托管 Nginx 入口时，以实际域名作为默认值，尚无该入口时才使用可信保存值，回车沿用。显式传入 `--domain` 时直接使用该参数，不重复询问。重新确认不代表自动更换已有站点域名：实际入口与本次输入不同仍需按迁移保护核对，不能通过删除状态文件绕过保护。

已有 acme.sh 账户时，邮箱默认值优先读取当前 Let's Encrypt 的 `CA_EMAIL`，其次读取 `ACCOUNT_EMAIL`；没有可用值才询问。需要明确更换邮箱可传入 `--email`。读取这些配置不执行其中的 shell 内容，未知格式不会被当成有效默认值。

证书动作只核对并重建托管的 HTTP-01 验证区段，已有 HTTPS 区段原样保留；与本次证书无关的 stream 布局不会阻断申请。实际 HTTP/HTTPS 域名仍须一致。HTTP 验证区段含无法识别的修改时停止重建；完整 Nginx 入口动作则继续按其全部模板检查。

申请前的系统主机名解析（NSS）遵循 `/etc/nsswitch.conf`，结果可能来自 `/etc/hosts`、本机 DNS 或其他已配置的解析来源，并非只查询公网 DNS。同一域名同时作为 VPS 主机名时，hosts 中的回环映射可能合法，不需要为了申请证书删除它。

系统解析失败，或结果包含回环、未指定、链路本地或私网地址时，脚本自动通过 HTTPS 查询公网 A 和 AAAA：先使用 Google，Cloudflare 作为备用，采用直连并验证 HTTPS 证书。确认公网结果仅含公网地址后继续 HTTP-01；公网查询失败或返回非公网地址时停止。这个步骤不修改 hosts、localhost 或系统 DNS，也不依赖 `dig`。仅有正常可达 AAAA 的情况不要求补 A 记录。

若输出显示目标域名当前解析为 `127.0.0.1` 或 `::1`，按下面的只读步骤核对，先替换示例域名：

```bash
# 将 files.example.com 替换成实际申请域名；这些命令只读取数据。
getent ahosts files.example.com
grep -n -i -F -- files.example.com /etc/hosts
command -v dig
```

1. `getent ahosts` 显示本机的系统解析结果；记录它与公网记录的差异，本机回环结果不等同于公网 DNS 记录。
2. 搜索 `/etc/hosts` 时确认是相同域名且未被注释的条目，不能把相似域名或注释当作生效条目。`/etc/resolv.conf` 中的 `nameserver 127.0.0.53` 或 `nameserver 127.0.0.1` 表示本地 DNS 服务地址，不是目标域名的 A 记录。
3. 手工对照时，已安装 `dig` 可用 `dig @可达公共DNS的IP 实际域名 AAAA +short` 和 `dig @可达公共DNS的IP 实际域名 A +short` 查询公共解析器；仅 IPv6 的 VPS 使用可达的 IPv6 公共解析器。没有 `dig` 时，到 DNS 管理界面核对该域名的 AAAA/A 记录；脚本的自动 HTTPS 公网查询不需要安装 `dig`。
4. 核对该 hosts 条目是否用于 VPS 主机名或已有服务。合法主机名映射、localhost 条目、lo 回环接口及其他服务配置都保留，不要求为了签发证书删除或修改它们。公网 DNS 记录本身错误时，再到 DNS 管理界面修正目标域名的记录。

脚本先配置 Nginx 的 HTTP-01 验证路径，然后安装官方 acme.sh，由 acme.sh 自动使用其默认算法和密钥长度申请 Let's Encrypt 证书，并通过 `--install-cert` 安装到：

```text
证书：/etc/ssl/reality-site/fullchain.pem
私钥：/etc/ssl/reality-site/privkey.pem
```

私钥权限为 `0600`，证书目录仅 root 可访问。面板和 TUIC 可以直接使用这两个文件路径。

本机 HTTP-01 自检主动连接 `127.0.0.1:80`，同时设置申请域名的 HTTP Host，用于检查 Nginx 的 `/.well-known/acme-challenge/` 路径。这不是域名的 DNS 解析结果，也不表示要求服务器有公网 IPv4。本机自检成功只证明本机路径可用，不能证明公网 DNS 解析、外部 IPv6 可达性或 CA 验证已经成功；签发仍由 CA 从公网验证域名和 TCP 80。

续期使用 acme.sh 自己安装的 cron 任务。脚本不创建另一套续期定时任务。证书安装时保存 Nginx 重载命令，续期后检查配置并重载正在运行的 Nginx。

HTTP-01 续期仍通过公网 TCP 80 访问 `/.well-known/acme-challenge/`，不是通过 HTTPS 443 完成。Nginx 的 80 端口和该验证路径持续保留；普通网页请求继续按原配置跳转或拒绝。防火墙及提供商安全组都要持续允许此入口，域名存在 AAAA 时 IPv6 也需要可达。脚本没有自动关闭 TCP 80 或其他端口的防火墙动作。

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

再次配置时重新核对实际托管的 HTTP、TLS 和 SNI 配置，沿用本次读出的端口与完整映射。实际配置与旧状态记录不一致时，不把旧记录强行写回；无法安全识别的外部配置或模板结构需要先人工核对。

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

### 创建 VLESS 时提示 TCP 443 已占用

出现 `listen tcp 0.0.0.0:443: bind: address already in use`，表示新入站要使用的 TCP 443 已有监听。先选择脚本菜单 `22`，或在 VPS 上执行只读检查：

```bash
sh /root/reality-site.sh ports
ss -lntup
```

核对 TCP 443 的绑定地址和进程；`[::]:443` 的双栈监听也可能占用 IPv4 的 TCP 443。若进程是本脚本配置的 Nginx，保留 Nginx 的公网 TCP 443，将 VLESS+REALITY 改为回环监听 `127.0.0.1:1443`，握手目标使用网站 TLS 后端 `127.0.0.1:8443`。若是其他 TLS 服务，先按第 5 节安排端口复用。TUIC 使用 UDP 443，与这里的 TCP 443 是不同监听。

### 在 S-UI 设置服务器端监听

以下路径按 S-UI `v1.6.10` 中文界面说明。打开 `<面板根路径>/inbounds`，本例为 `/8888/inbounds`，编辑已有的 VLESS+REALITY 入站（例如本例的 `BageDE`）。切到“服务器端”页签，在“监听”卡片将“地址”改为 `127.0.0.1`、“端口”改为 `1443`；REALITY 参数按下面填写：

REALITY TLS 配置在独立页面编辑：打开 `<面板根路径>/tls`（本例为 `/8888/tls`），编辑该入站引用的 REALITY 配置，将“握手服务器”填为 `127.0.0.1`、“服务器端口”填为 `8443`。

```text
监听地址：127.0.0.1
监听端口：1443
TLS / REALITY 的服务器名称：files.example.com
REALITY 握手服务器：127.0.0.1
REALITY 握手服务器端口：8443
```

UUID、REALITY 私钥、公钥及 Short ID 继续由面板生成和管理。客户端仍连接服务器公网地址的 **TCP 443**，SNI 填 `files.example.com`。

### 在客户端页签公布公网 443

服务器端监听改为 `1443` 后，还需设置订阅使用的地址和端口：

1. 在同一个入站的编辑窗口切到“客户端”页签。
2. 找到“多域名”，点击 `＋` 新增地址条目。
3. 将“服务器地址”填为客户端可访问的真实公网 IP 或域名；将“服务器端口”填为 `443`。
4. `＋` 新增时会预填服务器监听端口 `1443`，必须手工改成 `443`。这里公布的是客户端连接地址，回环地址 `127.0.0.1` 不能用作客户端的服务器地址。
5. 保存入站，重新更新客户端订阅，检查节点的服务器地址为公网 IP／域名、端口为 `443`，REALITY SNI 为 `files.example.com`。

“多域名”地址条目的 `server` 和 `server_port` 覆盖订阅中的连接地址和端口，服务器端的回环监听仍为 `127.0.0.1:1443`。需要分别公布 IPv4 和 IPv6 时，可在同一个入站添加对应公网地址条目，服务器端口都填 `443`，它们共用同一个 REALITY 后端。

最终链路为：客户端 → 公网 Nginx TCP 443 → 本机 VLESS+REALITY TCP 1443 → 未通过 REALITY 认证的访问进入本机网站 TLS 8443。

脚本还保存供参考的入站字段片段：

```text
/var/lib/reality-site/sing-box-inbound.patch.json
```

这个片段不包含完整入站或用户信息，不应直接覆盖整个 sing-box 配置。

IPv4 和 IPv6 的 VLESS 客户端可使用不同服务器地址连接同一个 Nginx TCP 443 入口，不需要创建两个占用同一回环端口的 REALITY 服务。TUIC 需要由面板创建可用的 UDP 监听和订阅模板；本脚本不会修改面板订阅。

若内部端口已占用，首次部署时可指定：

```bash
sh /root/reality-site.sh site \
  --site-port 5245 --reality-port 1444 --tls-port 8444 --legacy-port 9444
sh /root/reality-site.sh acme --domain files.example.com --email you@example.com
sh /root/reality-site.sh nginx --domain files.example.com
```

端口不能彼此重复，也不能与 80、443 相同。已有 OpenList 的账号和实际端口不会被强制替换；再次进入菜单会重读当前值作为默认值。改变 REALITY 端口时，需要在面板中同步修改。

## 5. 已有业务占用 443：端口复用

### 原来就是 Nginx 的普通 HTTPS 网站

例如现有 `app.example.com` 在 Nginx 的 TCP 443 上提供网站，新增 `files.example.com` 提供 OpenList。

执行 `nginx` 时，脚本解析现有配置，将可安全迁移的 HTTPS 虚拟主机改为 `127.0.0.1:9443`，保留原证书、应用配置和 HTTP 80 入口。再由统一的 TCP 443 SNI 入口转发：

```text
files.example.com → 本机 REALITY 1443 → 本机网站 TLS 8443
app.example.com   → 原 Nginx HTTPS 网站 9443
未知或空 SNI       → 拒绝 TLS 握手
```

现有非 443 的 Nginx stream 服务继续保留。重复执行不会再创建第二个 `stream {}`。

新站点域名应与原业务域名不同。正则或动态 `server_name`、共享 include 中的 `listen 443`、非 TLS 的 TCP 443、PROXY protocol 等特殊监听，以及已经占用 TCP 443 的 stream 入口，需要先手工整理；脚本会说明原因并停止该次自动迁移。

### TCP 443 被另一个 TLS 程序使用

例如 Caddy 或其他标准 TLS 服务。先把它的 TLS 监听改到空闲的本机端口，例如 `127.0.0.1:9555`，保留它自己的证书和应用配置。

完成第 3 节的站点和证书部署后，添加 SNI 映射：

菜单 `3` 出现“其他 TLS 服务的 SNI 映射”提示时，可以输入 `app.example.com=127.0.0.1:9555`；多条使用逗号分隔。回车表示本次不添加额外映射，已有的实际映射仍保留；只有自己的 OpenList/REALITY 域名时，无需在这里重复填写它。

```bash
sh /root/reality-site.sh nginx \
  --domain files.example.com \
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

这些限制适用于新 OpenList 网站。`server_tokens off` 隐藏 Nginx 版本号，响应中仍可出现 `Server: nginx`；原业务的 Host 规则和响应头保持其原配置。REALITY 只有在 S-UI 绑定 `127.0.0.1:1443` 时才作为内部后端，不能把它另设为公网监听后仍认为所有访问都经过 Nginx。

部署动作会自动识别 TCP/UDP 监听、绑定地址和所属进程，菜单 `22` 可单独查看同样信息及内部端口监听状态。空闲候选端口与已有业务占用不同；无法确认用途的监听会显示详情，不自动判为闲置。端口快照不能代替 Docker、FRP、NAT 转发或动态端口配置的完整核查，脚本没有自动关闭任意闲置端口的防火墙动作。

自己的有效域名仍然可以被别人填作 REALITY 的握手目标。公开可访问的网站和合法 SNI 无法仅靠 Nginx 完全阻止这种用法；上述设置针对未知 SNI、错误 Host 和内部端口暴露。

## 7. 管理、备份和排查

安装后再次运行菜单：

```bash
reality-site
```

更新并运行仓库最新版，重新下载单文件即可：

```bash
curl -fL --retry 3 \
  https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/reality-site.sh \
  -o /root/reality-site.sh
sh /root/reality-site.sh --version
sh /root/reality-site.sh
```

`sh /root/reality-site.sh` 使用本次下载的代码；`reality-site` 打开本机已经保存的管理入口。先下载最新版再执行所需管理动作，可避免继续运行旧文件。

查看状态和日志：

```bash
reality-site status
nginx -t
journalctl -u nginx -u openlist-lite --no-pager -n 80
ss -lntup
```

菜单 `23` 或 `reality-site status` 先显示当前可核验的实际站点与 Nginx 默认值，再显示历史部署记录；读取状态不会把观察到的值写回配置。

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

原网站部署功能的 16 项单元测试和 42 项 Debian 13 隔离检查已通过。测试覆盖配置解析、输入校验、双栈监听迁移、已有 stream、SNI 映射、冲突保护和文件恢复。隔离检查使用独立网络命名空间，运行真实 Nginx 1.26.3、公开 OpenList Lite 二进制、官方 acme.sh 安装及证书安装流程，并验证原业务复用、REALITY 和 TUIC 的 IPv4/IPv6 连接。测试机原有 s-ui、SSH、监听和 nftables 规则保持不变。

`1.9.0` 完整本地隔离套件共 935 项，894 项通过，41 项因 Windows 平台、Linux root 权限、软链接或原生命令条件跳过；跳过不计为通过。测试使用临时根目录、模拟 API/系统命令，以及隔离安装后自动清理的 PyYAML/tzdata，不连接或修改 VPS。覆盖最终 23 项菜单、11 助手生成、回国/媒体规则取消、单应用保留、DNS 真实来源与复合恢复、GitHub 有限映射、五份轮换、未决保护、月度无变化补查和并发漂移。这个本地结果不替代生产链路测速或真实 S-UI 核心的客户端验收。

`1.9.1` 的本次增量隔离检查运行 `test_generate` 和 `test_github_ipv6`，共 99 项，98 项通过，1 项因 Windows 的 Linux 权限条件跳过。测试使用临时目录及模拟 HTTPS/DNS，不访问实际网络或执行依赖安装。两份发布脚本内容一致，UTF-8/LF、Bash 语法与 `--version`、维护和仓库生成器的 `--check`，以及 11 个内嵌助手与维护源码的逐字核对均通过。这是本次修复的增量结果，完整套件统计仍按上述 `1.9.0` 记录。

`1.9.2` 候选池增量检查运行 `test_generate`、`test_github_ipv6`、`test_github_ipv6_pool`、`test_menu` 与 `test_backup_restore`，共 235 项，231 项通过，4 项因 Windows 的 Linux 权限条件跳过。测试只在临时目录模拟 DNS/HTTPS，涵盖真实 TTL、缓存优先、同网关冷却、过期重查、配置竞争与固定恢复目标；没有进行该版本的 VPS 实机或完整网络吞吐验收。两份生成脚本一致，两个生成器 `--check`、Bash 语法、`--version` 和仓库 `git diff --check` 均通过。

`1.9.3` 候选目录增量检查运行上述五个模块，共 254 项，250 项通过，4 项因 Windows 的 Linux 权限条件跳过。新增 19 项覆盖可用映射下补建/迁移目录的确认和取消、目录完整时不写入、原 TTL 保留、确认和 HTTPS 期间并发修改、提交失败回撤、Cloud-init 来源身份保持、无网络目录恢复及最近五份轮转。测试仍只使用临时目录和模拟 DNS/HTTPS，未对该版本进行 VPS 实机或网络吞吐验收。两份生成脚本一致，两个生成器 `--check`、Bash 语法、`--version` 和仓库 `git diff --check` 均通过。

额外的仅 IPv6 实机只读探测实际 GET 官方版本 API、`SHA256SUMS` 和 raw 安装脚本，三项均返回 HTTP 200、curl 状态 0、TLS 校验结果 0；版本为 `v1.6.10`，校验和文件为 806 字节，raw 脚本为 34,411 字节。这次探测未下载完整安装包或执行安装器，只确认当次元数据与脚本链路可达，正式配置仍会重新验证。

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
y
```

输入 `n` 或直接回车取消；非 `y/n` 输入报错并返回菜单。菜单选项 `17` 等同于这一流程。被 `apt-mark hold` 锁定的内核元包保持锁定，不绕过锁定；升级模拟若要求删除软件包、混入其他发行版、降级或安装其他架构就停止。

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
y
```

菜单选项 `18` 同样先显示具体包列表，再要求此确认。没有跳过这一步的 `--yes` 参数；缺少可用终端时不会执行删除。

确认后重新核验包状态和启动保护集合，并添加本次专属 APT `Pre-Install-Pkgs` Version 3 守卫。守卫在 apt 最终事务中检查完整操作、名称、架构和版本：如果模拟与实际执行之间发生变化，或者实际事务出现计划外安装/删除，就在交给 dpkg 前拒绝执行。系统原有 APT 钩子和 Debian 引导器钩子继续保留。

### 9.4 维护源码与验证范围

维护源为 `manager.py`、`launcher.sh.in` 和 12 个助手：`sui-monthly-reset.py`、`sui-route-guard.py`、`network-tune.py`、`sui-socks.py`、`sui-youtube.py`、`dns-unlock.py`、`backup-restore.py`、`sui-restore.py`、`host-restore.py`、`network-restore.py`、`github-ipv6.py`、`ipv6-address.py`。Linux 端助手完整嵌入单文件，不在安装时从外部下载第二份 Python 程序；内部 SOCKS 兼容实现没有主菜单入口。Windows 配套客户端使用第 16 节的独立固定版本发行资产。同步发布脚本：

```bash
cd script/reality-site-src
python3 -B generate.py
python3 -B generate.py --check
python3 -B -m unittest discover -s . -p 'test_*.py' -v
```

本工作区生成器写两个明确路径：维护目录的 `install-reality-site.sh` 和仓库的 `../repos/OpenList/script/reality-site.sh`；仓库内的维护生成器按其所在布局写发布脚本。生成器用 AST 检查 12 个唯一占位和全部 Python 源码，不执行源码，采用 UTF-8/LF 并完整嵌入管理引擎和助手。`python3 -B generate.py --check` 只读核对生成物是否与维护源一致；部署时只需下载单个 `script/reality-site.sh`。

既有内核功能有 31 项本地 mock/解析测试，覆盖已启用 BBR 仍升级新候选、同 ABI 包补丁更新、官方源隔离、来源核验、auto/manual、hold、容器、回退保护、共享包保留及实际 APT 事务守卫；原配置功能有 16 项测试，均已通过。1.2.0 增加的 31 项 S-UI 检查也已通过，当时合计 78 项，覆盖四键部分更新、交互令牌不回显或额外保存、官方备份、响应丢失后恢复、真实 WAL 已提交变更的一致快照、实际 TLS 的 SNI/域名/叶证书验收、面板只改 Web 监听、重复关闭保留原值、通配监听显示、先关闭 HTTP 再绑定 HTTPS 后恢复，以及并发设置更新时的单键回滚。1.4.0 已移除公开的 S-UI 自动证书绑定入口，旧绑定实现和相关测试仅为内部兼容保留。**这些功能没有在 VPS 上操作真实 S-UI 或内核；真实 TLS 检查仅运行本机临时服务。前述 42 项 Debian 13 隔离检查属于原网站部署验证，不包括新增 S-UI 或内核操作。**

单文件脚本另通过 Bash `-n` 语法检查和 `--version` 验证；`generate.py --check` 确认父目录发布脚本与维护源码一致。所有维护源和生成产物均经过 UTF-8 检查，没有替换字符。

1.3.0 另有 74 项月度助手和 22 项安装器/接线检查，当时完整套件共 174 项；本机 Windows 164 项通过、10 项按平台跳过，Linux CI 的普通套件与 root 补验共同覆盖这些检查。跳过项与平台验证边界见第 11 节，不将 Windows 跳过记为已通过。

实现参考 Debian 官方文档：`apt-get(8)` 的模拟、`--no-remove`、认证和自动删除选项；`apt.conf(5)` 的 `Pre-Install-Pkgs` Version 3 协议；Debian kernel handbook 的原生 image/initramfs/引导器钩子。参考加速脚本只作只读对照，没有执行其代码或复制其固定 sysctl 参数。

## 10. 已安装 S-UI：手动启用 HTTPS 和公网面板开关

### 10.1 先确认面板与证书

1. S-UI 必须已经安装且由 systemd 运行。公网面板开关按官方 `v1.6.10` 原生 API 实现；脚本不安装或升级面板。
2. 先用菜单 `2` 或 `acme` 为站点域名申请并安装证书。证书与私钥继续使用 `/etc/ssl/reality-site/fullchain.pem` 和 `/etc/ssl/reality-site/privkey.pem`。
3. 核对脚本发现的原生面板地址，包括协议、端口和整个根路径；只有缺项才补充输入。例如 `http://你的地址:2095/8888/` 的根路径是 `/8888/`，不能替换成默认的 `/app/`。
4. 面板、订阅的域名必须被证书覆盖。使用非 root 用户运行 S-UI 时，使该服务用户可以读取证书及私钥；脚本不自动放宽私钥权限，也不改变服务用户或隔离目录。

脚本从当前 systemd 主进程发现实际二进制和数据库目录，继承真实的 `SUI_DB_FOLDER`。安装位置可以不是 `/usr/local/s-ui`；多实例或服务被重命名时，用 `--sui-service` 明确选择实例。

### 10.2 自动发现面板地址、复用 API 令牌

菜单 `4/5` 的回国屏蔽、`6/7` 的媒体路由、`8/9` 的面板开关和 `10 → 1/2` 的自然月配置及状态查询共用地址与令牌发现流程；手动填写证书不需要提供 API 令牌。

脚本从当前 systemd 运行进程定位实际数据库，只读 `webListen`、`webDomain`、`webPort`、`webPath`、`webCertFile`、`webKeyFile`、`webURI` 七项设置。当前数据库字段优先，同实例的私有记录补缺项；已知字段不重复询问，缺少的域名、原生端口、路径、协议和本机连接 IP 分别提示补充。

面板域名优先采用 `webDomain`，其次采用经核验的同实例旧 Host，最后只从合法 `webURI` 提取主机名。原生端口、路径和协议沿用当前面板设置；反代 `webURI` 中的端口和路径不用于替换原生 API 入口。脚本会显示最终完整 URL，例如 `https://files.example.com:2095/8888/`，其中的域名继续用于 HTTP Host 和 TLS SNI。合法的 `[IPv6]` 地址先规范为裸地址，再生成正确的 URL。

自动选择本机连接 IP：

| 当前原生监听 | 自动使用的本机连接 IP |
| --- | --- |
| 空值或 `0.0.0.0` | `127.0.0.1` |
| `::` 或 `[::]` | `::1` |
| 特定本机 IP | 该 IP |

显式 `--sui-url`、`--sui-connect` 可覆盖发现结果，仍检查原生面板端口、路径及监听进程 PID。实际连接 IP 必须属于本机；关闭公网监听后仍可使用真实域名的 Host/SNI 连接本机 API，月度任务继续运行。

API 令牌按以下顺序选择：

1. 显式 `--sui-token-file` 指定的 root 所有、权限 `0600` 或更严格的私有文件。
2. `SUI_API_TOKEN` 环境变量。
3. 同实例月度配置和安装回执共同核验通过后，读取原 `token_file` 指向的私有令牌文件。
4. 没有上述来源时，才隐藏输入完整令牌。

需要更换令牌时使用 `--sui-new-token`，跳过环境变量与旧令牌文件并重新隐藏输入；它与 `--sui-token-file` 互斥。脚本不读取 S-UI 原生令牌表，也不新增通用令牌缓存。新输入仅在确认并成功安装/更新月度计划后保存为独立 root/`0600` 文件；路由和面板操作的输入不另行落盘，令牌不写进日志、命令行参数、JSON 或 systemd 单元。

缺少可用完整令牌时，按实际页面创建：

1. 登录当前 S-UI 面板，点击左侧 **管理员**。
2. 点击页面上方 **令牌**。
3. 在令牌弹窗点击 **添加**，填写描述和到期天数，再点击 **添加**。
4. 立即复制新生成的完整令牌；以后列表仅显示遮罩，不能填写 `****`。

根路径为 `/8888/` 时，管理员页面是 `/8888/admins`，没有 `#`。隐藏输入不回显；无终端时使用上述文件或环境变量来源，不能使用要求重新交互的 `--sui-new-token`。

当前 API 使用自签名 CA 时可指定 `--sui-ca-file /root/old-ca.pem`。面板开关可用 `--sui-api-insecure` 明确访问本机旧自签名或过期 HTTPS；无人值守月度任务不接受此选项。实际 TCP 连接始终指向本机，不能借此操作远程面板。

### 10.3 在面板手动填写证书和私钥

1. 登录当前面板，进入左侧 **设置**。根路径为 `/8888/` 时，页面是 `/8888/settings`。
2. 在 **界面** 页签填写下列两个字段。
3. 在 **订阅** 页签填写同样两个字段。

| 字段 | 文件路径 |
| --- | --- |
| SSL 密钥 (Key) 路径 | `/etc/ssl/reality-site/privkey.pem` |
| SSL 证书 (cert) 路径 | `/etc/ssl/reality-site/fullchain.pem` |

4. 点击 **保存**，再点击 **重启面板**。
5. 使用 `https://证书域名:原面板端口/原根路径/` 访问，例如 `https://files.example.com:2095/8888/`。订阅也使用 HTTPS，端口和根路径保持面板中的实际值。

这里填写文件路径，不复制 PEM 内容，也不填写单独的公钥文件。面板直接读取证书，不需要 Nginx 反代。手动页面不要求 API 令牌；网页内部仍使用已登录会话调用保存和重启接口。首次 HTTP 切换为 HTTPS 会重建应用及核心，可能短暂中断节点。

若 `webURI/subURI` 手动固定了旧 HTTP 地址，按新的实际 HTTPS 地址维护。已经配置自然月任务的实例，在手动改变面板协议、端口或根路径后，用菜单 `10 → 1` 重新发现并更新该任务的本机 API 入口；完整账本和原 timer 启停状态保留。

### 10.4 固定路径续期与面板操作备份

续期继续由 acme.sh 原有 cron 负责，原 `reload-nginx.sh` 钩子保持原样。S-UI `v1.6.10` 的 Web/Sub 在新 TLS 握手时检查固定证书/密钥文件的 mtime 并重新加载；加载失败时保留旧证书。无需添加 S-UI 续期重启或第二个定时器。

脚本的面板开关备份位于 `/var/lib/reality-site/backups/时间-S-UI动作/`，目录权限 `0700`；完整数据库与设置回执为 `0600`。完整数据库可能包含原账号、已有认证令牌等敏感配置，只保存在 root 私有目录，不会输出其内容。交互或 `SUI_API_TOKEN` 输入令牌不额外写入状态、回执或钩子；菜单 `10` 的独立令牌文件及备份按第 11 节管理。

面板开关失败时优先通过仍可访问的本机 API 只写回原 `webListen`，保留其他管理员同期提交的设置。如果重建后 API 完全不可用，才停止该实例、保存故障数据库及 WAL/SHM 原始材料，并用 SQLite 原生备份生成第二份一致快照 `failed-database/s-ui-after.db`。第二份快照通过完整性检查后，才分块原样恢复操作前官方备份并重新启动。完整恢复会还原操作前数据库状态；期间新增账号、流量等已提交数据保留在第二份快照中，不自动合并，需按实际情况核对恢复。

### 10.5 关闭和恢复公网面板

关闭指 S-UI 原生 Web 仅监听 `127.0.0.1`；本机 Token API、订阅服务和节点配置继续保留。没有原生 `webEnable` 开关，因此单独更改 `webListen`。

选择菜单 `8`，或运行：

```bash
sh /root/reality-site.sh sui-panel-off --sui-service s-ui.service
```

脚本发现当前 HTTP／HTTPS 原生入口，按第 10.2 节复用令牌，只有缺项才补问。此动作独立于证书申请，不要求先安装 acme.sh。脚本保存原 `webListen`，只提交 `{"webListen":"127.0.0.1"}`，请求一次官方应用重建，并等待 `ss` 确认 Web socket 已收回到本机。重建过程中 Web/Sub/核心可能短暂中断，配置和订阅监听保持原值。

重复关闭不会把第一次保存的原值覆盖为回环地址。状态位于 `/var/lib/reality-site/s-ui-panel.json`，不包含令牌。若关闭后手动启用了 HTTPS，恢复时优先读取当前数据库中的新协议；需要显式覆盖时使用 `--sui-url` 指定真实原生 HTTPS 入口。

恢复时选择菜单 `9`，或运行：

```bash
sh /root/reality-site.sh sui-panel-on --sui-service s-ui.service
```

脚本发现当前可用的本机入口，并按第 10.2 节复用同实例令牌；已知的协议、端口和路径不重复输入。显式 `--sui-url`、`--sui-connect` 可覆盖入口，`--sui-token-file` 可指定令牌来源，`--sui-new-token` 可强制重新隐藏输入。恢复精确写回原监听，包括空字符串、IPv4 或 IPv6 地址，不统一改成 `0.0.0.0`。没有本脚本保存的原监听记录时会停止，不猜测恢复目标。

正常开关不停止整个 S-UI 服务、不改变 Web 端口/路径/证书，不修改 `subListen/subPort`、核心或防火墙，也不拦截 FRP、EasyTier、SSH 等业务。`127.0.0.1` 只收回 S-UI 直接公网监听；已有 Nginx/FRP/DNAT 面板映射仍能转发到本机，需按这些映射自身配置处理。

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
6. 确认有足够有效期的完整 API 令牌。已保存且可复用的令牌无需重建；缺少时按第 10.2 节在 **管理员 → 令牌** 创建并立即保存完整值。

如果当前 `expiry=0`、已过期或与输入边界不一致，首次安装会拒绝。所选用户的原生 `autoReset/delayStart` 会在安装确认后关闭，避免固定天数重置或首次连接延期与自然月任务冲突；其他用户保持原值。

### 11.2 选择菜单 10，逐项配置

运行 `reality-site` 或 `sh /root/reality-site.sh`，选择 `10`：

```text
1. 配置/更新计划
2. 查看日期、账本与 timer
3. 停用自动任务
4. 人工确认未决请求
0. 返回上一层
```

每次选择 `1` 都会重新读取当前用户库存和所选用户的完整对象。首次安装，或用户选择、实际到期需要重新核对时，按以下步骤操作；已有用户和日期仍符合原自然月计划时，保留原始账单日号及历史首次边界，直接展示当前用户和计划预览。

1. 确认脚本发现的 S-UI systemd 服务。多个实例时明确指定 `--sui-service`。
2. 核对自动发现的完整原生面板 URL，例如 `https://files.example.com:2095/8888/`。已有真实域名、端口、路径和协议不重复询问，只补缺项；实际连接 IP 按当前监听自动选择。
3. 按第 10.2 节优先使用显式文件、环境变量或同实例月度令牌文件；没有可复用来源时才隐藏输入完整 API 令牌。
4. 从本次实时列表中选择用户 ID；多个 ID 用逗号分隔，例如 `1,2`。回车全选本轮仍存在的所有用户，包括新增用户；手工输入可选子集，已删除的旧 ID 不会被补回。没有可选用户或输入了不存在的 ID 时停止，不使用旧用户缓存。
5. 输入 IANA 时区，首次默认 `Asia/Shanghai`，已有计划沿用其账单时区。不能依赖 VPS 默认时区猜账单日。
6. 在“本期账单/重置时间”中输入当前共同的已付截至日，例如 `2026-12-20T00:00:00`；所有所选用户当前到期一致时，以这个实时值作为默认值。它必须等于这些用户当前的到期时间，不能填写旧计划中已经不匹配的日期。
7. 输入原始账单日号，例如 `20`。29、30、31 遇短月取月底，之后恢复原日号，不累计固定 30 天。
8. 选择是否在重置后重新启用所选停用用户：输入 `y` 会包括手动停用账号，推荐仅用于自己管理的用户；输入 `n` 或回车保留禁用状态。不要误选不希望自动恢复的账号。命令行的 `--sui-reenable yes/no` 参数保持兼容。
9. 核对用户、当前有效期、首次边界、下期边界、时区、重新启用策略和 timer 状态。
10. 核对最终计划，输入 `y` 才保存并安装；明确使用 `--sui-new-plan` 时同样使用 `y/n` 确认。输入 `n` 或回车取消，不安排未核验旧计划的补查。

若入站没有显式 **Addrs**，S-UI 原生恢复用户可能使用请求的 HTTP Host 重建节点链接，因此 URL 必须保留现有节点真实公网服务器域名/IP，不能填 `127.0.0.1`。面板域名与节点服务器不同的情况，先将入站 Addrs 明确设为已有节点服务器，再建立计划。脚本会在任何用户 POST 前检查 Host/Addrs 与现有链接是否一致。

当前 API 的 HTTPS 使用自签名 CA 时追加 `--sui-ca-file /root/old-ca.pem`。月度无人值守任务不接受 `--sui-api-insecure`；IPv6 通配监听自动连接 `::1`，需要明确覆盖时可使用 `--sui-connect ::1`。

相同操作也可显式提供参数；`--sui-url`、`--sui-connect` 是自动发现的覆盖选项，不必每次附带，令牌仍按第 10.2 节的顺序选择：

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

提供全部参数也仍需要最终 `y/n` 确认，回车按 `n`；不存在跳过核对的 `--yes`。确认期间还会重读当前到期和原生重置开关；到期发生变化，或开关与未决请求冲突时停止，不发送旧候选。确认并成功安装/更新月度计划后，所用令牌保存到 `/etc/reality-site/s-ui-monthly.token`，root 所有、权限 `0600`；JSON、回执、单元和日志只保存令牌文件路径。后续 S-UI 菜单在配置与回执同实例核验通过后可复用该文件。root 私有安装备份包含所选完整用户对象和旧令牌文件，可能含协议凭据，不应公开。

### 11.3 查看、更新令牌和更换计划

```bash
# 显示保存的计划/账本和 timer，再只读核对当前 S-UI 用户及到期。
reality-site sui-monthly-status

# 重新读取连接、用户库存和当前到期；核对后保留完整账本同步计划。
reality-site sui-monthly-setup

# 令牌更换或到期后重新隐藏输入；同样核对当前用户和账期，保留账本。
sh /root/reality-site.sh sui-monthly-setup --sui-new-token

# 需要明确覆盖原生面板入口时使用。
reality-site sui-monthly-setup \
  --sui-url https://files.example.com:2095/8888/
```

`sui-monthly-status` 先标明已保存的日期与账本摘要，显示 timer，再发现当前原生 API 端口和根路径，通过本机只读 API 列出实时库存、仍存在的所选用户及当前到期，提示用户缺失、日期漂移或 API 入口差异。这个动作不让你重新选择用户，不保存计划、Token 或账本，不发送用户 POST，也不安排补查。API 无法读取时明确报错，已经显示的历史摘要仍只是保存记录，不能当成实时状态。独立月度助手自身的 `--status` 参数只读历史账本，不调用 API；主菜单 `10 → 2` 包含上述实时核对。

再次执行会重新列出实时用户，并读取当前到期、额度、名称及原生重置开关。用户范围和实际日期仍符合原计划时，保留原日号、时区和历史首次边界；例如原账单日为 31，二月到期为 28 或 29 不会被当成新账单日。换了用户，或实际到期日号、时刻偏离原计划时，按本次所选用户共同的当前到期审核同步候选，不能把旧计划日期重新覆盖回面板。这种同步无需先加 `--sui-new-plan`；最终输入 `y` 才保存，配置安装本身不清量、不延期。

可复用的同实例令牌不会重复询问。API 拒绝已保存令牌或需要更换时，用 `--sui-new-token` 重新隐藏输入，不与 `--sui-token-file` 混用；它不跳过用户和账期核对，也不等于 `--sui-new-plan`。

需要明确更换计划时运行下面的命令；可以交互输入新的用户和日历，也可以附带对应参数，最后要求 `y/n` 确认，回车取消：

```bash
reality-site sui-monthly-setup --sui-new-plan
```

正常同步和明确更换计划都保留完整账本：已完成请求的周期与目标到期原样保留；移出计划的用户历史归档，重新选回同一 ID 时沿用历史；每位用户已处理的自然月记录继续约束后续清量，改变日号或时区不能使同月再次清零。旧配置和完整账本另存 root 私有备份，不初始化空账本。

存在 `pending/uncertain/committed_unconfirmed` 等未决记录时，只允许更新同实例连接和凭据；改变用户、日历或重新启用策略会停止，明确更换计划也不能绕过。原生 `autoReset/delayStart` 与未决请求冲突时同样停止；无冲突时，审核确认后仅关闭所选用户的这些开关。

首次安装的边界必须仍在未来；已有计划同步允许核对已到的本期边界，但必须采用所选用户当前实际到期。只有本次核验、确认和保存成功，且 timer 仍启用，才在释放锁后安排一次补查，可能处理最近已到账期；已完成月份和未决请求不会重复清量。API 失败或用户取消不安排未核验旧计划的补查，首次未来边界只跳过。更新连接、令牌或计划均保留 timer 的原启停状态，确认期间新停用的 timer 也保持停用。

### 11.4 调度、停用和恢复

timer 使用带指定时区的 `OnCalendar`，另有开机 2 分钟补查和 `Persistent=true`，没有每分钟启动 Python 的轮询。29/30 补二月末，31 使用每月最后一天。账本记录每个用户已经完成或未决的账期，重启或跨过多个账期时只补最近周期一次。

每次执行先取得共享 flock，timer 最多等待 30 秒；等待期间配置发生变化时，拿锁后重读配置和令牌。安装或面板监听动作释放锁后，只有允许调度、当前 timer 仍启用且配置/账本/回执一致，才安排一次非阻塞补查。它不停止或重启正在执行 API 请求的 oneshot。

路由和面板操作不显示账单补查提示；账单菜单保留相关提示。共享锁释放后的补查照常继续，计划、timer 和完整账本的处理规则保持原值。

月度配置已经一致时，确认后仍会重新核对实际到期和原生开关，再在释放锁后为原已启用 timer 安排一次受账本守卫保护的补查；不重写计划、令牌、账本或单元，也不创建重复备份。确认期间发生日期或开关变化时停止，未核验、取消及原停用计划不调度这次补查。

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

停用时已有请求可继续完成，不强制终止它。面板监听动作、令牌更新和明确更换计划不会自动恢复原已停用 timer。

### 11.5 文件与失败处理

| 路径 | 用途 |
| --- | --- |
| `/etc/reality-site/s-ui-monthly.json` | 服务、API 入口、所选 ID、时区、账单边界 |
| `/etc/reality-site/s-ui-monthly.token` | 独立 root/0600 完整令牌 |
| `/var/lib/reality-site/s-ui-monthly-state.json` | 原子保存的完成/未决账本 |
| `/var/lib/reality-site/s-ui-monthly-setup.json` | 实例与数据库位置等安装回执 |
| `/run/lock/reality-site-s-ui-monthly.lock` | 与面板监听动作共用的 flock |
| `/usr/local/lib/reality-site/sui-monthly-reset.py` | 安装时从单文件解出的助手 |
| `/etc/systemd/system/reality-site-s-ui-monthly.service` | 一次性执行单元 |
| `/etc/systemd/system/reality-site-s-ui-monthly.timer` | 自然月与开机补查调度 |

清零请求先持久化意图，再调用单元素 `clients/editbulk`，并读取完整用户核验。响应丢失或中途崩溃时只回读账本与服务端，不再次发送同一清零；数据库已提交但核心应用未证实的请求保持未决。缺失、空 `{}`、不匹配或损坏账本均停止 API 操作，不能删除账本让脚本“从头再来”。

成功的原生 API 响应中 `clients:null` 按空结果处理，表示该查询没有用户；旧 ID 已删除时要求按实时库存重新选择。API 失败、缺少必要字段或未知响应结构不会被当成空库存，也不会用旧缓存补出用户回写。

旧定时任务发现当前 `expiry` 不再符合原账单日号、时刻或时区时，记录 `schedule_drift` 并拒绝清量和延期。先在 S-UI 核对当前到期，再进入 `12 → 1` 同步实际计划；不要修改面板日期去迎合旧文件，也不要删除历史账本。正常自然月延期及短月月底不属于这种漂移。

未决请求先在 S-UI 与实际节点核实流量已归零、有效期已延至目标边界，并确认核心生效，再使用菜单 `10 → 4` 人工确认。仅状态证据充分的请求允许记录完成；没有提交证据时不得猜测。参数形式如下：

```bash
# ID 换成已经实际核验的未决用户；本命令只确认，不重新清零。
reality-site sui-monthly-acknowledge \
  --sui-ack-client 1 \
  --sui-confirm-core-applied
```

安装失败只按当前完整用户模型恢复原生开关，保留同期流量和有效期，不整库还原。面板监听动作与月度助手共用锁，成功后同步本机入口与计划指纹，保留完成/未决记录和原 CA、公网 Host。手动变更证书或 API 入口后，通过菜单 `10 → 1` 更新连接配置。S-UI 已恢复但月度元数据同步失败时尝试停用后续 timer，明确提示人工核查，附属调度失败不会触发覆盖管理员并发设置的整库恢复。

月度功能以 S-UI `v1.6.10` 原生 API 和用户保存行为为基线。1.3.0 时的 74 项助手测试与 22 项安装器/接线测试覆盖账单、重复执行、未知提交、Host/Addrs 竞争、Token、暂停计划、证书入口同步和锁外补查；当时本机 Windows 的月度检查为 86 项通过、10 项跳过。这些是历史验证结果，不代表 1.6.2 新增行为的测试总数。跳过项需要 Linux root 的真实 flock/私有权限、创建软链接权限或 `systemd-analyze`。真实 Linux 日历解析与 root 文件检查由 CI 执行。测试没有连接或修改实际 VPS 的 S-UI 用户。

## 12. S-UI：中国域名和中国 IP 拒绝

菜单 `4` 为选定的代理入站配置回国流量拒绝，要求 S-UI 实际内置 sing-box 为 `1.14.0` 或更新的稳定版本，以使用原生 `http_client/initial_path` 规则集功能。脚本读取实际 `coreVersion`，旧核心或无法识别的版本停止操作，不自动安装或升级 S-UI。

它在现有核心配置中添加所需规则，保留已有 DNS 策略、出站、其他路由及用户信息；不调整账号额度、有效期、订阅或监听端口。只有 DNS 的服务器、规则和默认服务器均为空时，才补充本功能管理的本地 DNS 服务器；已有自定义 DNS 策略却没有服务器时停止，先在 S-UI 完善解析器。

### 12.1 交互配置与命令入口

已有完整有效令牌时按第 10.2 节复用；缺少时再创建。执行 `sh /root/reality-site.sh`，选择菜单 `4`：

1. 核对 S-UI systemd 实例及自动发现的原生面板 URL，只补缺少的域名、端口、路径、协议或本机连接 IP。API 实际连接本机，令牌按第 10.2 节的顺序选择；已有同实例月度令牌文件时自动复用，需要更换时使用 `--sui-new-token`。
2. 在本次列出的已启用代理入站中，入站序号提示直接回车即选择全部；输入序号可选子集。再次配置时回车仍全选当前列表，旧计划的选择范围不改变这一默认值；禁用入站和其他类型不选。
3. 选择一个已有的 `direct` 出站 tag，供连通性检测例外及核心规则集下载使用。核对默认检测域名，按需输入额外的精确主机名。
4. 脚本查找与 S-UI `coreVersion` 一致的 sing-box 检查器。没有匹配的现有程序时，临时下载官方同版本发行资产，验证 GitHub 提供的 SHA-256 digest；不安装或替换系统核心。也可用 `--sui-route-checker` 指定同版本程序的绝对路径。
5. 下载、反编译校验中国规则集，并检查新增规则片段。任何检查失败都不提交配置。核对显示的入站、检测例外、规则顺序、DNS 补充及原规则保留情况，输入 `y` 才提交，输入 `n` 或回车取消；其他确认词报错并返回菜单。
6. 保存后持续只读核验配置和核心状态。配置连续两次匹配候选，并观察到核心 uptime 重置或停止后重新运行，才确认本次配置已应用。重建可能短暂中断代理连接；完成后用真实客户端检查连通性检测、境外访问和中国目标拒绝。

也可使用明确的命令入口，下面的 tag 必须替换成自己面板中已有的值；`--sui-url` 可省略以自动发现：

```bash
sh /root/reality-site.sh sui-route \
  --sui-url https://files.example.com:2095/8888/ \
  --sui-inbound-tags vless-reality,tuic \
  --sui-probe-outbound direct
```

`--sui-inbound-tags` 用逗号分隔多个入站 tag；`--sui-probe-domains` 用逗号分隔额外的精确检测域名。多实例时追加 `--sui-service`；IPv6 通配监听自动连接 `::1`，也可用 `--sui-connect` 显式指定实际本机 IP。显式动作执行一次后结束，需持续菜单时不传动作名称。

### 12.2 规则顺序与检测例外

域名规则与 IP 规则同时使用，新增规则只针对所选入站。规则顺序为：

```text
精确连通性检测域名放行（端口 80/443，使用所选 direct 出站）
所选代理入站的域名嗅探
中国域名拒绝
目标域名解析
中国 IP 拒绝
原有路由规则
```

默认检测主机名为：

```text
www.gstatic.com
connectivitycheck.gstatic.com
connectivitycheck.android.com
cp.cloudflare.com
www.google.com
www.cloudflare.com
```

例外按精确主机名和端口匹配，不放行整个 `google.com` 或 `cloudflare.com` 后缀，也不能只限定某个 `generate_204` URL 路径。例外位于嗅探前：客户端已经提供目标域名时可以匹配；客户端只提供 IP、随后才由嗅探取得域名时，不会返回前面的例外规则重新匹配，仍继续执行后面的域名与 IP 规则。

中国域名与 IP 数据来自 SagerNet 的 sing-box 二进制规则集：

```text
https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs
https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs
```

首次配置要求 VPS 能访问这些地址。校验后的规则种子保存在 `/usr/local/share/reality-site/rule-sets/`，用于核心首次加载；规则数据允许服务读取，仅 root 可写，私有配置与备份权限不放宽。核心后续按 `1d` 间隔、通过所选 `direct` 出站更新远程规则集。

中国 IP 规则同时覆盖 IPv4 和 IPv6。域名解析同时返回境外地址和中国地址时，中国 IP 匹配可能拒绝整次请求，需要结合实际解析结果核对。新增规则的检查与 SRS 校验不等同于验证 S-UI 完整生成配置，也不能代替真实客户端和实际核心日志验收。SSH、FRP、EasyTier 等独立服务及防火墙不由这项路由规则调整。

### 12.3 备份、未决状态与恢复边界

回执保存在 `/var/lib/reality-site/s-ui-route-guard.json`；原生数据库备份、原配置和候选配置保存在权限为 `0700` 的 root 私有备份目录。备份可能包含已有认证信息，按私有文件管理，不把内容粘贴到公开日志。

提交响应丢失时，脚本持续只读核验，不盲目重发。回读配置连续两次等于候选，并观察到核心 uptime 重置或停止后重新运行，才确认已应用；无法确认时记录 `pending` 并停止。再次选择菜单 `4` 会先核对未决操作：能确认则完成回执，仍无法确认且未明确观察到核心停机时保留未决状态，不自动再次保存配置。此时到 S-UI 核对实际配置、核心日志和真实客户端，再按实际情况人工处理。

重建观测使用本次开机的单调时钟，系统校时不会影响确认。VPS 若在未决期间重启，脚本不会把整机重启当成本次配置已应用，保留未决状态并要求人工核对。

若明确观察到候选配置下的核心停机，脚本只在当前配置仍等于本次候选时尝试恢复本次修改前的核心配置；不整库恢复，不改客户端、流量统计或有效期。局部恢复结果未确认时保留 `rollback-unconfirmed` 回执，不重复发送恢复请求。已有管理规则、回执与原配置不一致时先核对变更，不能删除回执后重新安装来跳过冲突检查。

S-UI `v1.6.10` 的配置 API 没有 `configStamp` 条件写入（CAS）。脚本保存前重新读取并比较配置、入站和出站，发现变更就停止；但仍无法消除读取（GET）与写入（POST）之间，其他管理员通过面板或 API 并发修改的时间窗口，旧 API 的局部回滚也有同样限制。操作期间避免其他管理员同时编辑配置；脚本的本机锁不能阻止外部请求。

### 12.4 取消回国屏蔽及 YouTube/Music 配置

选择菜单 `5` 或运行 `sh /root/reality-site.sh sui-route-remove`，会从当前 API 配置仅移除本脚本有回执证明归属的五条回国屏蔽规则。仍被其他规则、DNS 或 HTTP client 引用的规则集及 local DNS 保留；初始规则文件、私有备份和手工规则保留。核对候选后输入 `y` 才保存，回车取消。

菜单 `6` 配置媒体分流，子菜单 `1` 配置 YouTube、`2` 配置 YouTube Music、`0` 返回。YouTube 的列表包含本台 VPS 的 Direct 和现有代理出站，Music 使用无 `detour` 的 Direct。输入序号或 tag 选择，回车接受当前有效默认；只有一个候选时它就是默认。若要走澳门，请先在 S-UI 配好实际澳门出站，再选择它。首次配置建立两条规则，按提示选择出站，并可回车全选当前启用的代理入站。以后改单个应用时保留原入站范围和另一应用的实时出站。要改入站范围，可直接运行不带 `--sui-youtube-app` 的 `sui-youtube`。最后输入 `y` 才保存。

两条路由分别引用 `senshinya/singbox_ruleset` 的 `rule/YouTubeMusic/YouTubeMusic.srs` 和 `rule/YouTube/YouTube.srs`。Music 始终排在 YouTube 前面；另有一条 `sniff` 辅助规则。规则集由 sing-box 1.14+ 通过 Direct 从 GitHub 下载，并按天更新。Music 目前匹配 `music.youtube.com`，`googlevideo.com` 等按上游 YouTube 规则处理。规则按目标域名和 IP 匹配，两个 App 访问同一个目标时会走同一出站。已有拒绝、DNS 和中国屏蔽仍然优先；发现可能抢先匹配的前置路由会提示冲突。

```sh
sh /root/reality-site.sh sui-youtube \
  --sui-music-outbound direct --sui-youtube-outbound macau-node
# 只修改 YouTube 的澳门出站；Music 的现有出站保留。
sh /root/reality-site.sh sui-youtube --sui-youtube-app youtube \
  --sui-youtube-outbound macau-node
# 只修改 Music 的 Direct 出站；YouTube 的现有出站保留。
sh /root/reality-site.sh sui-youtube --sui-youtube-app music \
  --sui-music-outbound direct
sh /root/reality-site.sh sui-youtube-remove
```

再次进入菜单 `6` 并保存时，有归属回执的旧版内联规则会迁移到两套规则集，取消原来的独立媒体规则。菜单 `7` 或 `sui-youtube-remove` 取消整组，只移除有归属证明的规则，并保留仍被其他配置引用的规则集。回执独立保存在 `/var/lib/reality-site/s-ui-youtube.json`；与中国路由共用本机锁、单次请求和核心重建验证。有一项保存未决时，不提交另一项新路由。

## 13. 自动识别在用端口

部署菜单 `1/2/3` 自动读取端口状态；菜单 `22` 可单独查看 TCP/UDP、本机绑定地址、端口和所属进程。TCP 443 与 UDP 443 分开显示，IPv4、IPv6 和回环监听也分别辨认。

核对这些信息后再安排复用：普通 Nginx HTTPS 的 TCP 443 可按第 5 节自动迁移到回环后端；其他 TLS 服务先按自身配置迁移监听，再添加 SNI 映射。已有 SSH、FRP、EasyTier 和其他服务保持各自的端口。

内部 OpenList、网站 TLS、迁移后的原网站和 REALITY 后端应使用回环地址。若 REALITY 仍绑定公网地址，其访问可以绕过 Nginx 443；按第 4 节在 S-UI 改为本机监听。没有服务监听的普通端口与正在使用的业务端口不能混同，Docker/NAT 转发和动态端口还要按对应配置核对；此功能不自动关闭用途未知的端口或重置防火墙。

## 14. 修改系统主机名

菜单 `19` 修改这台 VPS 的系统主机名，并为新名称保障本机解析。现有业务域名的 hosts 映射继续保留；主机名与网站、证书或 REALITY 的 SNI 可以使用不同名称，原业务域名继续用于已有服务。

交互操作：

1. 使用 root 执行 `sh /root/reality-site.sh`，选择 `19`。
2. 脚本显示当前静态主机名。输入计划使用的新名称，例如 `vps-example`；回车保留全部原状态并返回菜单，输入 `0` 取消。原静态主机名未设置时，回车也保留该状态，不会将瞬态名称写成静态名称。名称非法时会说明原因并重新询问。
3. 有效名称输入后，脚本检查 hosts 映射、保存备份，再立即修改静态和瞬态主机名，不另设确认问题。已有的 pretty 主机名保持原值；静态、瞬态名称和回环映射已满足目标时，直接提示已设置，不重复写入。
4. 核验通过后会显示新名称和备份目录，然后返回主菜单。现有 SSH 会话可继续使用，命令提示符中的新名称通常在重新登录后显示。

支持简短主机名或 FQDN，总长度为 1–64 个 ASCII 字符，每段最多 63 个字符；各段只使用字母、数字或横杠，横杠不能出现在段首或段尾。名称先验证为 ASCII，再统一为小写。只有交互输入会整理首尾空白；显式 `--hostname` 参数严格拒绝首尾空白和非 ASCII 字符。

`/etc/hosts` 中的旧主机名、业务域名、localhost、IPv6 条目和注释全部保留。新名称已有合法回环映射时沿用；没有映射时只追加 `127.0.1.1 新主机名`。新名称已有非回环地址或无法识别的地址时，脚本保留原文件并停止修改，应先核对该映射的用途。

也可通过单项命令运行：

```bash
# 不指定目标名称时，脚本交互询问。
sh /root/reality-site.sh hostname
# 已确定名称时，使用 --hostname 明确提供。
sh /root/reality-site.sh hostname --hostname vps-example
```

修改后查看当前静态、瞬态主机名及本机 NSS 解析：

```bash
# 查看静态和瞬态主机名，再检查新名称的本机回环解析。
hostnamectl --static
hostnamectl --transient
# 对当前主机名联合查询 IPv4 和 IPv6，输出本机实际解析的地址。
python3 -c 'import socket; print(sorted({r[4][0] for r in socket.getaddrinfo(socket.gethostname(), None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, flags=0)}))'
```

脚本使用 `hostnamectl --static --transient set-hostname` 修改名称，检查 `/etc/hostname` 已持久保存，并通过 `socket.getaddrinfo` 的 `AF_UNSPEC`、`flags=0` 联合查询 IPv4/IPv6，要求本机 NSS 解析结果为回环地址。修改前备份 `/etc/hostname` 和 `/etc/hosts` 到 `/var/lib/reality-site/backups/时间戳-hostname/`；写入或核验失败时恢复原静态和瞬态名称及文件，恢复未完成会报错并给出备份目录。

系统 DNS 解析器配置继续沿用；证书申请仍按第 3 节进行独立的域名与公网解析检查。

## 15. 设置上海时区

菜单 `20` 将主机系统时区设为 `Asia/Shanghai`，即 UTC+8；这是固定动作，不需要再交互选择城市或输入时区名称。

1. 使用 root 执行 `sh /root/reality-site.sh`，选择 `20`。
2. 脚本固定设置上海时区并核验结果，完成后显示当前时间和备份目录，返回主菜单；不再询问时区名称。

最小化系统缺少上海时区数据时，脚本先通过 `apt-get` 安装 Debian 原生 `tzdata`。修改前备份 `/etc/localtime` 和 `/etc/timezone` 到 `/var/lib/reality-site/backups/时间戳-timezone-shanghai/`，保留原符号链接或文件信息。已有 `/etc/timezone` 会同步写入 `Asia/Shanghai`；原来没有该文件时保持缺省。原生状态或文件核验失败时恢复原时区和备份文件，恢复未完成会报错并给出备份目录。

单项命令与只读检查：

```bash
# 一键设置主机的上海时区。
sh /root/reality-site.sh timezone-shanghai
# 查看系统实际使用的 IANA 时区和当前 UTC 偏移。
timedatectl show --property=Timezone --value
date '+%Y-%m-%d %H:%M:%S %Z %z'
```

系统时区应显示 `Asia/Shanghai`，当前时间的偏移应为 `+0800`。脚本使用 `timedatectl set-timezone`，不调用 `set-time`、`set-ntp` 或 `set-local-rtc`；系统 UTC 时钟、NTP 开关和 RTC 模式保持原设置。若原系统 `LocalRTC=yes`，systemd 会按原模式同步 RTC。

自然月计划中的 `--sui-timezone` 保持原值：例如原计划设置为 `UTC`，仍按该计划的 UTC 账单边界运行。若确实需要改变月度账单的时区，按第 11 节重新核对当前用户和到期、确认同步月度计划，菜单 `20` 不代替账单计划设置。

## 16. 家里联通与 VPS 的一键测绘调优

菜单 `15` 和独立命令 `network-tune` 配合 Win11 客户端测量家里联通宽带到当前 VPS 的真实链路。VPS 读取原生内核、TCP 算法、实际队列、缓冲、物理内存、Swap 和内存压力；电脑执行真实的 ICMP、TCP、UDP 测试，把已认证的结果交回 VPS 计算候选并复测。各项结果按 IPv4/IPv6、方向和流数分别记录。

这项独立功能不依赖网站、域名、证书或 S-UI API 令牌，不进入自然月任务的锁。它使用本轮临时控制端口和测速端口；既有 SSH、FRP、EasyTier、Nginx 和代理监听保持原用途。测试是实际网络流量，会计入 VPS 的厂商双向流量。仅作数量说明：1000 Mbps 持续 10 秒约传输 1.25 GB，完整流程有多个方向和多轮测试，总量以实际报告为准。

### 16.1 先在 Win11 准备程序与直连路径

1. 使用 Win11 amd64 电脑。确认 `D:\iperf3\iperf3.exe` 及原有 DLL 均在；本机已有的 Cygwin iperf3 必须保留 `cygwin1.dll` 等依赖，不能只移动一个 EXE。
2. 在 PowerShell 先检查现有 iperf3 能否启动：

```powershell
& 'D:\iperf3\iperf3.exe' --version
& 'D:\iperf3\iperf3.exe' --help
```

3. 下载固定的配套 Windows 程序并检查 SHA-256。程序来自独立的 `reality-site-v1.7.0` 发行版，不使用 OpenList Lite 的 `latest` 下载地址：

```powershell
$tuneClientPath = 'D:\iperf3\network-tune-client-win-amd64.exe'
Invoke-WebRequest -Uri 'https://github.com/bingbinghj/OpenList/releases/download/reality-site-v1.7.0/network-tune-client-win-amd64.exe' -OutFile $tuneClientPath
$tuneClientExpectedSha256 = '0072B3F80A9106EF2848689D576A3647AFCEBF07746D2170E58F8425DEFCCE16'
$tuneClientActualSha256 = (Get-FileHash -LiteralPath $tuneClientPath -Algorithm SHA256).Hash
if ($tuneClientActualSha256 -ne $tuneClientExpectedSha256) { throw '客户端 SHA-256 不一致，请停止运行并核对发行文件。' }
& $tuneClientPath --version
& $tuneClientPath --self-test
```

管理脚本版本为 `1.9.4`，继续兼容上述 `reality-site-v1.7.0` 发行资产；配套客户端自身版本为 `1.0.0`，两端使用测试协议 `1`。运行这个 EXE 不需要安装 Go 或 Python；它调用现有的 `ping.exe` 和 `iperf3.exe`。`--self-test` 核对解析及认证测试向量，不发送测速流量，不代表已经测到 VPS。

4. 将这台 VPS 的 IPv4、IPv6 和本轮 TCP/UDP 测试流量设为爱快直连联通，核对旁路由、透明代理、VPN 和 TUN 的实际转发规则。停止其他大流量传输，避免把自己的下载、视频或更新造成的排队当成空载 RTT。
5. 电脑上的 V2Ray 若启用了 TUN，先关闭该 TUN，或明确核对这台 VPS 的实际路由已经绕过。客户端会读取每个控制端点对应的 Windows 路由；疑似 TUN/VPN 或无法确认的接口会停止加入。它不修改 Windows 路由、网卡、DNS 或系统代理设置。

以下只读命令可辅助检查；将示例地址换成本轮 VPS 的真实公网 IP，仅 IPv6 的 VPS 只需检查 IPv6：

```powershell
Find-NetRoute -RemoteIPAddress '203.0.113.10'
Find-NetRoute -RemoteIPAddress '2001:db8::10'
Get-NetAdapter | Select-Object Name, InterfaceDescription, Status
netsh interface tcp show global
```

Windows 路由检查只能说明电脑选用了哪个接口和下一跳；爱快、旁路由内部是否再次做透明转发，需要同时核对路由器配置。控制请求不采用系统 HTTP 代理，原生 iperf3 仍按操作系统的实际路由发送。`--confirm-direct` 表示你已自行核实直连，不会替你建立绕过规则，不能把经代理的测试变成物理链路测量。

### 16.2 在 VPS 启动本轮测试

先按第 2 节更新 `reality-site.sh`，使用 root 运行：

```sh
sh /root/reality-site.sh --version
sh /root/reality-site.sh
```

1. 确认脚本版本为 `1.9.4`，主菜单输入 **`15`**。
2. 按提示核对 VPS 带宽、家里下行、家里上行及同时使用的设备数，单位为 Mbps；下行和上行分别填写。首次参考值为 `1000 / 1000 / 200 / 10`，本机和可信旧报告能提供默认值时也必须核对，回车表示采用显示值。
3. BageDe 的 VPS 带宽为 1000 Mbps；Debee 为 2000 Mbps。联通宽带按下行 1000 Mbps、上行 200 Mbps 填写，设备数按最多 10 台。Debee 的 2000 Mbps 不会把家里的 1000 Mbps 下行变成 2000 Mbps。
4. 核对脚本选出的本机公网地址。多个地址时明确选择属于这台 VPS、可直连的地址；显式地址参数也必须是本机实际拥有的公网 IP。IPv6 单栈只建立 IPv6 测试入口，不需要虚构 IPv4 或借 NAT64 充当 IPv4 实测。
5. 脚本准备原生测速依赖和本轮临时进程，显示控制入口的公网 IP、临时端口与一次性连接码；每项 iperf 测试会另显示对应 IP 和临时端口，供连通性排错。算法比较需要可用 C 编译器来构建本工具的临时 socket hook；无法验证的算法不计为成功比较。
6. 保持 SSH 窗口和本轮脚本运行，将连接码完整复制到准备好的 Windows 程序。默认等客户端加入 300 秒；超时后重新启动测试，旧码不能用于新一轮。

也可直接给出容量参数，避免依赖旧默认。普通运行会在完成测绘后进入有回滚保护的候选复测：

```sh
# BageDe：VPS 1000 Mbps，联通下行 1000 Mbps、上行 200 Mbps，最多 10 台。
sh /root/reality-site.sh network-tune \
  --tune-vps-mbps 1000 --tune-down-mbps 1000 --tune-up-mbps 200 --tune-devices 10

# Debee：VPS 2000 Mbps，家庭宽带输入仍按实际值；仅 IPv6 时自动测 IPv6。
sh /root/reality-site.sh network-tune \
  --tune-vps-mbps 2000 --tune-down-mbps 1000 --tune-up-mbps 200 --tune-devices 10
```

如本轮只要测绘、算法对比与预算报告，使用：

```sh
sh /root/reality-site.sh network-tune \
  --tune-vps-mbps 1000 --tune-down-mbps 1000 --tune-up-mbps 200 --tune-devices 10 \
  --tune-dry-run
```

`--tune-dry-run` 只执行基线、临时测试 socket 的算法对比和报告计算，不临时写全机 sysctl、不持久化网络参数、不新增 Swap。菜单 `15` 的普通模式会进行后续候选复测；参考方案是否启用及本次预算均在报告中记录。

直接执行 `network-tune` 时，入口仅在缺少 Python 3 时安装 `python3`；测绘模块再核查并安装缺少的 Debian 原生 `iperf3`、`iproute2`、`procps`、`util-linux`。需要算法比较且没有 C 编译器时，再安装 `gcc` 和 `libc6-dev`。从无参数主菜单进入 `15` 时，入口仍沿用普通管理功能的依赖检查，缺失时安装 `python3`、`curl`、`openssl`、`ca-certificates`、`iproute2`，随后执行相同的测速依赖核查。

这些已安装软件包及原生 APT 日志保留。当前内核尚未注册 BBR、系统提供 `modprobe` 时，会尝试 `modprobe tcp_bbr` 加载内核自带模块；加载结果写入基线，不因此升级内核或强制更换默认算法，测试结束后不卸载该原生模块。上述准备步骤也适用于 dry-run，临时清理只针对本轮创建的测试资源。

### 16.3 在 Win11 粘贴连接码并完成测试

在已有 PowerShell 窗口运行，或双击同一个 EXE：

```powershell
& 'D:\iperf3\network-tune-client-win-amd64.exe' --iperf 'D:\iperf3\iperf3.exe'
```

1. 确认程序显示的 iperf3 版本和文件能正常启动。
2. 出现 **“粘贴 VPS 显示的一次性会话代码，然后按回车（输入不回显）”** 时，粘贴 SSH 终端本轮输出的完整连接码，按回车。粘贴后看不到文字是隐藏输入的正常行为。
3. 核对显示的目的 IP、Windows 接口和下一跳。加入后程序显示每项测试的阶段、地址家族、协议、方向、流数及真实结果。
4. 两边保持运行，等待 VPS 完成预算、候选复测、是否保留参数的判断和清理。相同测试 ID 被重发时客户端只重报缓存结果，不重新发送一轮测试流量；VPS 等待完成摘要发送后进行清理，等待最多 15 秒后也会结束临时监听。
5. 完成后客户端在当前工作目录保存 `network-tune-report-YYYYMMDD-HHMMSS.json`，显示报告路径并等待回车退出。VPS 端操作结束后回到主菜单，主菜单输入 `0` 才退出。

客户端寻找 iperf3 的顺序是：EXE 所在目录 → `PATH` → `D:\iperf3\iperf3.exe`；显式 `--iperf` 优先。将配套程序放在原 `D:\iperf3` 中，可直接复用原 DLL。

连接码含本轮随机 HMAC 密钥，最多有效 45 分钟，只允许一个已认证客户端。控制请求和响应都使用 HMAC-SHA256 与独立 nonce；密钥不作为 URL、HTTP Bearer/header 或日志发送，客户端验签后才采用任务和服务器时间。控制指标经临时 HTTP 传输，HMAC 提供认证和完整性，不提供指标内容的加密；本次使用的不是 S-UI API 令牌。

确已自行核实直连，但 Windows 无法识别所选接口时，可明确运行：

```powershell
& 'D:\iperf3\network-tune-client-win-amd64.exe' --iperf 'D:\iperf3\iperf3.exe' --confirm-direct
```

需要指定本地报告文件或不等待回车时，使用 `--report` 和 `--no-pause`。`--session-file` 只读取连接码文件，不接受密钥命令行参数；该文件含临时密钥，测试后清理自己保存的文件。默认隐藏粘贴不创建连接码文件。需要中止时按 **Ctrl+C**，等待两端显示取消与清理结果。

### 16.4 读懂 IPv4、IPv6、TCP、UDP 和算法结果

| 项目 | 测量含义 |
| --- | --- |
| ICMP | 每个地址家族分别测两种载荷，保存收到的 RTT 样本、平均/P95 与丢包；无回包不伪造 RTT。 |
| TCP download | VPS → 家里，Windows 使用 `-R` 接收，分别测单流和四流。 |
| TCP upload | 家里 → VPS，Windows 普通发送，分别测单流和四流。 |
| UDP download/upload | 每个家族、两个方向分级发送，固定 1200 字节载荷，记录接收速率、丢包率和 jitter。 |
| BBR/CUBIC | 仅本工具的 Linux 测试 socket 使用显式算法，核对实际生效结果；不会给 Windows 的 iperf3 传 Linux `-C`。 |

双栈 VPS 分开测试 IPv4 和 IPv6，不混合不同链路的 RTT。仅 IPv6 的 VPS 只测 IPv6；VPS 有公网 IPv6、Windows 却没有可直连 IPv6 时，记录缺测并停止全机候选和 Swap 决策，不能把没测到的家族当成通过。

TCP 使用接收端实际交付吞吐作为主要比较数据；四流总吞吐不能掩盖单流退化。TCP `Retr` 是重传段计数，不能直接换算成 IP 丢包百分比。正常基线与复测不使用 `-w` 强制 socket 缓冲，以便检查系统原生自动调节的效果。

iperf3 的 UDP 数据测试仍需要 TCP 控制连接；失败时先区分控制端口不通、UDP 数据丢失和统计不完整。Hysteria2/TUIC 使用应用层 QUIC 拥塞控制，Linux BBR 不自动修改这些应用的算法或 QUIC 窗口；原生 UDP 测试也不是这两个协议的实际节点验收。VLESS+REALITY 的 Linux TCP 发送端才使用这里的 TCP 拥塞控制。

### 16.5 BDP、socket RAM 与 Swap 分开计算

脚本按各家族的可信空载 RTT P95 和两个方向的额定瓶颈分别计算，Mbps 按十进制换算：

```text
下载上限_bps = min(VPS_Mbps, 家里下行_Mbps) × 1,000,000
上传上限_bps = min(VPS_Mbps, 家里上行_Mbps) × 1,000,000
各方向 BDP_bytes = 方向上限_bps × 该家族 RTT_P95_ms ÷ 8,000
```

下面只解释单位，不使用它替代本轮实测。若某家族 RTT 为 150 ms、下载上限 1000 Mbps、上传上限 200 Mbps：下载 BDP 为 `1,000,000,000 × 0.150 ÷ 8 = 18,750,000` 字节，约 17.88 MiB；上传 BDP 为 `200,000,000 × 0.150 ÷ 8 = 3,750,000` 字节，约 3.58 MiB。旧测绘中的 223/177 ms 不能作为更换路由、重置 VPS 后的新结果。

BDP 是在途数据量，不等于 Linux 通告窗口或 socket 记账大小。候选以较大的受测需求为起点，给 1.5 倍余量并向上按 MiB 对齐；上述下载示例得到约 26.82 MiB，向上为 27 MiB。随后再受物理 RAM、当前 `MemAvailable`、并发预算和内存压力约束，报告会同时展示 BDP、预算上限和实际候选。

每个 socket 的新窗口预算最多按 32 MiB、有效物理 RAM 的 1/16，以及可用池除以 `设备数 × 2` 计算；可用池不超过 60% RAM，并从当前 `MemAvailable` 留出至少 64 MiB 或 20% RAM 的系统余量。设备数只是并发预算起点，实际连接数可能更多。现有 TCP 三元组的最小值、初始值保留；已有最大值更大时保留而不继续盲目放大，`tcp_mem` 继续使用内核原有页阈值。受 RAM 限制时，报告不能承诺填满套餐速率。

Swap 用于可交换的用户态内存，不能承担 TCP/UDP socket 的不可交换内核缓冲。脚本独立分析至少三份有效的内存压力样本、最低可用内存、memory PSI、已用/剩余 Swap 和磁盘余量；本轮没有补充依据时保留已有 Swap，不按小内存固定追加容量，也不把短时 iperf 结论当成长期代理业务足够。

有明确压力和缺口时才形成新增方案，计算目标最多 2 GiB；原有更大 Swap、交换分区、zram 或文件仍保留。文件系统、cgroup Swap 限制或磁盘余量不满足时停止创建。新的普通交换文件采用 root/0600，启动条目只追加本工具的记录，原 `fstab`、已有 Swap 和 `vm.swappiness` 保留。可用 `--tune-no-swap` 明确禁止新增 Swap。

### 16.6 候选复测、接受与回滚

基线与算法比较使用临时测试进程。普通调优模式在形成预算后才暂时写入明示的全机候选参数，这一阶段同机业务也会使用这些运行值；随后用相同家族、方向、流数、UDP 速率与 ICMP 载荷重新测量。队列仅观察，不自动替换现有 `mq`、整形或其他 qdisc。

| 判定 | 结果 |
| --- | --- |
| 各 TCP 分组吞吐比值的几何平均提升至少 8% | 具备接受的吞吐条件，还须满足以下保护条件。 |
| 任一 TCP 家族/方向/流数下降超过 10% | 拒绝并恢复候选。 |
| RTT P95 超过该家族基线最大 RTT P95 的 `1.2 倍 + 5 ms` | 拒绝并恢复候选。 |
| 同方向同速率 UDP 丢包增加超过 1 个百分点 | 拒绝并恢复候选。 |
| 缺少相同测试矩阵、任一失败、指标缺失或内存压力恶化 | 不持久化未证实的方案。 |

参考 `bbr.sh` 的部分缓冲值仅作为受本机 RAM 限制的备选候选，仍需完整复测；不复制其固定 `tcp_mem`、百万连接或无测量依据的超时配置。`--tune-no-fallback` 禁止该参考缓冲备选，含义与连接方式、IPv6 回退无关。剩余会话时间不足时不启动另一轮备用测试。

写入持久配置前重新读取本轮参数，发现其他管理员同期修改时停止覆盖。网络候选提交前的拒绝、取消、异常、心跳失效或父进程退出，由本轮事务与独立看门狗处理恢复；只恢复仍能确认属于本轮的值，外部变更会保留并报出待核对项。

网络提交与 Swap 分配是两个独立步骤。已通过复测并提交的网络参数，不因之后的 Swap 分配失败而撤销；报告分别记录网络是否已提交、Swap 是否成功及本轮异常。出现部分完成时，按各项状态核对，不能把整轮失败理解成已提交配置全部恢复。

清理只针对本轮进程和 `/run/reality-site/network-tune-*` 临时目录，保留原业务、已安装依赖、原生系统日志及本次报告。原生恢复尚未完成、看门狗仍承担恢复任务时，保留其临时账本目录并报告待核对状态，不能把仍需要恢复的文件删掉后声称已清理。

### 16.7 报告、配置与原生核验

| 内容 | 位置 |
| --- | --- |
| VPS 最新报告 | `/var/lib/reality-site/network-tune/latest.json` |
| VPS 每轮报告 | 同目录中的带时间文件名 JSON；以终端打印路径为准。 |
| 通过复测后的持久配置 | `/etc/sysctl.d/99-bbr-direct.conf` |
| 本轮临时资源 | `/run/reality-site/network-tune-*` |
| Windows 报告 | 当前目录的 `network-tune-report-YYYYMMDD-HHMMSS.json`，或 `--report` 指定路径。 |

VPS 报告是 root 私有文件，包含基线、分组指标、BDP、RAM/Swap 预算、候选判定、临时测试端口及回滚、清理的实际结果；清理结束后再次保存报告。Windows 报告包含工具版本、路由、结果和完成状态，不包含会话密钥、签名或会话 ID。只有报告说明候选已通过并持久化时，才把对应配置当成这台 VPS 的部署结果。测试失败、单栈缺测、dry-run 或候选不满足条件时，应看报告中的原因和原值保留情况；网络已提交后发生的独立 Swap 失败，按报告中的部分完成状态处理。

原生只读核验命令：

```sh
uname -r
sysctl net.ipv4.tcp_congestion_control net.ipv4.tcp_rmem net.ipv4.tcp_wmem
sysctl net.core.rmem_max net.core.wmem_max net.ipv4.tcp_moderate_rcvbuf
tc -j qdisc show
free -h
swapon --show
python3 -m json.tool /var/lib/reality-site/network-tune/latest.json
# 仅在报告标明已写入持久配置时检查这个文件。
cat /etc/sysctl.d/99-bbr-direct.conf
```

这些检查不重新发起测速。全局默认值与已经建立的业务 TCP socket 不一定相同，实际业务算法还需结合 `ss -ti`；保存的默认 qdisc 与当前接口队列也分别核对。新增网络功能的报告和验收必须针对本轮 VPS，前面章节的历史网站、内核或 S-UI 测试记录不能替代它。

### 16.8 独立参数速查

以下参数只用于 `network-tune`，主菜单参数也只在选择 `15` 后传入本动作，不影响其他菜单：

| 参数 | 用途 |
| --- | --- |
| `--tune-vps-mbps` | 本机 VPS 额定带宽上限。 |
| `--tune-down-mbps` / `--tune-up-mbps` | 家庭宽带下行/上行，单位 Mbps。 |
| `--tune-devices` | 预计同时使用设备数，参与 RAM 预算。 |
| `--tune-address4` / `--tune-address6` | 明确指定这台 VPS 实际拥有的公网地址。 |
| `--tune-seconds` | 单项 iperf 测试秒数，5–30，默认 10。 |
| `--tune-join-timeout` | 等客户端加入的秒数，30–900，默认 300。 |
| `--tune-dry-run` | 只测绘、算法比较和报告，不写全机参数或新增 Swap。 |
| `--tune-no-swap` | 禁止新增 Swap，保留已有容量。 |
| `--tune-skip-compare` | 跳过 BBR/CUBIC 对比，不把未比较算法当成胜出。 |
| `--tune-no-fallback` | 禁止参考脚本的备用缓冲候选。 |

Windows 客户端支持 `--iperf`、`--session-file`、`--report`、`--confirm-direct`、`--version`、`--help`、`--self-test`、`--no-pause`。客户端只接受有签名、类型明确的测试任务，固定生成原生命令参数，不执行 VPS 发送的任意 shell 字符串。

## 17. 开启解锁 DNS 或切换普通 DNS

菜单 `11` 开启解锁 DNS，菜单 `12` 切换普通 DNS。这两个动作都要求输入本次要使用的完整 DNS IP 列表，不自动把普通解析器混进解锁列表。关闭解锁是明确设置本轮普通 DNS；需要回到某次旧 DNS 配置时使用菜单 `24` 的 DNS 功能备份。

1. 选择 `11` 或 `12`，输入自己已经确认可用的 DNS IP，多个用逗号分隔。仅有 IPv6 的 VPS 使用实际可达的 IPv6 上游；不会把不可达的 IPv4 转成回环地址或猜测 NAT64 前缀。
2. 脚本读取当前 DNS 的真实来源及默认路由接口。支持可核验的 NetworkManager、Netplan 生成的 networkd、原生 networkd、独立 systemd-resolved，或确为静态来源的普通 `resolv.conf`。多接口或来源不明确时补充选择或停止，不能把生成链接直接覆盖为静态文件。
3. 默认只处理系统 DNS，已安装 S-UI 时也不检测面板、不索取令牌。明确添加 `--dns-sui` 才联动核心 DNS；这时选择现有 server tag，UDP/TCP 修改地址，DoH/DoT 输入新端点和 TLS 域名，保留原加密协议。
4. 脚本直接查询每个目标上游，核验 UDP/TCP 的 A/AAAA 查询。启用 `--dns-sui` 时另行校验核心候选。核对旧值和新值后输入 `y` 应用，回车取消。
5. 保存前核对实际来源、接口地址及路由，保存后读回配置和运行状态。Netplan 在临时根生成完整候选，出现非 DNS 变化时停止。默认仅备份系统 DNS；显式联动时两个组件共用一份操作历史并分别核验，未知结果保留未决记录。

也可明确指定普通 DNS；示例仅适用于这些上游从本机可达的情况：

```bash
sh /root/reality-site.sh dns-normal --dns-servers 1.1.1.1,2606:4700:4700::1111
# 仅有 IPv6 的 VPS 可以只选择 IPv6 上游。
sh /root/reality-site.sh dns-normal --dns-servers 2606:4700:4700::1111
```

`--dns-interface` 选择实际接口。添加 `--dns-sui` 后才可同时用 `--dns-sui-tags` 指定核心 DNS server tag。联动模式保留核心 DNS rules、final、strategy、detour、未选上游及用户和代理路由。系统 DNS 的调整不等于修改客户端 DNS。

DNS 回执为 `/var/lib/reality-site/dns-unlock.json`，显式联动的核心回执为 `/var/lib/reality-site/s-ui-dns-unlock.json`。普通 DNS 备份恢复不连接面板。旧复合备份先说明范围并要求确认，输入 `y` 才检查面板；无人值守恢复需要显式 `--dns-sui`。复合恢复要求同一实例和同类型端点。

## 18. GitHub 的 IPv6 访问

仅有 IPv6 的 Debian VPS 无法到达 GitHub API 或发布资产时，选择菜单 `13`。脚本使用 Danwin 的 GitHub TCP 透传 IPv6 入口，仅为 `api.github.com`、`github.com`、`release-assets.githubusercontent.com` 建立有限 hosts 映射；访问的 URL、TLS SNI 和证书校验仍是原 GitHub 域名。`raw.githubusercontent.com` 只验证，不加入映射。

`1.9.1` 会分别显示失败阶段、HTTP 状态、curl 状态和允许公开的 API 限额信息。API 返回 `HTTP 403`、剩余额度为 `0`，同时 TLS 校验结果为 `0`，说明证书验证已通过，此时应核对共享入口的 API 配额。只有主 API 入口返回 `HTTP 403/429` 且 TLS 校验为 `0`，或确属未收到 HTTP 回执的连接故障时，才为 `api.github.com` 获取动态 DNS64/NAT64 候选，最多验证六个不同地址。证书错误、主入口的无效发布 JSON、校验和下载或 raw 验证失败均不触发备用查询。其他 GitHub 域名保持原有限映射，全系统 DNS 保持不变。

候选只有通过原域名 TLS 和完整发布链路验证后才用于本功能；确认后的应用、验证和恢复固定使用已确认地址，失效时停止，不另换出口。缺少 `dig` 时另行询问是否安装 Debian 的 `dnsutils`，回车取消；安装后重新读取实际来源，再确认映射修改。所有候选失败时保留现有配置。详细来源与受控范围见 [GitHub IPv6 说明](GITHUB-IPV6-DESIGN.zh-CN.md)。

`1.9.2` 将 nat64.net 官方五个 DNS64 解析器、四个静态 NAT64 前缀和 Danwin 入口保存为有限候选目录。成功确认后，目录及解析缓存写入 `/var/lib/reality-site/github-ipv6-candidates.json`（`0600`）；API 地址缓存遵循实际 DNS TTL，最多五分钟。当前入口失败时先用有效缓存，成功即停止；无可用缓存才查询下一个解析器。同一已知网关的地址按组去重并记录有限冷却状态，不把多个解析器误认为独立 API 额度。只验证需要尝试的入口，最终选中的地址仍须通过完整 TLS 链路。它不在后台自动改 hosts；安装后入口失效时重新运行菜单 `13`。取消菜单恢复有限 hosts 映射，保留不再影响系统解析的候选元数据。

`1.9.3` 在已有映射有效、候选文件缺失或目录较旧时也提供单独的 `y/n` 确认：只备份并补齐完整候选目录，不重写 hosts、Cloud-init 模板和取消回执，不遍历尚未需要的入口。旧缓存保留原到期时间；目录完整时不写文件或创建备份。菜单 `24` 下的 GitHub IPv6 历史同时包含映射备份和候选目录备份，恢复范围按类型显示；目录备份只恢复固定候选文件，保留原 TTL，不联网验证，原来没有文件时恢复为不存在。取消、预检失败和确认期间的来源冲突不写目录、不创建本次备份；提交后的故障按实际回撤或未决状态记录。

候选文件保存两个来源公布的完整目录：13 个 DNS64 IPv6 地址、6 家服务商的网关和解析信息（含 ZTVI 公布的主机名），以及 Danwin 的 8 个 IPv6 入口和别名。Google/Cloudflare 等 DNS64-only 项需要自有 NAT64 网关；仅入目录的服务不会自动参与查询。菜单 `13` 按需尝试已接入的候选，只将验证通过的结果写入 hosts。普通 GitHub 请求遇到 HTTP 403 时不会自己换地址，可重跑菜单 `13`。

1. 脚本先核对实际 hosts 查询顺序及 Cloud-init 来源，再用 IPv6、直连和系统 CA 验证官方 S-UI 的最新发布 API、SHA256SUMS 下载重定向链及 raw 安装脚本。预检不下载或执行 S-UI 完整安装包，也不使用 `-k`。
2. 核对三个域名的候选映射，输入 `y` 执行，回车取消；不需要 S-UI API 令牌。
3. 系统 hosts 为静态来源时修改 `/etc/hosts`；Cloud-init 的有效 `manage_etc_hosts: true` 使用 Debian 模板时，同时修改权威模板和当前 hosts。未知模板、复杂来源、链接或来源竞争会停止。共享行上的其他别名、主机名、Cloud-init 占位和注释保留。
4. 写入后不再使用临时 `--resolve`，通过系统实际 NSS 重测同一 HTTPS 链路，核对来源与回执后才报告完成。

菜单 `14` 取消，仅恢复三个域名在上次开启前的有限映射关系，不覆盖旧整份 hosts。开启后若手工改了它们的映射，取消会停止并保留新内容；再次开启并确认，会以实时映射建立新的取消基线。明确命令如下：

```bash
sh /root/reality-site.sh github-ipv6-enable
sh /root/reality-site.sh github-ipv6-disable
```

回执为 `/var/lib/reality-site/github-ipv6.json`，权限 `0600`。这项功能不增加通用 IPv4 出网，不更换普通 DNS 或解锁 DNS，不关闭 WARP，不改变路由、MTU、系统主机名或 S-UI 用户；需要通用 IPv4 出网时另行测量可达的 NAT64/WARP 等方案。

## 19. 按功能保留五份备份与有限恢复

菜单 `24` 提供“选择功能 → 选择该功能的一份备份 → 展示实时候选 → `y/n` 确认”。各层输入 `0` 返回上一层，主菜单输入 `0` 才退出；空的单选输入不默认选择第一份。菜单显示时间、状态和候选摘要，不输出数据库、密钥或 API 令牌正文。

| 主菜单 | 功能历史 |
| --- | --- |
| 1 / 2 / 3 | 伪装站 / 证书 / Nginx，分别保存 |
| 4 / 5 | 回国屏蔽开启及取消，共享 `sui-cn-route` |
| 6 / 7 | YouTube/Music 配置及整组取消，共享 `sui-youtube` |
| 8 / 9 | 公网面板关闭及恢复，共享 `sui-panel` |
| 10 | 自然月计划 `sui-monthly` |
| 11 / 12 | 解锁及普通 DNS，共享 `dns` |
| 13 / 14 | GitHub IPv6 开启及取消，共享 `github-ipv6` |
| 15 | 网络调优与 Swap，共享 `network-tune` |
| 17 / 18 | 内核升级及旧内核清理，分别保存 |
| 19 / 20 | 主机名及上海时区，分别保存 |
| 21 | 附加 IPv6 分配，独立 `ipv6-address` |

菜单 `16/22/23` 是只读检查，没有修改前备份。新历史位于 `/var/lib/reality-site/backup-history/<feature>/`，目录 `0700`、文件 `0600`。每个功能按单调顺序保留最新五份普通终态记录；未决请求、当前回执引用、正在恢复的源记录另行保护，可能暂时超过五份。创建未决记录时不删除旧历史，核验完成后才轮换。

一次菜单动作的多个新原生材料共用一份额度。例如 HTTP-01 与证书子材料、系统与核心 DNS、sysctl 与 Swap 都归各自同一条操作记录。只有刚创建、明确认领、已封存且未被引用的材料可随历史轮换；旧 `/var/lib/reality-site/backups` 资料不根据目录名或时间接管。恢复菜单末尾的“旧原生备份”只读显示原路径和限制，不读取凭据正文，也不执行其中的 `rollback.sh`。

真正恢复前会重新读取当前配置、来源及实例身份，基于当前状态合并有限历史字段；确认期间有变化就停止。执行前另建一份当前状态备份并保护源记录，每项只应用一次，结果未知保留 `recovery_pending`，不盲目重发。恢复范围包括：

- S-UI 回国及媒体规则只处理有归属证明的有限规则；面板只处理 Web 监听；自然月计划保留当前完整用户、流量、到期及完成/未决账本，不回放旧整库。
- DNS 只恢复权威来源的 DNS 字段与所选核心端点，保留地址、路由、MTU，以及后来修改的 detour、strategy、final、规则和其他上游。
- GitHub IPv6 仅合并三个固定域名关系；主机名保留当前 hosts 业务映射；时区使用当前系统 tzdata。
- 附加 IPv6 只合并所选网卡、所选 `/64` 内本脚本管理的地址；其他网卡、其他前缀、手工地址和主地址保留。
- OpenList 保留当前账号与数据；Nginx 保留实际外部 SNI 和当前 OpenList 后端；旧证书需通过有效期、域名及配对校验，ACME 账户、续期任务与 HTTP-01 保留。
- 网络调优使用其原生 sysctl/队列和 Swap 恢复流程，先检查当前内存预算和依赖；不覆盖网络接口、IPv6 地址、路由或防火墙。

首次安装前缺少 OpenList、首次签发前缺少证书、只有 HTTP-01 而没有完整 Nginx 入口，以及缺少原 tzdata 的记录仅供审计，不承诺自动卸载或恢复。已被 purge 的旧内核不能凭备份元数据恢复软件包；内核清理记录仅审计。内核升级的有限恢复只为下一次手动重启选择仍安装、启动材料完整且 GRUB 来源可核验的原内核，不撤销 APT 事务，也不自动重启。

查看、取消、无变化及尚未通过实际来源预检的动作不创建操作历史；审核草稿保存在本轮临时目录，取消或退出时清理。已有未知材料、损坏清单或无法核验的引用会暂停自动轮换，不删除用户的其他文件。

## 20. 在服务商允许的 /64 内分配附加 IPv6

更新脚本后选择主菜单 `21`。先在服务商面板确认完整 `/64` 确实分配给本实例、允许附加地址，按其要求登记地址；网卡显示的子网长度不能代替此确认。

1. 脚本读取实际出口网卡、Preferred 公网 IPv6 和 `/64`。候选唯一时显示并采用；有多个候选时输入单个序号；无法检测时才要求手工填写。手工填写不会绕过原生来源或权限验证。
2. 填写起始 IPv6，支持完整地址或 `::100` 后缀；回车随机选择少量未在本机使用的候选地址，不枚举整个 `/64`。
3. 输入数量，回车为 `1`。单次 `1–32` 个，全机最多管理 `256` 个；脚本排除保留范围、网关及所有网卡上已存在的冲突地址。
4. 核对网卡、前缀、地址和真实配置来源；最终输入 `y` 确认已经核实服务商权限并应用。回车为 `n`，取消不创建本次备份。
5. 脚本备份后用原生 `ip -6 address add` 添加 `/128`，等待 DAD，核对指定源地址路由和 HTTPS/TLS，再写入持久钩子、回执并读回验证。预检或确认期间状态变化时停止；无法确认的回撤保留未决记录，不重发或误删外来地址。

当前只自动持久化经过实际服务、启动命令和 source 图验证的传统 Debian ifupdown。包括 `/etc/network/interfaces.d/50-cloud-init` 在内的 iface 来源保持只读；附加地址统一写入 `/etc/network/if-up.d/reality-ipv6`（root/`0700`），回执写入 `/var/lib/reality-site/ipv6-addresses.json`（root/`0600`）。保留主地址、RA、网关、MTU 和 cloud-init，钩子仅添加，不配置自动删除的 `pre-down`。networkd、Netplan、NetworkManager、ifupdown2、禁用原生脚本或来源不明的配置不会自动改写。

```bash
# 自动检测后交互填写。
sh /root/reality-site.sh ipv6-allocate

# 用服务商明确允许的真实网卡、前缀和地址替换全部示例；文档前缀会被正式操作拒绝。
sh /root/reality-site.sh ipv6-allocate \
  --ipv6-interface eth0 --ipv6-prefix 2001:db8:1234:5678::/64 \
  --ipv6-address 2001:db8:1234:5678::100 --ipv6-count 2
```

撤销选择 `24 → 分配 IPv6 → 分配前的备份`，仍先展示实时恢复范围并输入 `y`。恢复保留当前其他前缀及手工地址，最后一个受管条目撤销时只删除经归属和内容核验的本脚本钩子与回执。

本功能不自动修改代理监听、出站、DNS、订阅、转发或防火墙，不重启网络与 VPS。指定源地址出站和持久入口检查通过，不代表已完成实际重启或外部入站验收；使用现有服务从另一台 IPv6 主机验证入站，重启另行安排。详细原生语义、失败回撤和隔离测试见 [IPv6 分配设计说明](IPV6-ADDRESS-DESIGN.zh-CN.md)。
