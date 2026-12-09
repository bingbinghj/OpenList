# 操作备份与恢复接口

`backup-restore.py` 管理本脚本新增的 `/var/lib/reality-site/backup-history`，以及明确认领的新原生回退材料，不运行定时任务。管理器在确认执行相关修改后创建一份操作前状态；真实修改与核验完成后记录结果，并按功能轮换。查看状态、选择菜单、取消、配置已经相同不会产生修改前快照。

现有 `/var/lib/reality-site/backups` 的永久回退目录不凭目录名或 mtime 接管。已有目录缺少本模块的归属、功能、状态和顺序字段，仍由各功能原生回退逻辑管理。旧完整数据库、月度账本及测试看门狗材料不能通用恢复。

## 存储结构与五份额度

每次操作使用独立目录：`backup-history/<feature>/<UTC>-<随机ID>/`。目录 `0700`、文件 `0600`，正式 Linux 环境要求 root 管理，不跟随符号链接，也不接管硬链接文件。

- `snapshot.json`：该功能的有限操作前状态，可含原始文件的 Base64；始终私有，不显示正文。
- `manifest.json`：固定 `owner/schema/feature/identifier`，单调的本功能 `sequence`，UTC 时间、状态、快照长度与 SHA256、说明和结构化核验结果。
- `source_backup`：恢复操作正在使用的源记录引用；操作未确认时自动保护源记录。

每个功能保留最新五份普通终态记录，顺序使用本功能递增序号，时钟回拨不会改变“最新操作”的含义。`pending/recovery_pending/rollback-unconfirmed/unknown`、当前原生回执引用和正在恢复的源记录另外保留。创建 `pending` 时不删除历史记录，只有完成核验后才轮换；未知目录、未知成员、损坏清单或引用扫描失败会暂停删除。

一个证书操作中的 HTTP 验证配置与证书子材料应由同一操作记录引用；一个网络操作中的 sysctl、Swap 和结果也归同一条记录。不要把一次菜单操作的子快照各自算成五份额度。

## 新原生材料的认领与轮换

现有菜单的 `Snapshot`、路由备份及网络回退文件仍可使用原生目录；每次**刚创建空目录之后、写任何材料之前**调用 `claim_current_artifact(folder)`。管理器须先在真实修改边界创建当前操作记录，并进入 `store.native_operation(record)`。没有当前修改上下文时，该函数返回 `None`，不会认领任何目录。

`BackupStore(..., native_root=paths.backups)` 只接受该根目录的直属新空目录，要求受控用户、`0700`、非链接且非挂载点。核心写入 `.reality-site-backup-owner.json`，绑定固定 `owner/schema/feature/identifier` 和目录身份；旧的非空目录不补写标记、不纳入轮换。每次认领返回新版 `Record`，并自动更新 `NativeOperationScope.record`，终结操作时应使用该最新版，不能覆盖旧视图。

终态 `finish` 流式封存真实目录成员、原始文件身份、权限、长度和 SHA256；不跟随链接，不根据清单中的成员路径打开任意文件。目录中的多个子材料共享对应操作记录的一份额度。轮换先核对全部待删历史与原生材料，验证通过后一起删除。归属、成员、权限、哈希改变、未封存或当前回执仍引用时保留；封存失败与真实修改结果分开返回 `rotation_error`，避免将成功操作误报失败后重发。

哈希期间分别比较路径读取前/后的完整身份和持有 fd 打开/结束时的完整身份，均保留 `ctime`。仅 Windows 临时目录测试中，路径 `stat` 与 CRT `fstat` 跨接口比较排除含义不同的 `ctime`；Linux 正式运行跨接口比较也保留全部字段。

这套规则不按目录名猜测旧材料的功能，也不执行原生 `rollback.sh`。恢复仍由已注册的功能处理器读取有限语义快照执行。恢复列表末尾另有“旧原生备份”入口，只读显示未关联新历史的原生目录/文件路径及限制，不能在此自动还原。

## 功能分组

`site/acme/nginx/kernel-upgrade/kernel-cleanup/hostname/timezone-shanghai/network-tune` 为主机功能。`sui-cn-route/sui-youtube/sui-panel/sui-monthly` 为 S-UI 功能。DNS 开启和关闭共同使用 `dns`，对应主菜单 `11/12`；GitHub IPv6 解决和取消共同使用 `github-ipv6`，对应主菜单 `13/14`，由独立助手及其恢复处理器管理；附加 IPv6 地址使用独立 `ipv6-address`，对应主菜单 `21`。恢复菜单由管理器接入 `24`。恢复内部的功能序号独立显示，历史目录不随主菜单编号重排而改名。

| 主菜单 | 备份功能 |
| --- | --- |
| 1、2、3 | 伪装站、证书、Nginx |
| 4、5 | 中国目的地屏蔽开启/取消，共享 `sui-cn-route` |
| 6、7 | YouTube/Music 配置开启/取消，共享 `sui-youtube` |
| 8、9 | 公网面板关闭/恢复，共享 `sui-panel` |
| 10 | 自然月计划 `sui-monthly` |
| 11、12 | DNS 解锁开启/关闭，共享 `dns` |
| 13、14 | GitHub IPv6 解决/取消，共享 `github-ipv6` |
| 15 | 网络调优与 Swap `network-tune` |
| 16 | 检查内核，只读 |
| 17、18 | 内核升级、旧内核清理 |
| 19、20 | 主机名、上海时区 |
| 21 | 附加 IPv6 分配 `ipv6-address` |
| 22、23 | 在用端口、状态，只读 |
| 24 | 恢复备份 |
| 0 | 退出管理器 |

所有功能在恢复菜单中列出。未注册原生恢复处理器、仅供审计或未决的记录明确显示不可自动恢复；不会执行备份中的 `rollback.sh` 来冒充已支持。只读状态、检查内核、检查端口也列出，但没有修改前备份。

`legacy` 是附加只读入口；`store.list_legacy()` 不推断旧功能、不读取旧 manifest/数据库/凭据正文，不创建历史目录。仅为去重读取固定的新归属标记和新历史清单。无标记、标记异常、标记未关联的材料仍可见；单序号只显示原路径与原因，`0` 返回。

## 管理器接口

```python
store = BackupStore(paths.at("/var/lib/reality-site/backup-history"),
                    native_root=paths.backups, protector=current_references)
record = store.create("dns", before_payload, summary=("DNS 修改前",), operation="disable")
with store.native_operation(record) as native_scope:
    # 此时才执行已经确认的修改；原生目录创建处调用 claim_current_artifact。
    apply_confirmed_change()
finished = store.finish(native_scope.record, status="complete",
                        result={"verified": True, "changed": ["DNS"]})
```

失败且确认原状态已恢复可写 `failed`；结果未知写 `recovery_pending`，并保留原生未决回执。`finish` 的 `rotation_error` 单独报告：实际修改已经成功时，不把轮换失败写成修改失败后重发。

`current_references()` 返回 `set[RecordRef]`。管理器须读取当前面板、证书、月度、CN、YouTube、DNS、GitHub IPv6 和网络回执以及未决日志；GitHub IPv6 的私有回执为 `/var/lib/reality-site/github-ipv6.json`。`store.references_in_documents(documents)` 提取历史目录路径、结构化引用，并把新原生材料路径通过受控归属标记映射到同一记录。基础 `refs_in_documents(documents, store.root)` 仅提取历史引用。读取失败应传递异常并暂停轮换；不能用空集合冒充成功扫描。引用扫描只读本机文件，不能在备份锁内获取业务锁或发 API 请求。

`store.list(feature)` 返回按新到旧排列的元数据记录，`payload=None`；需要正文时调用 `store.read(ref)`。列表不在内存同时保留所有快照正文，适合小内存 VPS。列表和读取不会创建备份目录。

## 原生恢复处理器

```python
registry.register("dns", RestoreHandler(
    prepare=prepare_payload,
    apply=apply_plan,
    verify=verify_plan,
    lock=dns_operation_lock,
))

def prepare_payload(old_payload):
    # 每次实时读取当前权威后端、文件/服务身份及当前配置。
    # before 必须是以后可再恢复的完整有限功能描述，保留本功能 schema。
    return RestorePlan(before=current_payload, candidate=old_fields_merged_into_current,
                       summary=("DNS 服务器改为 ...",), identity=current_identity)
```

`prepare(payload) -> RestorePlan(before, candidate, summary, identity)`；`apply(plan) -> JSON结果`；`verify(plan, result) -> bool True`；`lock() -> contextmanager`。`before/candidate/identity` 必须可由 JSON 表达且稳定，不把采样时间当身份字段。

`RestoreCoordinator.prepare(ref)` 读取私有源记录并形成可审核候选。只有确认返回真正的布尔 `True` 时，`restore(prepared, approved=True)` 才在业务锁内重读源身份、重新构造实时候选并核对指纹；然后备份当前状态，单次应用并验证。确认期间的文件、实例或配置变化会停止，取消与无变化不创建新记录。API 结果未知不自动重复写入，也不自动回放旧全配置。

Coordinator 在 `apply/verify` 期间自动启用同一个 `native_operation` 上下文，因此功能处理器原有的新目录 hook 也会认领到本次恢复前备份。结果未知时保留该记录、所有已认领材料和恢复源引用，不重发。

备份锁只保护短时文件读写，不跨交互或 API 等待；获取顺序为业务锁后短时备份锁，避免与月度/路由共享锁形成相反顺序。

## GitHub IPv6 的有限恢复

`github-ipv6.py` 使用专有类型快照：`owner=reality-site-setup-github-ipv6`、`schema=1`、`kind=github-hosts`，字段严格限定为 `owner/schema/kind/machine/roles/mappings/state`。`machine` 为本机 machine-id 的 SHA256；`mappings` 只保存 `api.github.com`、`github.com`、`release-assets.githubusercontent.com` 的规范 IP 与域名关系。`state` 保存本功能的 `enabled` 和有限的开启前映射 `before`，使恢复后仍有明确的取消目标。它不包含可回放的任意路径、命令或整份 hosts 文件。

受控写入来源为当前 `/etc/hosts`，角色 `hosts`。如果实时读取的 Cloud-init 配置明确启用 `manage_etc_hosts: true`，且系统为 Debian，则同时使用 `/etc/cloud/templates/hosts.debian.tmpl`，角色 `cloud-template`；角色集合仅接受 `["hosts"]` 或 `["hosts", "cloud-template"]`。`localhost` 模式只修改当前 hosts。助手还核验当前 Cloud-init 配置文件集合及 NSS 的 `hosts: files` 优先顺序；自定义模板、复杂合并、来源经链接、发行版不匹配或缺少明确来源时停止。

恢复用于本机操作历史，要求快照和当前 machine-id 散列、来源角色集合一致。候选每次从当前来源构造，只替换这三个域名的地址关系及本功能状态；共享行中的其他别名、系统主机名、模板变量、注释和后来添加的普通域名保留。来源迁移、确认期间或逐文件提交期间的并发修改会停止后续写入。来源和私有回执写入均执行提交前 CAS 与提交后读回；不能用固定路径文件工具把旧 hosts 整文件覆盖回来。

恢复到助手的标准开启映射时，处理器先验证官方 S-UI API、原生 raw 安装脚本及发布校验文件的 HTTPS 链路，写入后再通过真实 NSS 验证；其他合法历史映射只核验有限映射和状态，不宣称历史连通性仍然有效。私有回执为 root 的 `0600` 文件；已有 `pending` 回执时禁止自动恢复或重发。失败仅回撤本轮仍与已写候选一致的来源；未确认回撤保留 `recovery_pending` 历史，能安全写入时将回执标为 `pending`，不覆盖并发修改的回执。

管理器通过 `github_ipv6_module()` 注入同一份 `BACKUP_MODULE`，并调用该助手自有的 `register_handlers(registry, deployment, host, args)`。它注册 `github-ipv6` 的 `prepare/apply/verify` 及独立业务锁，不交给其他主机功能处理器。恢复前状态和五份轮换由统一 Coordinator 管理；查看、取消、无变化及初始连通预检失败均不创建操作备份。更多实现约定见 [GITHUB-IPV6-DESIGN.zh-CN.md](GITHUB-IPV6-DESIGN.zh-CN.md)。

## 固定路径文件辅助

`capture_files(files, symlink_targets={}, expected_uid=0)` 接受运行时代码明确给出的“逻辑名→实际路径”白名单，产生 `schema=1/kind=files` 描述，保留原始字节、权限、所有者、缺省状态和明确允许的链接目标。

`validate_files(snapshot, files, ...)` 拒绝新增路径、未知类型、非法 Base64、SHA/长度错误、setuid 权限及白名单外链接。`replace_files(snapshot, files, expected=current_snapshot, ...)` 先核对全部当前文件，并在每个成员实际替换/删除前再次核对该成员，避免前一成员处理期间出现的后续手工更新被覆盖；随后原子替换并读回。它不执行命令、不启停服务、不保证多文件及服务事务已完成，也不宣称消除了不遵守业务锁的 root 并发微小窗口。

因此 Nginx/证书/主机名/时区等处理器仍须执行各自的原生候选检查、服务应用和语义验证。S-UI 用户、流量、到期、账本和 dpkg/apt 状态不能使用这个文件工具通用回放。若部分写入或服务应用失败，外层保留恢复前快照和 `recovery_pending`，由原生功能核查。

## 恢复交互

`RestoreMenu(store, registry, ask=host.ask, say=host.say, confirmer=host.confirm_yes_no).run()` 实现：功能列表 → 该功能全部记录 → 单序号 → 候选说明 → `y/n` 确认。各层输入 `0` 返回上一层；空的单选输入不会选择第一份。确认仅 `y/Y` 执行，回车按 `n`，旧关键字和 `yes` 不作为同意。

菜单只显示时间、状态、描述和候选变更，不输出快照正文、原始终端结果、API 令牌或一次性 bootstrap。恢复结束回到当前功能列表，继续选择；主菜单退出仍由管理器的 `0` 控制。

## 本地验证

`python -B -m unittest test_backup_restore` 使用临时目录与模拟业务边界。覆盖五份轮换、独立功能额度、未决和当前引用保护、原生材料同额度清理、空目录认领、旧材料只读列出且不读凭据正文、未知成员、损坏清单、路径/链接拒绝、确认与无变化不备份、确认期间与多文件提交期间的并发改变、同一 fd 读取期间的独立身份变化、单次写入及未知结果保留、逐层交互以及固定文件白名单/原始字节恢复。当前本模块 67 项测试中 64 项通过，3 项 Windows 权限/符号链接条件跳过；该统计仅包含 `test_backup_restore`，不包含主机、GitHub IPv6、S-UI 等其他独立测试，也不作为联合验收合计。没有联网、运行任何 VPS 命令或修改真实系统配置。
