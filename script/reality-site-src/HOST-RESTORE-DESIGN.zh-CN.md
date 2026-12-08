# 主机功能的备份与恢复设计

本说明对应 `host-restore.py`。该助手只处理 OpenList、固定证书安装路径、受管 Nginx、主机名、系统时区及有限的内核启动选择。DNS、S-UI、网络调优和 Swap 使用各自的独立恢复处理器。

当前主菜单按功能连续分组：站点安装、证书、Nginx 为 `1/2/3`；内核升级、旧内核清理、主机名、时区为 `17/18/19/20`；`23` 为恢复备份。恢复时先选择功能，再选择该功能的一份备份。CLI 功能名和本助手的固定 feature keys 不因菜单编号变化而改变。

## 管理引擎接入

加载助手时注入同一个 `BACKUP_MODULE`，将当前管理引擎模块作为 `host` 传入。助手不自行 `import manager`，不建立第二套部署实例。

```python
payload = helper.capture_payload(feature, deployment, host, args)
summary = helper.capture_note(feature, payload)
restorable = helper.payload_restorable(feature, payload)
helper.register_handlers(registry, deployment, host, args)
```

捕获只读取实际来源，不使用本次尚未应用的命令行参数替代当前配置。普通操作应在用户确认和原生预检通过后、第一项实际变更前创建备份；只读查询、无变化、取消输入不创建操作备份。

固定功能键为 `site`、`acme`、`nginx`、`hostname`、`timezone-shanghai`、`kernel-upgrade`、`kernel-cleanup`。恢复注册表中的处理器只能由管理引擎提供，历史 JSON 不能指定新处理器、命令或任意目标路径。

## 有限状态和确认

快照使用 `{schema, kind, feature, machine, state}`。`machine` 包含 machine-id 的 SHA256 和根文件系统的设备号、inode；它们用于拒绝跨实例回放，不在菜单打印 machine-id 正文。计划另捕获当前 boot-id，检测确认期间重启或实例变化。

`RestorePlan` 的 `before` 和 `candidate` 使用相同快照格式。候选由当前实际配置与历史有限参数共同构建；它不是历史文件的通用回放计划。

外层恢复协调器负责“选择功能 → 选择一份备份 → 展示具体候选 → y/n 确认”。仅明确 `y` 执行，回车取消。确认后取得业务锁，重新读取来源和当前配置，重新计算候选并比较指纹。状态改变时要求重新选择，不追赶旧候选。

恢复执行前另外备份当前状态并保护来源；应用仅执行一次。验证失败或结果未知时保留 `recovery_pending`，不自动重发恢复请求。五份轮换及未决、恢复来源等保护由 `backup-restore.py` 负责。

## 每个功能修改的真实来源

| 功能 | 实际修改 | 核验与保留范围 |
| --- | --- | --- |
| 主机名 | `hostnamectl --static/--transient set-hostname`、`/etc/hostname`、当前 `/etc/hosts` 的回环映射 | 分别恢复 static/transient；保留 pretty 名称、业务映射、原生 IPv6 条目；核验 NSS 回环解析 |
| 系统时区 | `timedatectl set-timezone`、`/etc/localtime`、原有 `/etc/timezone` | 使用当前系统 tzdata；保留 NTP、LocalRTC 模式及账单计划独立时区 |
| OpenList | 安装标记指向的当前 `config.json` 的 `listen` 和 `openlist-lite` 服务状态 | 验证安装实例、程序及服务单元身份；保留当前账号、用户名、密码哈希和数据 |
| 证书 | `/etc/ssl/reality-site/fullchain.pem` 与 `privkey.pem` | 配对、有效期、当前域名核验；私钥强制 `0600`；保留 ACME 账户、cron、HTTP-01 配置 |
| Nginx | `/etc/nginx/reality-site/http.conf`、`stream.conf` 及本工具状态/入站模板中的相关字段 | 原生 `nginx -t`；仅在当前已运行时 reload；保留当前外部 SNI、迁移后端及其他业务文件 |
| 内核升级 | 已验证 GRUB 环境块的 `next_entry` | 只选择仍安装且启动材料完整的原内核，供下一次手动重启使用；不删除或卸载任何内核 |
| 内核清理 | 不提供反向包管理执行 | 保存确切内核包名、版本、架构、hold/auto 状态及启动证据，仅供审计 |

主机名恢复从**当前** hosts 正文追加缺失的回环映射，不覆盖成旧整份 hosts。原生命令执行后再次检查 hosts 和静态主机名文件；遇到同期新增映射时保留修改并停止。

时区恢复先验证 IANA 名称和系统 TZif 数据。不会用旧备份替换 `/usr/share/zoneinfo`，不会调用 `set-time`、`set-ntp` 或 `set-local-rtc`。如果原系统使用本地 RTC，`set-timezone` 原生同步 RTC 时间的行为仍然存在；这里保留的是原 RTC 模式。

OpenList 恢复不回放旧 `config.json` 的账户字段，不执行备份里的程序、安装器或 systemd 单元。历史程序或服务单元身份与当前不一致时停止。监听端口变化若涉及正在使用的 Nginx 后端依赖，也停止并提示先明确调整依赖。

证书恢复使用临时私有目录进行标准 TLS/openssl 离线检查，退出时清理。过期、尚未生效、不配对或域名不匹配的旧证书不能恢复。证书只写回本工具固定安装路径；不回放 ACME 的账户、DNS API 凭据、reloadcmd 或 cron。

Nginx 恢复只接受可完整表示的受管模板。外部配置图只保存身份指纹作为并发依赖证据，不复制回来，也不执行旧 Nginx 指令。恢复使用 OpenList 的当前实际监听和当前外部 SNI 映射；不会再次迁移现有业务来腾出候选端口。当前服务停止时只检查语法，不启动或 enable。

存在于磁盘、但未在活动配置图中引用的受管文件仅供审计，不能当作实际运行来源恢复。恢复还核对 Nginx 的原生 systemd 启动和编译默认配置路径；自定义 `-c/-p`、启动包装器或默认路径不同的实例会明确停止，不向闲置的默认配置文件写入候选。

Nginx/证书写入后的语法或 reload 失败时，仅尝试回退仍与本次候选一致的自有文件。文件已被其他程序改变时，CAS 拒绝覆盖，协调器保留未决记录及恢复前快照。

## 内核恢复的准确含义

内核升级的恢复是“下一次手动重启选择仍安装的原内核”，不是撤销整个 apt 事务。当前运行内核继续运行，新内核也保留。候选必须有匹配的已安装 Debian image 包、镜像、initramfs、modules 索引及唯一的非 recovery GRUB 菜单条目。

处理器还核对 GRUB 的一次性消费/清除逻辑、原环境变量、环境块所在介质和 `grub-probe` 的存储抽象层。已有其他 `next_entry`、LVM/RAID、未知文件系统、未知引导器或不唯一的自定义菜单时停止。不会猜测菜单序号，不调用 `update-grub` 去重建当前管理员的启动配置，不自动重启。

已被 `purge` 的软件包不能凭 JSON 元数据恢复镜像、initramfs、modules 和包脚本。内核清理备份因此明确标为“仅审计”，不呈现一个虚假的恢复成功结果。要重新安装缺失包，应另走可信官方包的原生安装流程并重新审阅实际事务。

首次安装前的 OpenList、首次申请前的证书、仅有 HTTP-01 或没有完整入口的 Nginx 备份，同样标为仅审计。它们不触发卸载、删除新账号、删除证书、移除 ACME 或撤销现有端口复用业务。

## 隔离验证

```powershell
python -B -m unittest test_host_restore test_backup_restore
```

`test_host_restore.py` 只使用临时 `Paths` 和拒绝未知命令的假 runner；不连接 VPS、不运行真实 systemctl、apt 或 GRUB 命令。覆盖主机归属、确认期间变化、hosts/时区并发修改、未知模板、外部端口冲突、SNI 和业务保留、Nginx 回退、当前账户保留、无安装材料、旧证书失效以及一次性内核选择。

Windows 无法表达完整 POSIX `0600`；私钥实际权限的完整写入案例仅在 Linux 运行。其他平台仍检查候选始终使用 `0600`，不会为了让 Windows 测试通过而放宽生产权限核验。

## 原生命令参考

命令语义对照 Debian 官方包手册：

- [hostnamectl](https://manpages.debian.org/trixie/systemd/hostnamectl.1.en.html)
- [timedatectl](https://manpages.debian.org/trixie/systemd/timedatectl.1.en.html)
- [grub-reboot](https://manpages.debian.org/trixie/grub2-common/grub-reboot.8.en.html)
- [grub-probe](https://manpages.debian.org/trixie/grub-common/grub-probe.8.en.html)
