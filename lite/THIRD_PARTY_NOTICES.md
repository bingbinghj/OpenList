OpenList Lite 的登录背景 SVG、页面配色与布局参考来自 OpenList-Frontend v4.2.10。
该前端使用 MIT 许可证，原始许可与版权声明保留在 `third-party/OpenList-Frontend-MIT.txt`。

1.0.1 的登录页按该版本的 `src/pages/login/index.tsx`、`LoginBg.tsx`、主题设置和语言/主题图标重新对齐。输入框、按钮、圆角与明暗色板参考该前端锁定的 OpenListTeam/hope-ui 提交 `264b7511e37dc6e5a5fb8f67f8801d94a058a700`；该组件库的 MIT 许可保留在 `third-party/OpenList-HopeUI-MIT.txt`。运行时不加载此组件库、完整前端或外部脚本。

前端出处：<https://github.com/OpenListTeam/OpenList-Frontend>。
Logo 出处：<https://res.oplist.org/logo/logo.svg>。本项目仅将 OpenList 标志用于对应界面的识别，不主张其商标权，也不代表 OpenList 官方。

本目录的 Go 后端是独立实现的有限接口兼容服务，不导入或复制 OpenList Go 后端的软件包，不包含网盘驱动及其依赖。接口格式参考 OpenList v4.2.10 的公开接口。

具体版本、源码提交与资源 SHA-256 记录在 `third-party/provenance.json`。这是经过精简和修改的界面，不是未经修改的官方 OpenList 发行版。

安装入口 `../script/v4.sh` 根据 OpenListTeam/OpenList-Resource 的 `script/v4.sh` v1.4.0（2026-06-17）改造，原作者为 ILoveScratch 和 OpenList Dev Team。原脚本头部标明 MIT 许可，而上游资源仓库的根 LICENSE 为 AGPL-3.0；两处原始声明分别保留在 `third-party/OpenList-Resource-script-notice.txt` 和 `third-party/OpenList-Resource-AGPL-3.0.txt`。保留安装、更新、卸载、密码和管理菜单的组织方式及配色；改为调用本项目的 Lite 管理器和发行包，删除完整后端和 Docker 等安装流程。原始脚本来源及 SHA-256 同样记录在 `third-party/provenance.json`。

编译后的程序使用 Go 标准库，Go 的 BSD 许可证保留在 `third-party/Go-BSD.txt`。本仓库根目录保留 OpenList 上游的 AGPL-3.0 许可证，独立实现的 `lite/` 模块使用该目录中的 MIT 许可证。
