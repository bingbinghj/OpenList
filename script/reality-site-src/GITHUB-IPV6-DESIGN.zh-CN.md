# GitHub IPv6 解决与取消

github-ipv6.py 仅为 api.github.com、github.com、release-assets.githubusercontent.com 配置 IPv6 映射。它首选 Danwin 发布的 GitHub TCP 透传入口；当 API 共享出口限额或连接失败时，仅为 api.github.com 显式查询固定的公共 DNS64 服务，验证 NAT64 备用入口。访问的 URL、TLS SNI 和证书验证仍属于原 GitHub 域名。raw.githubusercontent.com 已有原生 IPv6，本功能只验证它，不添加映射。

这项功能用于解决只有 IPv6 的 Debian VPS 获取 GitHub API 版本和下载 S-UI 发布文件的问题。它不承诺传输速度变快，不给服务器增加通用 IPv4 出网，也不修改 WARP、普通 DNS、DNS 解锁、路由、MTU 或 S-UI 用户设置。

## 1.9.3 候选目录与缓存

保存的是候选配置，不是给同一域名写多行 hosts。Danwin 的 API 透传只有一个固定入口；nat64.net 自身的五个 DNS64 解析器和四个静态 NAT64 前缀全部进入目录。解析器可能返回相同网关，不能把五个 DNS64 地址当成五份独立 GitHub API 配额。

完整官方目录还保存 providers 页面列出的 Trex、level66、ZTVI.org、Google 与 Cloudflare。Google、Cloudflare 只提供 DNS64，它们返回的 `64:ff9b::/96` 需要自有 NAT64 网关，目录明确标记 `requires_own_nat64: true`、`public_nat64: false` 和 `fallback_enabled: false`。普通系统 DNS 不切换到这些解析器。

目录的 `dns64_servers` 保存官网明确列出的全部 **13 个 IPv6 地址**：nat64.net 的 5 个、Trex 的 2 个、level66 的 2 个，以及 Google 和 Cloudflare 各 2 个。`provider_services` 保存服务来源、解析器地址或原官方主机名、公开 NAT64 前缀或范围，以及能力与运行状态。level66 公布的 `2001:67c:2960:6464::/96` 也进入完整静态前缀目录。

Trex 只公布 NAT64 可能使用的 `2001:67c:2b0::/48` 范围，并明确说明出口可能变化；目录不将这个 /48 猜成可直接拼接 IPv4 的 /96。ZTVI 官方页面公布 `dns64.fm2.ztvi.org`、`dns64.abq.ztvi.org`、`dns64.cmi.ztvil.org` 三个主机名，没有公布固定 /96。目录保留页面原拼写，标记动态服务；不把本次解析得到的短 TTL 地址永久写进代码，不将可能写错或不可解析的第三个主机名猜改后启用。

`danwin_service_mappings` 完整保存 Danwin 页面公布的 **8 个不同 IPv6 地址**及全部域名别名，包括 codeload、ghcr、各语言包仓库、uploads、GitHub 资产与图片等；`danwin_mappings` 与 `domains` 仍保持原先实际管理的三个域名。补齐目录不会把所有资产域名都新增到系统 hosts，也不会影响其他菜单的 DNS。

完整保存服务资料与选择运行入口是两件操作。`fallback_dns64_servers` 明确保存当前已接入本助手验证流程的 nat64.net 五个解析器；`accepted_nat64_prefixes` 仍保存原经过限制的动态及静态范围。Trex、level66、ZTVI 作为完整官方资料保存，其中本版尚未接入备用查询的服务明确标记 `fallback_enabled: false`，不因目录变多就自动扩大网络请求范围。DNS-only 服务不能用于没有自有 NAT64 的 VPS。目录完整时无需为了补齐它而逐一查询、测试所有服务；只有实际准备采用的入口才需要 HTTPS 验证。

旧 schema 1 的六字段目录和它的历史备份继续能只读校验、原样恢复。新增能力表若存在，必须与本版本固定目录一致；不能通过修改目录把 DNS-only 标成可用公网出口或添加未知运行服务。重新开启并确认补齐时保留旧缓存的 TTL、冷却状态、机器归属和历史，备份仍只在相关实际变更发生时创建并保留最新五份。

候选文件为 `/var/lib/reality-site/github-ipv6-candidates.json`，权限 `0600`。其中保存固定来源链接、三个受管域名、完整解析器与前缀资料目录、运行解析器白名单、实时解析得到的 API 候选、上次成功地址及有限失败状态。DNS 采用带 TTL 的答案；沿有限 CNAME 链读取 AAAA，缓存有效期不超过 DNS TTL 或五分钟。运行查询只接受已列允许前缀内嵌的公网 IPv4，并由该实时 IPv4 生成原四个静态 NAT64 备用候选，不固定 GitHub 的 IPv4。

当前入口失败时，先尝试仍有效且不在冷却期的缓存，成功便停止，避免每次遍历全部解析器。没有可用缓存才按需查询固定 DNS64。已知属于同一网关的动态和静态前缀按组去重；`403/429` 暂停该组至少 60 秒，若响应含明确的额度重置时间，最多保守等待一小时；无 HTTP 回执的连接错误使用 30 秒冷却。不同组仍可能共享出口，不能保证所有入口都能避开配额。备用 API 尝试仍有六次上限，不含主入口请求。

目录与缓存只在成功、确认过的开启操作中保存。每次菜单重新读取实际候选文件，地址过期后按需重新查询；缓存保存前后核对本机与文件身份。取消确认、预检失败及目录完整的无变化操作不写文件，也不创建新操作备份。映射修改成功后，附带缓存保存失败会单独报告，不把已经验证的 hosts 修改称作失败。

如果旧版已有可用映射，但候选文件缺失或仅含已知官方目录的旧子集，再次明确开启也会补齐完整目录。脚本先验证当前固定 HTTPS 链路，再单独询问 `y/n`；输入 `y` 后只备份和写入候选文件，不重写 hosts、Cloud-init 模板、取消回执或普通 DNS，不查询和验证尚未需要的候选。迁移保留旧缓存的原到期时间和冷却状态，不延长过期地址。目录已经完整时保持文件字节、权限和身份，不刷新上次成功地址或运行缓存；损坏、未知服务和其他 VPS 的候选文件会停止操作。

取消菜单只恢复 hosts/Cloud-init 的有限映射，候选文件留作下次开启的解析元数据，不再作用于系统解析。映射备份只恢复有限映射与取消状态；候选目录备份只恢复本机固定文件及原有到期时间，原来没有文件时恢复为不存在。两类恢复都不重新选择 API 出口；候选目录恢复不发 DNS 或 HTTPS 请求。

候选表不能证明连通。只验证实际尝试的入口，并对选中的入口继续完成官方 API、校验和下载和 raw 的 TLS 验证；确认后的应用和恢复始终固定使用已选地址。普通 `curl` 不会因为 hosts 里有多个地址自动处理 HTTP 403，本功能也没有后台定时切换任务；新入口失效时重新运行菜单 `13`，脚本再从候选池择址。

## 操作

更新到包含本助手的一键脚本后，在菜单中选择“解决 GitHub IPv6 访问”。脚本会读取当前实际来源、验证完整 HTTPS 链路，再显示确认。只有 y/Y 执行，回车或 n/N 取消。无需输入 S-UI API 令牌或 GitHub Token。

如果确需备用入口而本机没有 dig，脚本会单独询问是否安装 Debian 原生 dnsutils。回车取消，不会偷偷安装。确认安装后会重新读取 hosts、Cloud-init 来源和取消状态，再另行确认映射修改；第一次 y 仅授权依赖安装，不代替最终确认。

    # 已安装管理器时，也可以明确执行一次动作；仍会交互确认。
    reality-site github-ipv6-enable

    # 取消本功能，恢复上一次开启前的三个域名映射。
    reality-site github-ipv6-disable

成功后重新运行官方 S-UI 安装脚本即可。这里不会代替用户执行安装，也不会下载安装其他加速脚本。

    bash <(curl -fsSL https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh)

取消时只处理本功能的三个域名，并比较它们与回执中明确保存的安装地址。如果开启后手工改了它们的映射，取消会停止并保留管理员的新配置；此时重新选择开启并确认，会以本次实时读取的映射作为新的取消目标。如果当前映射仍属于本功能，刷新到另一 API 备用地址会保留首次开启前的取消基线。

## 修改前后的验证

每次实际开启都必须通过以下验证；固定地址表和 DNS64 查询结果都不能代替 HTTPS 验证。

1. 使用 curl -q -6、--noproxy '*'、空代理和 Debian 系统 CA，请求官方 S-UI releases/latest API，要求 HTTP 200、正常 JSON 和有效发布 tag。主入口仅在 HTTP 403/429 且 TLS 校验为 0，或确属没有 HTTP 回执的连接故障时，才能启动有限的 DNS64 备用查询。
2. 从官方 API 中确认 SHA256SUMS 的下载 URL，验证 github.com 到 release-assets.githubusercontent.com 的 HTTPS 重定向，要求 HTTP 200，并存在 Linux amd64 发布包的 SHA256 条目。
3. 通过原生 IPv6 请求 raw.githubusercontent.com/alireza0/s-ui/main/install.sh，要求 HTTP 200 和正常安装脚本内容。
4. 确认前把通过完整链路验证的三个地址写入显式候选；确认后再次验证时固定使用该候选，不能悄悄换另一个出口。
5. 写入后去掉 --resolve，通过系统真实 NSS 再验证同一链路。API 和资产请求返回的 IPv6 必须与计划安装地址一致，最后重新读取映射、来源集合和取消状态。

整个过程保留 TLS 校验，明确检查 ssl_verify_result=0，不使用 -k。请求有连接和总时间上限，不输出或保存下载重定向中的临时签名 query。验证只下载小的版本元数据、校验和列表及安装脚本，不下载或执行完整安装包。

VPS 上曾实际验证 API、GitHub 首页、raw 安装脚本及 SHA256SUMS 链路成功；正式操作仍会重新测。完整安装包仅验证过 HEAD 和文件长度，没有在这项连通测试中下载整个包或验证其整包 SHA256。

遇到失败时，脚本显示失败阶段（S-UI 版本 API、发布校验和下载或官方安装脚本）、HTTP 状态和 curl 状态。API 响应会同时显示允许的公开限额、重置时间及 GitHub 请求编号；不显示 Cookie、Location、原始响应内容或下载签名参数。

例如 API 返回 HTTP 403，且 x-ratelimit-remaining 为 0，说明共享出口的 GitHub 匿名 API 额度耗尽。此时 HTTPS 连接可能已经建立，问题不能直接归因于 DNS 或 IPv6 不通。脚本会尝试符合范围的 API 备用地址，但仍要求新地址返回 HTTP 200、正常发布 JSON，并完成校验和与 raw 链路。所有候选失败时保留原配置；HTTP 403 本身始终是失败，不要求保存 GitHub Token。

明确的非零 TLS 校验结果，包括无 HTTP 回执时的证书错误，不会触发备用查询。主入口返回无效发布 JSON、校验和下载失败或 raw 验证失败，也不能作为换 API 地址的理由。备用 API 返回无效 JSON 时可以尝试下一候选；校验和或 raw 阶段失败会立即结束本次预检。

## 实际配置来源

普通静态主机修改 /etc/hosts。如果 Cloud-init 的实际配置把 manage_etc_hosts 设为 true，Debian 的权威模板为 /etc/cloud/templates/hosts.debian.tmpl；助手同时修改模板和当前 hosts，避免下一次启动重新生成旧映射。localhost 模式不会重生成其他域名，因此只修改 hosts。

脚本要求系统 hosts: 查询先使用 files，并读取当前 Cloud-init 源文件集合。复杂 YAML 合并、自定义模板、模板发行版不一致、来源经过链接或缺少明确来源时停止，不猜测后写入生成文件。

共享行里的其他别名、系统主机名、Cloud-init 的 {{fqdn}} / {{hostname}}、普通域名及注释保留。取消和恢复按三个域名的有限地址关系生成候选，不把旧 /etc/hosts 整文件覆盖回来。

## 备份与恢复

开启、取消和候选目录补齐共享独立的 github-ipv6 功能历史，正常终态保留最新五份。只有用户确认、实际来源 CAS 检查通过且确有变化时创建备份；查看、取消确认、无变化操作、连通预检失败不创建永久材料。提交后的故障只回撤仍属于本轮的文件；管理员并发编辑会保留，并记录 failed 或 recovery_pending 历史，不把这种提交故障称作无痕预检。

恢复菜单采用该功能的同一个受控处理器，按固定 payload kind 分派映射或候选目录恢复。它重新读取实际来源，确认同一 machine-id 散列，展示有限候选；确认期间有变更则停止。映射恢复仍核对来源角色，候选目录恢复只操作固定的 `/var/lib/reality-site/github-ipv6-candidates.json`，权限 `0600`，不接受链接、任意路径、未知 DNS 服务、未知前缀或额外域名。恢复保留其他主机名、域名、DNS 及后来添加的配置，不执行备份里的命令。

私有回执为 /var/lib/reality-site/github-ipv6.json，权限 0600。每次回执和来源写入都有提交前 CAS 与提交后读回。处理中发生源迁移或管理员并发修改时不覆盖新内容；未确认的回撤保留 recovery_pending 历史和 pending 回执，需先手动核对实际来源及记录，不能通过再次运行菜单重发未知操作。

映射回执与有限映射 payload 使用 schema 2，安装状态包含 enabled、before、active，active 明确保存本次安装的三个 IPv6 地址。schema 1 的旧映射回执和旧备份只在内存中归一：旧版 enabled 状态只能推导原先的固定 Danwin 地址组，不能把当前未知映射认领为已受管。无变化读取不重写旧回执；确有映射配置变化时才写 schema 2。候选目录备份独立使用 kind `github-candidate-pool` 和 schema 1，pool 为原文件的已校验内容或表示原先不存在的 null；它不改变映射回执 schema。

有限映射恢复固定采用备份中记录的 active，候选目录恢复固定采用备份内容并保留原缓存到期时间。准备和确认后复核失败时不会重新选择 DNS64 地址；写后验证失败按本轮已提交且未被管理员修改的来源局部回撤，不能借恢复动作改写全局 DNS 或整份 hosts。通用恢复协调器只保存一次恢复前快照，本功能处理器不重复创建备份。

## DNS64/NAT64 的范围

DNS64 需要合成 AAAA，同时还需要该前缀对应的 NAT64 网关能从 VPS 实际到达。只更换 DNS 不能保证 IPv4 出网。公共 NAT64 服务的延迟、入口和可用性可能变化，需要单独验证。

本版先复用未过期且不在冷却期的候选缓存，必要时仅显式查询 api.github.com AAAA，不把全系统 DNS 切换到 DNS64，也不改 resolver 文件、接口 DNS 或路由。nat64.net 官方目录中的五个固定 DNS64 查询服务全部纳入候选配置：

    2a01:4ff:f0:9876::1
    2a00:1098:2c::1
    2a01:4f9:c010:3f02::1
    2a00:1098:2b::1
    2a01:4f8:c2c:123f::1

目录同时保存官网列出的四个静态 NAT64 /96 前缀。API 候选的末尾 IPv4 来自有效 DNS64 查询，必须为公网地址；用同一实时 IPv4 生成以下前缀的备用地址，生成地址本身不代表已通过 HTTPS 验证：

    2a00:1098:2b::/96
    2a00:1098:2c:1::/96
    2a01:4f8:c2c:123f:64::/96
    2a01:4f9:c010:3f02:64::/96

为兼容 1.9.1 已核验的 DNS64 动态地址及其回执、备份，继续接受以下三个旧动态前缀；它们不是额外三份独立出口配额：

    2a00:1098:2b::1:0:0/96
    2a00:1098:2c::5:0:0/96
    2a01:4f8:c2c:123f:64:5::/96

服务返回未知前缀、私网 IPv4、混入其他格式或超出有限数量时，该响应不参与安装。这里只固定转换范围，GitHub 的 IPv4 部分来自实时查询或其仍在 TTL 内的缓存，不把某个历史 API IPv4 永久写进代码。不同 DNS64 解析器可能指向同一网关，已知共用网关的候选按组去重并共享失败冷却状态。

备用 API 最多尝试 6 个候选地址，跳过本次已失败的当前安装地址和仍在冷却期的已知同组网关；成功便停止，逐个显示有限查询和验证进度。每个 DNS 查询、HTTPS 连接和整个请求都设时间上限；缺少 dig 安装后仍超时，会继续下一个固定服务，不绕过校验。

验证成功后只把 API 地址替换成备用 NAT64 地址，github.com 与 release-assets.githubusercontent.com 保持固定入口，发布大文件不经这项 API 备用映射。公共服务可用性和地址可能变化，每次实际配置仍需重测；需要通用 IPv4 出网时应另行测试和配置。本功能不会替代或关闭已有 WARP。

## 维护接口

管理器需把 GITHUB_IPV6_SOURCE 与 github-ipv6.py 嵌入单文件脚本，并注入同一份 BACKUP_MODULE。

    helper = bundled_helper(
        "GITHUB_IPV6_SOURCE", "github-ipv6.py",
        {"BACKUP_MODULE": backup_module()},
    )
    helper.GitHubIPv6Manager(
        deployment, sys.modules[__name__],
        backup_store=operation_backup_store(deployment.paths),
    ).setup(args, enable=args.action == "github-ipv6-enable")

BackupStore 和 FeatureRegistry 的共同 catalogue 须注册 Feature("github-ipv6", "GitHub IPv6 解决或取消", (...菜单编号...))。恢复入口调用本模块 register_handlers(registry, deployment, host, args)；无需把 GitHub 恢复放进其他主机功能处理器。

本地回归仅使用 TemporaryDirectory 和拒绝未知请求的假 HTTPS/DNS 模型，不运行真实系统命令、apt 安装或访问网络。覆盖有限 hosts 修改、Cloud-init 双来源、确认和批次 CAS、动态 API 选择与取消基线、schema 1 迁移、机器绑定、五份轮换、TLS 链路、有限超时、依赖安装的两次确认、失败回撤、并发管理员编辑与固定地址受控恢复。

## 参考

- [Danwin 官方 GitHub IPv6 入口说明](https://danwin.dev/github-ipv6-proxy/)
- [S-UI 官方项目](https://github.com/alireza0/s-ui)
- [S-UI 官方安装脚本](https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh)
- [nat64.net](https://nat64.net/)
- [公共 DNS64/NAT64 服务列表](https://nat64.net/public-providers)
