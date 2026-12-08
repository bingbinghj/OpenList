# 网络调优与 Swap 的受控恢复

`network-restore.py` 为统一备份菜单提供 `network-tune` 原生处理器。恢复候选由实时系统状态构造，用户确认后重新读取并核对；当前状态先进入私有备份，再单次应用和核验。旧备份中的路径、命令、`rollback.sh`、测速脚本和看门狗程序都不能作为执行入口。

## 接口与依赖注入

管理器按源码加载本模块后注入 `BACKUP_MODULE` 和 `TUNE_MODULE`，再调用：

```python
# 核心类型来自同一份 backup-restore.py，避免重复导入产生不同类型身份。
network_restore.BACKUP_MODULE = backup_module
network_restore.TUNE_MODULE = network_tune_module
network_restore.register_handlers(registry, deployment, host, args)

# 已确认的新网络操作保存修改前状态；此函数只读取，不测绘、不分配 Swap。
before = network_restore.capture_payload("network-tune", deployment, host, args)

# 轮换器可以合并这些引用。读取失败应暂停删除，不能用空集合代替。
references = network_restore.current_references(deployment, host, args)
```

`register_handlers` 注册的对象符合冻结接口：`prepare(payload) -> RestorePlan`、`apply(plan) -> 有限 JSON`、`verify(plan, result) -> bool`、`lock() -> contextmanager`。本模块不导入 manager，不通过备份选择 Python 模块，也不需要远端连接或新依赖。

## 有限状态与恢复范围

payload 固定 `schema=1`、`kind=network-tune-state`、`owner=reality-site-network-tune`，字段集合必须完整且一致。`before` 与 `candidate` 使用相同 schema；恢复前备份本身可再次进入受控恢复流程，不是摘要。

| 字段 | 保存内容 | 恢复含义 |
| --- | --- | --- |
| `machine` | machine-id 的 SHA256（若存在）、根目录 dev/ino | 校验同一 VPS 实例；不按主机名或 IP 猜测归属 |
| `sysctl` | 当前九项规范化原生值 | 单次 `sysctl -w` 热加载，仅限白名单 |
| `files` | 固定三条配置路径的缺省状态、原始字节、SHA256、长度和权限 | 从实时文件合并受管项，保留外来行、注释和当前元数据 |
| `swap.managed` | 固定自有名称、dev/ino、长度、权限、交换头摘要、活动容量与持久状态 | 只恢复已存在的同 inode 目标；从不重建或覆盖 Swap 数据文件 |
| `swap.foreign` | 活动路径、类型、容量与优先级的只读描述 | 候选始终保留当前外来状态，不能据此写入或停用外来交换区 |

托管 sysctl 与当前 `network-tune.py` 的白名单严格一致：

```text
net.ipv4.tcp_congestion_control
net.core.default_qdisc
net.ipv4.tcp_rmem
net.ipv4.tcp_wmem
net.core.rmem_max
net.core.wmem_max
net.ipv4.tcp_moderate_rcvbuf
net.ipv4.tcp_slow_start_after_idle
vm.swappiness
```

`tcp_mem`、`tcp_mtu_probing`、window scaling、SACK、timestamps 以及任何其他原生项不在此 schema 中。本模块保留其原文，不声称恢复这些项。本轮单独的直接部署若使用额外参数，必须由该部署自己的原生回滚清单记录原值与全部已写参数。

固定文件白名单：

```text
/etc/sysctl.d/99-bbr-direct.conf
/etc/modules-load.d/bbr-direct.conf
/etc/fstab
```

文件快照使用备份核心的 `capture_files/validate_files/replace_files`，禁止写入白名单之外的路径、符号链接、硬链接或未知权限描述。每个配置最多 512 KiB；schema 不接收任意 JSON 字段或命令。

## sysctl 与 BBR 模块的原生语义

sysctl 来源只提供九项原值及其持久赋值，candidate 在当前文件里替换、增加或移除相应受管赋值。其他键、其他文件和独立注释保留；删除受管赋值时保留它附带的注释。来源不包含某个受管持久项时，只移除该赋值，不把整份文件回放成旧字节。

当前文件包含重复赋值、触及受管键的通配语法或无法可靠解释的内容时，预检停止。原生 sysctl 的有效文件图按当前 Tuner 的目录优先级读取，较晚文件与目标冲突时停止；整个只读依赖图参与确认 CAS，不修改这些外来文件。系统只读链接和 `/dev/null` mask 仅用于依赖核对，不能成为写入例外。

运行值逐项使用固定 argv 的 `sysctl -w key=value` 热加载并 `sysctl -n key` 读回。没有 `sysctl --system` 或 `sysctl -p` 整文件回放，因此不会顺带应用外来设置。没有变化的文件不重新写入。

若历史 TCP 算法是 BBR 而当前尚未注册，确认前只做固定 `modprobe -n -q tcp_bbr` 预检；备份后最多执行一次 `modprobe tcp_bbr`，随后核实可用算法。当前内核不提供的算法会在修改前停止。不安装替代内核、不卸载其他模块，也不在失败后重试加载。

`bbr-direct.conf` 缺省且历史也缺省时，保持缺省；已可用 BBR 本身不是新建模块文件的理由。恢复只处理简单的 `tcp_bbr` 项，其他模块行保留。删除当前 `tcp_bbr` 持久项必须存在本工具 MARKER；外来项不认领、不删除。

默认拥塞控制改变只影响之后创建并使用系统默认算法的 socket；既有监听 socket 的继承以及业务显式设置仍以服务自身为准，本模块不自动重启服务。`default_qdisc` 的默认值改变不自动替换现有接口队列；本模块从不执行 `tc qdisc replace/del`。实际接口的 kind/dev/handle/parent/root/options 参与 CAS 和最终核验，流量统计计数不参与。TCP 参数不等于 TUIC/Hysteria2 的应用 QUIC 算法配置。

## Swap 的支持与明确停止条件

唯一自有目录是 `/var/lib/reality-site/swap`，名称必须为 `swap-<32 位小写十六进制>.swap`。持久条目必须带工具标记且恰好使用 `none swap sw 0 0`；重复、改写选项或未知名称会停止自动恢复。

每个自有目标保留 dev/ino、长度、uid/gid/mode 和首 4 KiB 交换头摘要，不保存活动数据页，不对整个 Swap 文件做哈希。目标最多 64 个，单个文件只接受当前分配器支持的 1 MiB–2 GiB 范围。活动容量必须与文件大小相容。

本版本支持：

1. 同 inode 且活动状态已经一致时，恢复自有 fstab 目标；保持活动 Swap，不额外 swapon。
2. 去掉只持久化、尚未活动的自有条目；保留原文件和所有外来条目。
3. 对历史上活动、当前未活动但仍存在的同 inode 自有文件重新激活。确认前检查交换头 TYPE=swap、LABEL=reality-tune，排除同 inode 被外来活动路径使用的情况；备份后通过持有 fd 的 `/proc/PID/fd/N` 单次原生 libc swapon，并读回活动容量。

目标需要缩小、停用或删除在用 Swap 时，在任何配置写入前明确停止。即使已用页为零、可用内存较大，也不能由此证明 swapoff 不影响业务。本版本不实现 swapoff；不会为了显示“完成”只修改 fstab、忽略仍活动的容量。内存不足也不会触发强制回收或绕过这个限制。

历史文件缺失、换 inode、改权限或交换头不匹配时，不重建、不格式化、不覆盖。活动列表或外来 inode 无法核实时停止。swapon 异常或调用结果未知时，不执行 CLI 回退，不重发，不 swapoff，不删除文件；统一核心保留 `before` 和 `recovery_pending`，等待原生核查。

真实应用要求 Linux、root、`paths.root=/`。临时 root 或 namespace 不能被当成 Swap 隔离边界。测试显式注入假 native_guard、假 activator 和假 Swap 探测器，不调用真实 swapon。

## 确认、业务锁与失败边界

确认前 prepare 不创建目录、业务锁、备份或测试进程。它捕获完整当前状态，返回前再次读回文件、sysctl、实例与 Swap，拒绝混合快照。machine 标识稳定跨同实例重启；boot_id 和当前内核只作为本次候选的运行依赖，不写回历史值。

协调器在确认后取得与 `RuntimeTransaction` 相同的 `/run/lock/reality-site-network-tune.lock`，重新读取来源和候选，对 before/candidate/summary/identity 全部指纹做 CAS。业务锁本身也核对持有的 inode；锁被替换或已有测绘持锁时停止。

通过 CAS 后，协调器先创建当前快照并 pin 来源，再调用 apply 一次。文件、运行值、模块可用性、Swap 和实际队列最终读回一致才标 `complete`。部分文件写入、sysctl 调用或 swapon 出现异常，或最终核验不一致时，核心标 `recovery_pending`；本 handler 不自动回放旧全配置或发送第二次修改。

当前回执和 `/run/reality-site/network-tune-*/transaction.json` 通过 `protection_documents/current_references` 只读提取 `RecordRef`。在用、未决、未知或缺少账本的事务阻止恢复。读取失败传递给轮换器，暂停删除；绝不执行这些账本中的恢复代码。

## 本地验证与实际限制

```powershell
# 工作目录：E:\Downloads\openwrt\reality-site-setup
# -B 避免生成新的 __pycache__；全部系统命令由假后端模拟。
python -B -m unittest test_network_restore
```

测试覆盖严格 schema、路径/链接拒绝、同实例校验、确认前无修改、修改前备份、完整 before、文件/运行态/依赖图/内核/启动身份/实际队列 CAS、统计计数排除、外来内容保留、固定 BBR 加载、Swap 同 inode 与标签、活动缩小预检停止、外来交换区保留、部分写入和未知结果不重试，以及当前引用保护。

Windows 无法验证原生 flock，并可能不允许创建符号链接，相应测试明确 skip。其余测试验证业务语义和故障边界；不等于在真实 Linux 上执行过 swapon、modprobe 或运行态恢复。本子任务没有远端操作、提交或推送，也没有修改 manager、Tuner 或既有测绘报告。
