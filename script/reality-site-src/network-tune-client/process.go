package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type boundedBuffer struct {
	bytes.Buffer
	limit int
}

var errDataLimit = errors.New("数据超过大小限制")

func (b *boundedBuffer) Write(value []byte) (int, error) {
	remaining := b.limit - b.Len()
	if remaining <= 0 {
		return 0, fmt.Errorf("工具输出超过限制")
	}
	if len(value) > remaining {
		b.Buffer.Write(value[:remaining])
		return remaining, fmt.Errorf("工具输出超过限制")
	}
	return b.Buffer.Write(value)
}

// 用参数数组直接启动程序，不经过 cmd.exe/PowerShell 拼接命令。Windows
// 平台只隐藏子进程窗口，主测速程序仍保留控制台以显示实时状态和错误。
func runCommand(ctx context.Context, executable string, args []string) ([]byte, []byte, error) {
	command := exec.CommandContext(ctx, executable, args...)
	hideChildWindow(command)
	stdout, stderr := &boundedBuffer{limit: maxToolOutput}, &boundedBuffer{limit: maxToolOutput}
	command.Stdout, command.Stderr = stdout, stderr
	err := command.Run()
	if ctx.Err() != nil {
		return stdout.Bytes(), stderr.Bytes(), fmt.Errorf("工具执行超过时限")
	}
	if stdout.Len() >= maxToolOutput || stderr.Len() >= maxToolOutput {
		return stdout.Bytes(), stderr.Bytes(), fmt.Errorf("工具输出超过限制")
	}
	return stdout.Bytes(), stderr.Bytes(), err
}

func executableFile(path string) (string, error) {
	resolved, err := filepath.Abs(path)
	if err != nil {
		return "", err
	}
	info, err := os.Stat(resolved)
	if err != nil || !info.Mode().IsRegular() {
		return "", fmt.Errorf("程序路径不是可读取的普通文件")
	}
	return resolved, nil
}

func findIperf(explicit string) (string, error) {
	if explicit != "" {
		return executableFile(explicit)
	}
	// 不下载测速二进制。Cygwin 版 iperf3 必须和它原有的 DLL 保持在一起。
	var candidates []string
	if executable, err := os.Executable(); err == nil {
		candidates = append(candidates, filepath.Join(filepath.Dir(executable), "iperf3.exe"))
	}
	if inPath, err := exec.LookPath("iperf3.exe"); err == nil {
		candidates = append(candidates, inPath)
	}
	candidates = append(candidates, `D:\iperf3\iperf3.exe`)
	for _, candidate := range candidates {
		if found, err := executableFile(candidate); err == nil {
			return found, nil
		}
	}
	return "", fmt.Errorf("没有找到 iperf3.exe；请保留 D:\\iperf3 中的程序和 DLL，或使用 --iperf 指定路径")
}

func toolVersion(executable string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	stdout, stderr, err := runCommand(ctx, executable, []string{"--version"})
	if err != nil {
		return "", fmt.Errorf("iperf3.exe 不能正常启动，请检查它依赖的 DLL")
	}
	text := strings.TrimSpace(string(append(stdout, stderr...)))
	if !strings.Contains(text, "iperf 3.") {
		return "", fmt.Errorf("指定程序没有返回 iperf3 版本")
	}
	line := strings.Split(text, "\n")[0]
	if len(line) > 180 {
		line = line[:180]
	}
	return strings.TrimSpace(line), nil
}

func iperfArgs(plan Case) ([]string, error) {
	if err := plan.Validate(); err != nil {
		return nil, err
	}
	if plan.Kind == "ping" {
		return nil, fmt.Errorf("ICMP 不能生成 iperf3 参数")
	}
	args := []string{"-" + strconv.Itoa(plan.Family), "-c", plan.Address, "-p", strconv.Itoa(plan.Port), "-J", "-P", strconv.Itoa(plan.Streams),
		"-t", strconv.Itoa(plan.Seconds), "-O", strconv.Itoa(plan.Omit), "--get-server-output", "--connect-timeout", "5000"}
	if plan.Direction == "download" {
		args = append(args, "-R")
	}
	if plan.Kind == "udp" {
		args = append(args, "-u", "-b", strconv.FormatUint(plan.Bitrate, 10), "-l", strconv.Itoa(plan.Payload))
	}
	// Algorithm 只是 Linux 服务端的受控试验标签。Windows/Cygwin 的
	// iperf3 不支持 Linux TCP_CONGESTION，绝不能给客户端盲加 -C。
	return args, nil
}

func executeCase(ctx context.Context, iperf string, plan Case) Result {
	result := Result{ID: plan.ID, Kind: plan.Kind, Family: plan.Family, Direction: plan.Direction}
	if err := plan.Validate(); err != nil {
		result.Error = safeError(err)
		return result
	}
	if plan.Kind == "ping" {
		pingPath, err := exec.LookPath("ping.exe")
		if err != nil {
			result.Error = "没有找到 Windows 原生 ping.exe"
			return result
		}
		timeout := time.Duration(plan.Count)*2500*time.Millisecond + 5*time.Second
		runCtx, cancel := context.WithTimeout(ctx, timeout)
		defer cancel()
		stdout, _, runErr := runCommand(runCtx, pingPath, []string{"-" + strconv.Itoa(plan.Family), "-n", strconv.Itoa(plan.Count), "-w", "2000", "-l", strconv.Itoa(plan.Payload), plan.Address})
		parsed, parseErr := parsePing(stdout, plan.Count)
		if parseErr != nil {
			result.Error = safeError(parseErr)
			return result
		}
		// Windows 部分丢包时退出码可能非零。保留真实样本和丢包；超时取消
		// 导致的截断则不能当作完整测量成功上报。
		if runErr != nil && runCtx.Err() != nil {
			result.Error = "ICMP 测试被取消或超过时限"
			return result
		}
		result.Ping, result.Success = parsed, true
		return result
	}
	args, err := iperfArgs(plan)
	if err != nil {
		result.Error = safeError(err)
		return result
	}
	runCtx, cancel := context.WithTimeout(ctx, time.Duration(plan.Seconds+plan.Omit+20)*time.Second)
	defer cancel()
	stdout, stderr, runErr := runCommand(runCtx, iperf, args)
	parsed, parseErr := parseIperf(stdout, plan)
	if runErr != nil {
		if parseErr != nil {
			result.Error = safeError(parseErr)
		} else {
			result.Error = "iperf3 进程未成功结束，未采用它的部分结果"
		}
		if len(stderr) > 0 && !strings.Contains(result.Error, "失败") {
			result.Error += "；请检查 iperf3 与服务端连通性"
		}
		return result
	}
	if parseErr != nil {
		result.Error = safeError(parseErr)
		return result
	}
	result.Iperf, result.Success = parsed, true
	return result
}

func readLimited(reader io.Reader, max int) ([]byte, error) {
	value, err := io.ReadAll(io.LimitReader(reader, int64(max+1)))
	if err != nil {
		return nil, err
	}
	if len(value) > max {
		return nil, errDataLimit
	}
	return value, nil
}
