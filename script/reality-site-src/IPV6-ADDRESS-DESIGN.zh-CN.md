# IPv6 附加地址的原生配置与恢复

`ipv6-address.py` 对服务商明确分配的公网 `/64` 添加少量 `/128`，由菜单 `21` 和 CLI `ipv6-allocate` 调用。它优先读取实际出口网卡、Preferred 全局 IPv6 和 `/64`，有多个候选时才选择，读取不到才要求手工输入。手工输入不能绕过原生配置来源、地址冲突或服务商分配范围的验证。

网卡显示 `/64` 仅表明当前地址的子网长度，不能证明整个前缀都可由租户使用。最终确认同时要求用户已经确认服务商允许使用所选整段。确认只使用 `y/n`，回车为 `n`。文档中的 `2001:db8::/32` 为示例范围，正式 VPS 操作不接受它。

## 可自动持久化的范围

首版支持传统 Debian ifupdown，并对以下实际条件进行只读检查：

- `networking.service` 活跃；实际 `ExecStart` 是 `/sbin/ifup -a --read-environment` 或 `/usr/sbin/ifup -a --read-environment`。
- `ifup --version` 和 `ifquery --version` 证明是传统 ifupdown；不把 ifupdown2 当作相同实现。
- 网卡存在于原生 `ifquery --list --allow=auto` 结果；仅有闲置 iface 定义或手工带起的接口不足以证明重启持久性。
- 实际 `/etc/network/interfaces` 的 `source` / `source-directory` 图可以完整读取，所选物理接口的 iface 定义唯一。
- 没有匹配所选接口的 `no-scripts`、未知 mapping 或 rename；不接受禁脚本、替代 `-i` 配置或 shell 包装器的启动方式。
- 未启用 systemd-networkd、NetworkManager，且未检测到 Netplan YAML；未知管理器明确停止，保留原生功能。

`source-directory` 只读取 Debian 原生允许的无点文件名；`source` 使用实际 glob。拒绝来源环、重复引用、符号链接、硬链接、过大来源图和不支持的行尾注释。续行先按原生语义合并，避免漏掉 `no-scripts`。

## cloud-init 与持久地址的真实来源

包括 `/etc/network/interfaces.d/50-cloud-init` 在内的原 iface 文件始终只读，其原字节、权限、RA、网关、MTU、主地址和原 hook 均保留。不会禁用 cloud-init、修改其数据源，也不会在独立文件中再声明一个重叠 iface。

附加地址统一写入原生 `/etc/network/if-up.d/reality-ipv6`，root 所有、模式 `0700`。它符合 `run-parts` 名称规则；提交后还用原生 `run-parts --test /etc/network/if-up.d` 验证可执行入口被列出。固定回执 `/var/lib/reality-site/ipv6-addresses.json` 使用 `0600`。

hook 使用 `IFACE`、`ADDRFAM`、`MODE` 和 `PHASE` 判断原生事件，忽略 `--all`、meta、未知接口和停止事件。IPv4/IPv6 重复调用只接受全机唯一、处于所选接口且健康的现存 global `/128`。没有同值地址时才使用 `ip -6 address add`；同值不同前缀、其他接口、临时/动态、tentative、dadfailed 等冲突不会被覆盖。

hook 与交互操作共用 `/run/reality-site/ipv6-address.lock`，位于 root `0700` 私有目录中。原生 hook 最多等待十秒，自身失败仅输出标准错误，保留主接口的原生启动状态。不会用 `replace`、关闭 DAD 或添加自动删除的 `pre-down`。原生 ifdown 仍按自己的规则清理地址；明确撤销附加地址使用恢复菜单。

## 实时应用与验证

单次新增范围为 `1–32` 个，本工具全机最多管理 `256` 个。用户可以输入完整 IPv6 或 `::100` 这样的起始后缀；回车随机生成少量候选，不枚举整个 `/64`。避免本机任意接口和网关的现有地址、子网路由器 anycast、RFC 2526 的 EUI-64 保留范围及保守预留的最高 128 个后缀。

应用顺序为：只读计划 → 显示网卡、前缀、地址和真实来源 → `y/n` → 取得业务锁 → 再读实际配置 → 备份 → 原生 `ip add` → 等待 DAD → 指定源地址的 IPv6 HTTPS/TLS 和源路由检查 → 原子写入受管 hook 与回执 → `run-parts` 检查 → 全部读回核验。

全机既有 IPv6、接口状态和默认路由都参与确认期间及操作期间的 CAS。只有所选接口本轮自己的附加地址可以变化；自然减少的 RA 剩余寿命不作为管理员配置变化。原生 proc 的 `boot_id` 采用固定路径有界读取与 UUID 校验，不使用普通文件 `st_size` 断言。

结果明确区分“当前指定源出站验证成功”“已安装可执行持久 hook”“实际重启验证”和“外部入站验证”。本功能不自动重启网络或 VPS，不把未执行的重启或外部入站测试写成通过。

## 备份、失败与受控恢复

备份只在确认修改后、第一项真实变更前生成。取消、只读、失败预检和一致状态不制造修改备份。同功能保留最近五份已完成记录，未决记录和恢复来源按统一备份规则保护。

有限快照为 `{schema, kind, owner, machine, scope, managed, active}`。`scope` 包含 `interface`、`prefix`、固定 `source`（原生 hook）、只读 `iface_source` 和当前地址族。禁止任意 hook 路径、跨机器回放或历史命令执行。

恢复重新读取全部实际来源，只合并选中接口的所选 `/64`。其他接口、同接口其他前缀、外来地址、主 IPv6、RA、网关和当前原生配置保留。只有全机再没有受管条目且 hook 仍逐字等于本机规范模板时，才 CAS 删除自有 hook 与回执。

原子替换记录新 inode、已知字节 SHA 和扩展属性后再读回；临时读回失败仍可辨认自身提交并回撤。源 ACL/xattrs、owner 和 mode 完整保留，读取或复制失败便停止。创建、替换、删除都带身份 CAS；同期间管理员编辑不被旧整份文件覆盖。

原生命令结果未知时不认领、删除或重发可能属于管理员的地址。回撤无法确认则保留 `recovery_pending` 和当前来源，下一次分配停止等待核实。统一恢复协调器只创建一份恢复前备份，不叠加第二份原生操作备份。

## 隔离验证

```powershell
python -I -S -B -X utf8 test_ipv6_address.py
```

`test_ipv6_address.py` 使用临时 root、文档前缀和拒绝未知 argv 的假后端，不连接 VPS、不执行真实 `ip add/del`、curl、systemctl 或网络重启。真实 shell/awk 回归将所有网络和运行锁命令替换为严格的临时假后端，覆盖 meta 早退、双族幂等和冲突保留。

Windows 的 POSIX 权限用例明确跳过；Linux CI 使用 root 的临时 fixture 运行管理器测试，验证 `0700/0600` 及元数据保留。skip 不记作 Windows 已验证生产权限；发布验收以对应提交的实际 CI 结果为准。

## 原生语义参考

- [Debian ifupdown interfaces(5)](https://manpages.debian.org/trixie/ifupdown/interfaces.5.en.html)：source 图、原生 hook、环境变量、禁脚本与并发。
- [Debian iproute2 ip-address(8)](https://manpages.debian.org/trixie/iproute2/ip-address.8.en.html)：`add`、`/128` 与 DAD 状态。
- [RFC 2526](https://www.rfc-editor.org/rfc/rfc2526)：IPv6 接口标识的保留 anycast 范围。
