package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/hmac"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"os/signal"
	"runtime"
	"time"
)

type Report struct {
	Protocol      int            `json:"protocol"`
	ClientVersion string         `json:"client_version"`
	IperfVersion  string         `json:"iperf_version"`
	Routes        []RouteInfo    `json:"routes,omitempty"`
	Results       []Result       `json:"results"`
	Summary       map[string]any `json:"summary,omitempty"`
	Completed     bool           `json:"completed"`
	Error         string         `json:"error,omitempty"`
}

func writeReport(path string, report Report) error {
	encoded, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	// 报告只包含工具版本、实际路由与测速指标，完全不序列化 Bootstrap、
	// HMAC 密钥、签名或一次性代码；报表不能再次开启测速会话。
	return os.WriteFile(path, append(encoded, '\n'), 0o600)
}

func capabilities() (bool, bool) {
	ipv4, ipv6 := false, false
	interfaces, err := net.Interfaces()
	if err != nil {
		return false, false
	}
	for _, iface := range interfaces {
		if iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagLoopback != 0 {
			continue
		}
		addresses, err := iface.Addrs()
		if err != nil {
			continue
		}
		for _, address := range addresses {
			ip, _, err := net.ParseCIDR(address.String())
			if err != nil || ip.IsLoopback() || ip.IsUnspecified() {
				continue
			}
			if ip.To4() != nil {
				ipv4 = true
			} else if ip.IsGlobalUnicast() && !ip.IsPrivate() {
				ipv6 = true
			}
		}
	}
	return ipv4, ipv6
}

func progress(writer io.Writer, plan Case, result Result) {
	label := fmt.Sprintf("IPv%d %s %s", plan.Family, plan.Kind, plan.Direction)
	if !result.Success {
		fmt.Fprintf(writer, "  %s：失败，%s\n", label, result.Error)
		return
	}
	if result.Ping != nil {
		fmt.Fprintf(writer, "  %s：平均 %.2f ms，P95 %.2f ms，丢包 %.2f%%\n", label, result.Ping.MeanMS, result.Ping.P95MS, result.Ping.LossPercent)
		return
	}
	if result.Iperf != nil {
		fmt.Fprintf(writer, "  %s：实际接收 %.2f Mbps", label, result.Iperf.ReceiverBPS/1e6)
		if result.Iperf.Retransmits != nil {
			fmt.Fprintf(writer, "，重传 %d", *result.Iperf.Retransmits)
		}
		if result.Iperf.LossPercent != nil {
			fmt.Fprintf(writer, "，丢包 %.2f%%，抖动 %.2f ms", *result.Iperf.LossPercent, *result.Iperf.JitterMS)
		}
		fmt.Fprintln(writer)
	}
}

type completedCase struct {
	descriptor string
	result     Result
	resubmits  int
}

func runSession(ctx context.Context, control *Control, iperf string, writer io.Writer, report *Report) error {
	return runSessionWithRunner(ctx, control, iperf, writer, report, executeCase)
}

// Runner 只作为本机测试注入点；正式程序永远使用 executeCase 生成受限命令。
// 缓存的是完整 Result 和任务描述摘要，不缓存原始 iperf 输出或会话密钥。
// 控制响应丢失时允许重报同一缓存，但不能重做测试或修改已上报结果。
func runSessionWithRunner(ctx context.Context, control *Control, iperf string, writer io.Writer, report *Report, runner func(context.Context, string, Case) Result) error {
	ipv4, ipv6 := capabilities()
	if err := control.join(ctx, report.IperfVersion, ipv4, ipv6); err != nil {
		return err
	}
	seen := map[string]completedCase{}
	lastWait := time.Time{}
	for {
		if ctx.Err() != nil {
			return fmt.Errorf("测速已取消")
		}
		if control.serverEpoch+int64(time.Since(control.synchronized)/time.Second) >= control.bootstrap.Expires {
			return fmt.Errorf("测速会话已到时限")
		}
		next, err := control.next(ctx)
		if err != nil {
			return err
		}
		switch next.State {
		case "wait":
			if time.Since(lastWait) > 20*time.Second {
				fmt.Fprintln(writer, "VPS 正在计算或准备下一轮测试……")
				lastWait = time.Now()
			}
			wait := time.Duration(next.RetryAfterMS) * time.Millisecond
			if wait < time.Second {
				wait = time.Second
			}
			if wait > 5*time.Second {
				wait = 5 * time.Second
			}
			select {
			case <-ctx.Done():
				return fmt.Errorf("测速已取消")
			case <-time.After(wait):
			}
		case "case":
			encoded, _ := json.Marshal(next.Case)
			descriptor := digest(encoded)
			if previous, exists := seen[next.Case.ID]; exists {
				if previous.descriptor != descriptor {
					return fmt.Errorf("服务端更改了已执行测试的描述，已停止重复执行")
				}
				if previous.resubmits >= 5 {
					return fmt.Errorf("服务端连续重复已完成任务，缓存重报次数已达上限")
				}
				fmt.Fprintln(writer, "服务端重发同一任务，正在重报已缓存结果；不会再次测速。")
				if err := control.submit(ctx, previous.result); err != nil {
					return err
				}
				previous.resubmits++
				seen[next.Case.ID] = previous
				continue
			}
			// 完整双栈 baseline 28 + ABBA 32 + candidate 28 + fallback 28
			// 共 116 个唯一任务。上限 128 留出受限余量；同 ID 的缓存
			// 重报在上面的分支处理，不占用新的任务配额。
			if len(seen) >= 128 {
				return fmt.Errorf("测试数量超过本次会话的上限")
			}
			fmt.Fprintf(writer, "正在测量 %s：IPv%d / %s / %s / %d 流……\n", next.Case.Phase, next.Case.Family, next.Case.Kind, next.Case.Direction, next.Case.Streams)
			remaining := time.Duration(control.bootstrap.Expires-control.serverEpoch)*time.Second - time.Since(control.synchronized)
			if remaining <= 0 {
				return fmt.Errorf("测速会话已到时限，未启动新的测试")
			}
			caseCtx, stopCase := context.WithTimeout(ctx, remaining)
			result := runner(caseCtx, iperf, *next.Case)
			stopCase()
			// 在首次提交前缓存；就算服务端收到结果后响应断线，恢复时
			// 也只能提交原来的同一 JSON 内容。报告每个 ID 只写一条。
			seen[next.Case.ID] = completedCase{descriptor: descriptor, result: result}
			report.Results = append(report.Results, result)
			progress(writer, *next.Case, result)
			if ctx.Err() != nil {
				return fmt.Errorf("测速已取消")
			}
			if err := control.submit(ctx, result); err != nil {
				return err
			}
		case "done":
			report.Completed, report.Summary = true, next.Summary
			fmt.Fprintln(writer, "VPS 的测试、调优评估和清理流程已结束。")
			if next.Message != "" {
				fmt.Fprintln(writer, safeError(fmt.Errorf("%s", next.Message)))
			}
			if len(next.Summary) > 0 {
				encoded, _ := json.MarshalIndent(next.Summary, "", "  ")
				fmt.Fprintln(writer, string(encoded))
			}
			return nil
		case "error":
			if next.Message == "" {
				return fmt.Errorf("VPS 终止了本次调优流程")
			}
			return fmt.Errorf("VPS：%s", safeError(fmt.Errorf("%s", next.Message)))
		}
	}
}

func selfTest(writer io.Writer) error {
	ping, err := parsePing([]byte("Reply: time=20ms\nReply: time=21ms\nReply: time=22ms\nReply: time<1ms\nMinimum = 0ms, Maximum = 22ms, Average = 15ms\n"), 4)
	if err != nil || ping.Received != 4 || ping.P95MS != 22 {
		return fmt.Errorf("ICMP 解析器自检失败")
	}
	// RFC 4231 测试向量 1：独立于会话格式核对 HMAC-SHA256 基础实现。
	key := bytes.Repeat([]byte{0x0b}, 20)
	expected, _ := hex.DecodeString("b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7")
	actual, _ := hex.DecodeString(sign(key, "Hi There"))
	if !hmac.Equal(expected, actual) {
		return fmt.Errorf("HMAC 自检失败")
	}
	fmt.Fprintln(writer, "自检通过：ICMP 样本解析、HMAC-SHA256；未发送测速流量。")
	return nil
}

func run(arguments []string, input io.Reader, output io.Writer) (resultCode int, interactive bool) {
	options := flag.NewFlagSet("network-tune-client", flag.ContinueOnError)
	options.SetOutput(output)
	iperfPath := options.String("iperf", "", "iperf3.exe 完整路径；默认查找程序目录、PATH、D:\\iperf3")
	sessionFile := options.String("session-file", "", "读取一次性会话代码文件；不接受密钥命令行参数")
	reportPath := options.String("report", "", "测速报告 JSON 输出路径")
	confirmDirect := options.Bool("confirm-direct", false, "已明确核实联通直连，允许未知或虚拟网卡路由")
	version := options.Bool("version", false, "显示版本")
	check := options.Bool("self-test", false, "运行不发送网络流量的自检")
	noPause := options.Bool("no-pause", false, "交互完成后立即退出，不等待回车")
	options.Usage = func() {
		fmt.Fprintln(output, "Win11 ↔ VPS 网络测试配套程序\n运行 VPS 的测试菜单，复制一次性会话代码，在这里隐藏粘贴。\n程序使用现有 iperf3.exe，不修改 Windows 网络、路由或 DNS。")
		fmt.Fprintln(output)
		options.PrintDefaults()
	}
	if err := options.Parse(arguments); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0, false
		}
		return 2, false
	}
	if options.NArg() != 0 {
		fmt.Fprintln(output, "不接受位置参数或命令字符串。")
		return 2, false
	}
	if *version {
		fmt.Fprintln(output, ClientVersion)
		return 0, false
	}
	if *check {
		if err := selfTest(output); err != nil {
			fmt.Fprintln(output, err)
			return 1, false
		}
		return 0, false
	}
	if runtime.GOOS != "windows" || runtime.GOARCH != "amd64" {
		fmt.Fprintln(output, "正式测速客户端仅支持 Win11 amd64。")
		return 1, false
	}
	interactive = *sessionFile == "" && !*noPause
	fmt.Fprintln(output, "Win11 联通 ↔ VPS 测试客户端 "+ClientVersion)
	fmt.Fprintln(output, "请确保测试电脑经爱快直连联通宽带，关闭路由层 TUN/VPN；原生 iperf3 不使用系统 HTTP 代理。")
	tool, err := findIperf(*iperfPath)
	if err != nil {
		fmt.Fprintln(output, err)
		return 1, interactive
	}
	toolDescription, err := toolVersion(tool)
	if err != nil {
		fmt.Fprintln(output, err)
		return 1, interactive
	}
	fmt.Fprintln(output, "测速工具："+toolDescription)
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	var code string
	if *sessionFile != "" {
		file, err := os.Open(*sessionFile)
		if err != nil {
			fmt.Fprintln(output, "无法读取会话代码文件。")
			return 1, interactive
		}
		info, statErr := file.Stat()
		if statErr != nil || !info.Mode().IsRegular() || info.Size() > 16384 {
			file.Close()
			fmt.Fprintln(output, "会话代码必须是大小受限的普通文件。")
			return 1, interactive
		}
		raw, readErr := readLimited(file, 16384)
		file.Close()
		if readErr != nil {
			fmt.Fprintln(output, "会话代码文件过大或不可读取。")
			return 1, interactive
		}
		code = string(raw)
	} else {
		fmt.Fprint(output, "粘贴 VPS 显示的一次性会话代码，然后按回车（输入不回显）：")
		restore := maskConsoleInput()
		type inputResult struct {
			line string
			err  error
		}
		pending := make(chan inputResult, 1)
		go func() {
			reader := bufio.NewReader(io.LimitReader(input, 16385))
			line, err := reader.ReadString('\n')
			pending <- inputResult{line, err}
		}()
		var line string
		var readErr error
		select {
		case value := <-pending:
			line, readErr = value.line, value.err
		case <-ctx.Done():
			restore()
			fmt.Fprintln(output, "\n已取消会话代码输入。")
			return 1, false
		}
		restore()
		fmt.Fprintln(output)
		if readErr != nil && readErr != io.EOF {
			fmt.Fprintln(output, "读取会话代码失败。")
			return 1, interactive
		}
		code = line
	}
	bootstrap, err := decodeBootstrap(code)
	code = ""
	if err != nil {
		fmt.Fprintln(output, err)
		return 1, interactive
	}
	var addresses []string
	for _, endpoint := range bootstrap.Endpoints {
		parsed, _ := url.Parse(endpoint.URL)
		addresses = append(addresses, parsed.Hostname())
	}
	routes, err := confirmRoutes(addresses, *confirmDirect)
	if err != nil {
		fmt.Fprintln(output, err)
		return 1, interactive
	}
	for _, route := range routes {
		fmt.Fprintf(output, "直连路由核对：%s → %s / 下一跳 %s\n", route.Address, route.InterfaceAlias, route.NextHop)
	}
	control, err := newControl(bootstrap)
	bootstrap.Secret = ""
	if err != nil {
		fmt.Fprintln(output, err)
		return 1, interactive
	}
	defer control.close()
	report := Report{Protocol: ProtocolVersion, ClientVersion: ClientVersion, IperfVersion: toolDescription, Routes: routes}
	err = runSession(ctx, control, tool, output, &report)
	if err != nil {
		report.Error = safeError(err)
		control.abort("Windows client stopped")
		fmt.Fprintln(output, "本次测试未完整完成："+report.Error)
		resultCode = 1
	}
	path := *reportPath
	if path == "" {
		path = "network-tune-report-" + time.Now().Format("20060102-150405") + ".json"
	}
	if writeErr := writeReport(path, report); writeErr != nil {
		fmt.Fprintln(output, "报告保存失败，请确认输出目录可写。")
		resultCode = 1
	} else {
		fmt.Fprintln(output, "测速报告已保存："+path)
	}
	return resultCode, interactive
}

func main() {
	code, pause := run(os.Args[1:], os.Stdin, os.Stdout)
	if pause {
		fmt.Print("按回车关闭窗口……")
		bufio.NewReader(os.Stdin).ReadString('\n')
	}
	os.Exit(code)
}
