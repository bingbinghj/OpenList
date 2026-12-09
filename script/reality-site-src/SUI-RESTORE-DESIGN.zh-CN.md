# S-UI 有限语义恢复

`sui-restore.py` 为恢复菜单提供四个处理器：`sui-cn-route`、`sui-youtube`、`sui-panel`、`sui-monthly`。它读取当前实例和实际配置，在当前配置上构造本功能的候选。它不把一份旧数据库、旧完整 base、历史用户模型或旧流量账本回放到 S-UI。

## 接口与载荷

管理器加载模块时显式注入 `GUARD_MODULE`、`YOUTUBE_MODULE`、`BACKUP_MODULE`，随后调用：

```python
restorer = sui_restore.register_handlers(registry, deployment, host, args)
```

连续分组菜单中，S-UI 功能为 4/5 中国屏蔽、6/7 YouTube、8/9 面板监听、10 月度计划；21 进入恢复备份。恢复按功能键选择处理器，不依赖这些数字来识别载荷。

普通修改菜单在最终确认、实际状态复核之后、第一次写入之前调用捕获接口。该接口只构造 JSON，不创建备份、目录或定时任务：

```python
payload = sui_restore.capture_payload(
    "sui-cn-route",
    service=current_service,
    config=latest_base_config,
    receipt=current_ownership_receipt,
)
```

其他功能使用以下关键字：

| 功能 | 本轮实际输入 |
| --- | --- |
| 中国屏蔽、YouTube | `service`、`config`、`receipt` |
| 面板监听 | `service`、`panel_settings`、`receipt` |
| 月度计划 | `service`、`monthly_config`、`timer_enabled` |

每份载荷只有 `owner`、`schema`、`feature`、`instance`、`state` 五个顶层字段。`instance` 只包含服务名、实际二进制路径、数据库目录；不记录随合法重建变化的 PID。

恢复仅用于本机历史与当前面板实例路径一致的情况。这些字段没有机器身份指纹，另一台 VPS 的标准安装也可能使用相同路径；路径一致不能证明属于同一台机器。因此不得把备份迁移到另一台 VPS 后恢复，当前实现不提供跨机恢复保证。

| 功能 | 可恢复的有限 state |
| --- | --- |
| 中国屏蔽 | `enabled`；启用时加上严格验证的五条自有规则及固定 share 目录内的两份 `seed_paths` |
| YouTube | `enabled`；启用时加上 sniff、两条固定路由和两个远程规则集定义；旧内联快照仍可读取 |
| 面板 | 当前 `listen` 和关闭时保留的 `previous_listen` |
| 月度 | `configured`、`timer_enabled`；已配置时另含六项 `parameters` |

月度六项参数为：`client_ids`、`first_reset`、`anchor_day`、`anchor_time`、`timezone`、`reenable_disabled`。载荷不包含旧 endpoint、令牌文件内容、账本、用户 counters、volume、expiry、UUID、密码、节点链接或旧 helper/unit 文件。

未知字段、错误 owner/schema、功能不匹配、任意 SRS 路径、非原生规则动作和额外匹配器均拒绝。旧 `backups` 目录下的整库或整配置材料不自动转换为本 schema，不在查看列表时复制制造新备份。

## 恢复事务

`backup-restore.py` 的 `RestoreCoordinator` 负责以下顺序：

1. 选择功能，再列出该功能的备份，输入明确的单个序号。
2. 处理器重新发现当前服务、实际 API 入口与当前凭据，核对本机历史中的服务名、二进制路径和数据库目录与当前面板一致；此核对不识别另一台路径相同的 VPS。
3. 展示候选及具体差异。只有 `y/Y` 确认；回车或其他输入不执行。
4. 取得与月度助手相同的 flock；重读来源和当前状态，整个候选指纹必须仍一致。
5. 当前有限状态与候选不同才创建本功能的“恢复前当前配置”快照，并保护来源备份。
6. 单次应用，随后读取实际配置和运行状态验证。
7. 未知结果标记 `recovery_pending`，保留来源和恢复前材料，不自动重发或整库回滚。

`before` 与 `candidate` 均为同一种有限 typed payload。`identity` 只用于这次确认期间的 CAS，包含当前配置/回执/对象清单/账本的指纹、当前入口、实际版本等稳定信息，不作为历史恢复内容。Uptime、采样时间和随机草稿目录不进入确认指纹。

取消与真正无变更不会创建新普通操作备份。功能快照的轮换由统一 `BackupStore` 完成，每功能保留最新五份普通终态记录；未决请求、正在恢复的来源及在用回退资料额外保护。

## 路由恢复

所有权来自当前私有回执和实时完整规则块，不能只因为 tag 或域名相同就接管管理员规则。没有回执的当前匹配规则视为外来规则；恢复“停用”不会删除它们。

中国路由和两条 YouTube 路由分别复用已有的所有权解析、插入位置与局部移除函数。实时修改过的出站、sniffer、timeout 等有限选项进入 `before`，确认页展示字段差异。无法证明完整归属的穿插、同时移位与编辑、重复块或保留 tag 歧义会停止。旧 YouTube 备份恢复为上游 Music → YouTube 两条路由，保留两个应用的出站和 sniff 选项。

恢复候选仍保留当前 log、其他规则、其他出站、DNS router/final 和用户对象。取消时仍被外来配置引用的中国 rule-set 或自有 local DNS 保留。恢复启用时在局部移除结果上重建依赖，避免悬空 tag；源没有明确选择外来 DNS server 时，解析器绑定跟随当前 DNS 环境，不用旧生成的 local 选择覆盖新的管理员 DNS 策略。

所有源入站须仍为启用的代理入站；源出站必须仍存在。Music 与规则集下载需无 detour 的 Direct，YouTube 可用现有 Direct 或代理。远程定义只接受固定上游 URL 和有限字段；整个 base 仍引用的定义保持原样，包括 DNS 规则中的引用。域名和 IP 只识别目标，`googlevideo.com` 等名称按上游 YouTube 规则处理。

启用恢复要求当前实际 sing-box 版本满足现有路由模块要求，并使用同版本 checker 验证新增片段。中国规则还会解码当前真实 SRS 内容；缺失、不安全或变化的种子不跳过检查继续保存。检查片段不冒充 S-UI 从数据库合成的完整核心配置。

保存复用原生 `config/set`、configStamp/完整 base 复核、库存与回执 CAS、保存回读及实际核心重建观察。恢复专用 `ConfirmedHost` 仅对 Coordinator 已确认的这次提交返回确认，并设置 `SKIP_OPERATION_HISTORY=True`，避免嵌套创建第二份普通操作备份。

恢复禁用原提交器的自动反向保存：无论保存响应未知还是核心停止，都留下 pending 供只读核验，不再次回放整份 base。checker 草稿使用现有 `/run` 草稿机制，所有出口调用 `cleanup_drafts()`；真正提交时才由原提交器提升为当前在用的私有审计材料。

## 面板恢复

面板 API 只提交一次 `webListen`。旧端口、路径、证书、账号、订阅监听和核心设置都不在可恢复字段中。空值及 `0.0.0.0`、`::` 有明确通配语义；具体 IP 必须仍属于当前本机。

首次 save 前在本机当前面板的 `s-ui-panel.json` 写入 `restore_status=pending`。丢失 save 响应时只读核验；目标监听尚未读回时不发 restart。目标已读回后至多调用一次官方 restartApp，随后验证当前 API 和当前服务 PID 的真实 Web socket。

重建期间 API 仍可读时用当前其他 settings 推导新入口，保留同期端口/路径等修改；旧 socket 已不可读时只尝试已知目标入口，失败留下 pending。它不调用整库恢复、不反向保存 webListen、不重发未知 restart。

有月度计划时在同一共享锁内同步当前 API 入口并保留完整账本；同步失败不会整库回退或伪称成功。仅恢复 `previous_listen` 元数据而实际监听相同时，不 save、不 restart。成功后回执标记 `restore_status=active`。

## 月度恢复

当前已安装计划必须具备当前完整账本及与本机面板路径匹配的安装回执。账本丢失、空白、plan_hash 不匹配或回执路径与当前面板不一致时停止；绝不调用空账本初始化，也不采用来源的旧 state。

来源的六项参数合并到当前计划，入口和独立令牌文件使用当前实际值。`reconcile_plan` 迁移当前账本的副本：原 complete intent、due_epoch、target_expiry、before、完成水位、retired_clients 和未知审计扩展保留。存在未决请求时禁止变更用户、日期或重新启用策略；同日历只更新入口或停用调度时仍完整保留未决请求。

当前所选用户必须仍存在，实际 expiry 必须匹配候选的自然月日历。恢复不会为了匹配日历回写旧 expiry。启用候选要求原生 autoReset/delayStart 已关闭；需要修改这些开关时先在月度菜单核对。恢复过程不调用 save_client、prepare_selected、run_due 或锁外补查，不直接清零或延期。

`Persistent=true` 和 OnBoot 可以在启用 timer 后立即安排服务补查，因此不能只凭“恢复代码未调用 run_due”断言没有即时请求。启用恢复会检查当前及两分钟内将到的最新账期：每个所选用户须已有 complete 记录或覆盖该自然月的完成水位，任何未决请求都不放行；未完成或临界的新账期交由月度菜单单独核验。真正 enable 前再次检查，边界变化就留下 pending 并停止启用。已经核验完成的账期即使由 systemd 补查，助手也只跳过，不再次清零；后续新账单边界仍按正常日历执行。

恢复“尚未配置”的来源时只停止现有 timer，当前计划、令牌、账本、完成水位及 helper 仍保留。它不能删除账本后使未来安装重复重置。

timer 的当前启用状态须与运行状态一致。恢复读取实际 `FragmentPath`、`DropInPaths`、`NeedDaemonReload`，只接受当前受管文件、无外来 drop-in、无待重载状态。文件中当前 OnCalendar 必须与当前计划一致；否则停止让操作者核对实际来源。

实际修改只替换 `[Timer]` 的 OnCalendar 行，保留其他 Unit/Timer 参数、注释、精度、OnBoot 和 service/helper 内容。新的日历通过 systemd-analyze 检查后再保存，并验证 timer 启用/运行状态。

配置与账本是两个文件，无法共同 rename。修改前创建私有原生空目录，在写入任何材料前调用注入的 `backup.claim_current_artifact`，把该目录绑定到同一个恢复操作和五份额度。随后把本次当前完整账本及经验证的候选副本写入该目录，并在 `s-ui-monthly-restore.json` 先写 `status=pending`。任意中断留下受保护材料；原助手以 plan_hash 不匹配拒绝写 API。成功核验后标记 `complete`，当前安装回执的 backup 也指向本次材料。它们是本次当前状态的审计证据，不是允许直接回放的历史用户账本。

管理器的其他 S-UI 修改菜单也应尊重本机当前面板的 `restore_status=pending` 和月度恢复 `status=pending`，不能用另一菜单的保存覆盖未知结果。当前模块在自己的四项恢复入口统一检查这些未决状态。

## 隔离验证

```powershell
python -B -m unittest test_sui_restore -v
```

新增 34 项测试使用临时目录和模拟原生 API/命令，不连接 VPS，不读取真实凭据，不修改宿主网络、时区或 sysctl。测试验证：

- typed 白名单、本机面板实例路径核对、实时捕获和自定义检测域名。
- 最新手工规则/设置保留、共享 rule-set/DNS 依赖保留、歧义不删除。
- 确认取消、无变更、CAS 漂移不创建额外普通备份。
- 丢失 save/restart 响应不重发，核心或 listener 未生效不伪称成功。
- Coordinator 的未知结果同时保护来源和恢复前快照。
- 当前 complete/pending/retired 账本及完成水位保留，用户 counters、expiry 和原生开关不写。
- 月度文件中断留下 pending 和当前账本证据；外来 timer 来源不覆盖。
- 启用恢复拒绝未处理或临界账期，模拟 systemd 补查时不会清零已完成周期。
- 月度原生材料在写入前认领，并由同一次恢复 manifest 封存。

Windows 上 UTC 日期使用显式 `timezone.utc`，私有文件使用临时 Linux 元数据视图；缺少 POSIX 目录原子写 API 时，仅将月度写入适配为现有可移植私有原子写。真正 Debian 的 systemd、S-UI 原生 API、socket 与 POSIX 目录 fsync 仍需整合后的部署验收，单元测试不宣称完成 VPS 实测。

月度原生材料的封存测试在 apply 创建文件后刷新 Windows 临时元数据映射，确保路径 stat 和打开后的 fstat 使用同一权限视图。文件身份、修改时间、链接数及内容哈希仍参与实际封存检查，生产的 Linux 权限检查不受此夹具适配影响。
