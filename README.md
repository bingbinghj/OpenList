# OpenList Lite

用于小内存 VPS 的精简 OpenList 风格站点。登录页的布局、配色、输入框、按钮与图标对齐 OpenList-Frontend v4.2.10，保留主题切换和中英文界面。默认进入登录页，游客不能访问文件页、个人资料或目录接口；登录后可以查看空文件列表、修改用户名和密码、退出账号。

Go 后端独立实现，只使用标准库；页面资源内嵌在一个二进制中。没有注册、网盘驱动、文件上传下载、搜索索引、媒体处理、任务队列或 WebDAV。页面不显示不存在的文件操作。

## 一键安装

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

## 独立部署伪装站与 HTTPS

`script/reality-site.sh` 提供精简站点、acme.sh 证书和 Nginx SNI 入口的独立部署菜单。使用 root 运行：

```sh
curl -fL --retry 3 https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/reality-site.sh -o /root/reality-site.sh
sh /root/reality-site.sh
```

菜单 `1–4` 处理部署，`5` 查看状态；`6–8` 单独维护 Debian 官方内核。`9` 为已安装的 S-UI 面板、订阅绑定现有证书；`10/11` 收回或恢复面板直接公网监听。`12` 管理所选用户的自然月流量重置和到期延期，保留 UUID、密码、节点链接及额度；首次未来账期安装不提前清零，更新令牌保留原账本和停用状态。S-UI 首次证书或监听切换需官方应用重建，可能短暂断流；续期使用固定路径原生热加载。单文件可独立运行，详细步骤和公开维护源码见 [部署教程](script/reality-site-src/README.zh-CN.md)。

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
