# GitHub IPv6 解决与取消

github-ipv6.py 仅为 api.github.com、github.com、release-assets.githubusercontent.com 配置 IPv6 映射。它使用 Danwin 发布的 GitHub TCP 透传入口，访问的 URL、TLS SNI 和证书验证仍属于原 GitHub 域名。raw.githubusercontent.com 已有原生 IPv6，本功能只验证它，不添加映射。

这项功能用于解决只有 IPv6 的 Debian VPS 获取 GitHub API 版本和下载 S-UI 发布文件的问题。它不承诺传输速度变快，不给服务器增加通用 IPv4 出网，也不修改 WARP、普通 DNS、DNS 解锁、路由、MTU 或 S-UI 用户设置。

## 操作

更新到包含本助手的一键脚本后，在菜单中选择“解决 GitHub IPv6 访问”。脚本会读取当前实际来源、验证完整 HTTPS 链路，再显示确认。只有 y/Y 执行，回车或 n/N 取消。无需输入 S-UI API 令牌。

    # 已安装管理器时，也可以明确执行一次动作；仍会交互确认。
    reality-site github-ipv6-enable

    # 取消本功能，恢复上一次开启前的三个域名映射。
    reality-site github-ipv6-disable

成功后重新运行官方 S-UI 安装脚本即可。这里不会代替用户执行安装，也不会下载安装其他加速脚本。

    bash <(curl -fsSL https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh)

取消时只处理本功能的三个域名。如果开启后手工改了它们的映射，取消会停止并保留管理员的新配置。重新选择开启并确认，会以这次实时读取的映射作为新的取消目标。

## 修改前后的验证

每次实际开启都必须通过以下验证；固定地址表不能代替验证。

1. 使用 curl -q -6、--noproxy '*'、空代理和 Debian 系统 CA，请求官方 S-UI releases/latest API，要求 HTTP 200、正常 JSON 和有效发布 tag。
2. 从官方 API 中确认 SHA256SUMS 的下载 URL，验证 github.com 到 release-assets.githubusercontent.com 的 HTTPS 重定向，要求 HTTP 200，并存在 Linux amd64 发布包的 SHA256 条目。
3. 通过原生 IPv6 请求 raw.githubusercontent.com/alireza0/s-ui/main/install.sh，要求 HTTP 200 和正常安装脚本内容。
4. 写入后去掉 --resolve，通过系统真实 NSS 再验证同一链路，最后重新读取映射、来源集合和取消状态。

整个过程保留 TLS 校验，明确检查 ssl_verify_result=0，不使用 -k。请求有连接和总时间上限，不输出或保存下载重定向中的临时签名 query。验证只下载小的版本元数据、校验和列表及安装脚本，不下载或执行完整安装包。

VPS 上曾实际验证 API、GitHub 首页、raw 安装脚本及 SHA256SUMS 链路成功；正式操作仍会重新测。完整安装包仅验证过 HEAD 和文件长度，没有在这项连通测试中下载整个包或验证其整包 SHA256。

## 实际配置来源

普通静态主机修改 /etc/hosts。如果 Cloud-init 的实际配置把 manage_etc_hosts 设为 true，Debian 的权威模板为 /etc/cloud/templates/hosts.debian.tmpl；助手同时修改模板和当前 hosts，避免下一次启动重新生成旧映射。localhost 模式不会重生成其他域名，因此只修改 hosts。

脚本要求系统 hosts: 查询先使用 files，并读取当前 Cloud-init 源文件集合。复杂 YAML 合并、自定义模板、模板发行版不一致、来源经过链接或缺少明确来源时停止，不猜测后写入生成文件。

共享行里的其他别名、系统主机名、Cloud-init 的 {{fqdn}} / {{hostname}}、普通域名及注释保留。取消和恢复按三个域名的有限地址关系生成候选，不把旧 /etc/hosts 整文件覆盖回来。

## 备份与恢复

开启、取消共享独立的 github-ipv6 功能历史，正常终态保留最新五份。只有用户确认、实际来源 CAS 检查通过且确有变化时创建备份；查看、取消确认、无变化操作、连通预检失败不创建永久材料。

恢复菜单采用该功能的受控处理器：重新读取当前来源、确认同一 machine-id 散列和来源角色，展示有限候选；确认期间有变更则停止。它保留其他主机名、域名、DNS 及后来添加的配置，不执行备份里的命令，不接受任意路径或额外域名。

私有回执为 /var/lib/reality-site/github-ipv6.json，权限 0600。每次回执和来源写入都有提交前 CAS 与提交后读回。处理中发生源迁移或管理员并发修改时不覆盖新内容；未确认的回撤保留 recovery_pending 历史和 pending 回执，需先手动核对实际来源及记录，不能通过再次运行菜单重发未知操作。

## DNS64/NAT64 的范围

DNS64 需要合成 AAAA，同时还需要该前缀对应的 NAT64 网关能从 VPS 实际到达。只更换 DNS 不能保证 IPv4 出网。公共 NAT64 服务的延迟、入口和可用性可能变化，需要单独验证。

本版使用只影响 GitHub 的有限映射，未把全系统 DNS 切换到 DNS64，也未对 nat64.net 的固定前缀作可达性承诺。需要通用 IPv4 出网时应另行测试和配置；本功能不会替代或关闭已有 WARP。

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

本地回归仅使用 TemporaryDirectory 和拒绝未知请求的假 HTTPS 模型，不运行真实系统命令或访问网络。覆盖有限 hosts 修改、Cloud-init 双来源、确认和批次 CAS、取消、机器绑定、备份轮换、TLS 链路、失败回撤、并发管理员编辑与受控恢复。

## 参考

- [Danwin 官方 GitHub IPv6 入口说明](https://danwin.dev/github-ipv6-proxy/)
- [S-UI 官方项目](https://github.com/alireza0/s-ui)
- [S-UI 官方安装脚本](https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh)
- [nat64.net](https://nat64.net/)
