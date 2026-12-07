# Win11 联通 ↔ VPS 测试客户端

这是 `reality-site.sh` 的配套控制台程序。VPS 端生成一次性会话，客户端执行 IPv4/IPv6、TCP 单流/多流双向、UDP 双向和 ICMP 测量，并把真实结果送回 VPS 端。参数计算、候选复测、是否保留调优及 Swap 配置由 VPS 端负责。

程序使用 Windows 原生 `ping.exe` 和你已经安装的 `iperf3.exe`，不下载新的测速工具。运行 EXE 无需安装 Go。测速程序启动时保持主控制台显示进度，隐藏子进程窗口；结束后等待回车关闭。需要自动化退出时使用 `--no-pause`。

## 使用

1. 在 VPS 启动网络测试/调优菜单，保持该菜单运行。
2. 在 Win11 确认电脑经爱快直连联通宽带。关闭路由层的 TUN、VPN 和其他会改动实际路由的通道。
3. 双击 `network-tune-client-win-amd64.exe`。
4. 粘贴 VPS 显示的一次性会话代码，按回车。输入代码时不回显，代码不会写入测速报告。
5. 等待两端完成测量、候选复测和清理。程序输出实际接收速率、ICMP RTT、UDP 丢包/抖动与最终结果，并在当前目录保存 `network-tune-report-时间.json`。

程序先只读核对每个控制端点的 Windows 路由。发现常见 TUN/VPN 网卡或无法确认路由时停止；确实已自行核实直连时可显式传入 `--confirm-direct`。系统 HTTP 代理不会被控制通道采用，原生 iperf3 的实际路径仍由 Windows 路由决定，程序不会修改路由、网卡或 DNS。

默认按以下顺序寻找 iperf3：

1. 本程序所在目录中的 `iperf3.exe`。
2. `PATH` 中的 `iperf3.exe`。
3. `D:\iperf3\iperf3.exe`。

你的 `D:\iperf3` 是 Cygwin 版 iperf3，必须保留它原有的 `cygwin1.dll` 等 DLL。不要只复制一个 `iperf3.exe` 到其他目录。

在 PowerShell 也可指定现有程序：

```powershell
& '.\network-tune-client-win-amd64.exe' --iperf 'D:\iperf3\iperf3.exe'
```

一次性代码也可保存在文件中，再运行：

```powershell
& '.\network-tune-client-win-amd64.exe' --session-file '.\session-code.txt' --no-pause
```

会话代码文件包含临时 HMAC 密钥，只在当前短期测试使用。测试结束后删除该文件。程序不接受密钥命令行参数，不将代码作为子进程参数；报告不包含会话密钥、签名或可再次开启会话的能力。

## 测量与协议边界

- 服务端仅发送受限的结构化测试描述。客户端自行生成固定的 `ping.exe` / `iperf3.exe` 参数，不执行服务端提供的命令字符串。
- 每个测试 ID 只执行一次；服务端重发同一 ID/描述时重报原缓存结果，不再次消耗测速流量。同一 ID 的描述变化时停止。传输断线最多短重试三次，每次使用新 nonce；签名或已签名 HTTP 拒绝不重试。
- 任务阶段限定为 `baseline/algorithm/candidate/fallback/verify`。对端必须是属于同一 VPS 会话端点的公网单播 IP，不接受内网、回环或文档地址。
- Linux 服务端的算法标签不作为 Windows 的 `-C` 参数传入；Windows/Cygwin 不支持 Linux `TCP_CONGESTION`。
- ICMP 结果由每条回包解析，汇总行不会混入样本。`<1 ms` 只按 0.5 ms 近似处理；没有回包时不伪造 RTT。
- 固定请求 `--get-server-output`，用现代 `sum_received` 汇总统计实际交付吞吐；旧 UDP `sum` 含发送/接收歧义，不作为接收吞吐。字节数、时长、速率或丢包计数彼此矛盾时记录失败；重传、UDP 丢包或抖动缺失时不假定为零。
- UDP 报告的 `packets` 是实际 `lost_percent` 使用的包计数分母。iperf 版本可能用发送计数作为该分母，它与接收端的最后序号计数有时不同；客户端保留原丢包率并统一所用的真实计数，不混用两份汇总。
- 控制通道使用双向 HMAC-SHA256：密钥不以明文 Bearer、header 或 query 发送。响应验签通过后才读取计划和服务器时间。指标本身通过临时 HTTP 明文传输。
- Windows 墙钟不参与首个请求认证；加入后使用已验签的服务器时间加单调时间偏移。每个请求使用新的随机 nonce。

## 本地构建与检查

只依赖 Go 标准库，正式产物为 Windows amd64。源码测试可在其他平台运行；实际网络执行只支持 Windows。

```powershell
go test ./...
go vet ./...
go build -buildvcs=false -trimpath -ldflags='-s -w' -o dist/network-tune-client-win-amd64.exe .
& '.\dist\network-tune-client-win-amd64.exe' --version
& '.\dist\network-tune-client-win-amd64.exe' --self-test
& '.\dist\network-tune-client-win-amd64.exe' --help
```

`--self-test` 核对 ICMP 样本解析和 HMAC-SHA256 测试向量，不发送测速流量。完整 Go 测试另覆盖 iperf3 JSON 校验、地址/命令白名单、控制 HMAC、报告无会话能力、原生主程序参数等。
