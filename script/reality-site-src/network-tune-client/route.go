package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

type RouteInfo struct {
	Address        string `json:"address"`
	InterfaceAlias string `json:"interface_alias"`
	Description    string `json:"description"`
	NextHop        string `json:"next_hop"`
	Suspicious     bool   `json:"suspicious"`
	Error          string `json:"error,omitempty"`
}

func inspectRoute(address string) RouteInfo {
	result := RouteInfo{Address: address}
	ip := net.ParseIP(address)
	if ip == nil {
		result.Error = "无效 IP"
		return result
	}
	if runtime.GOOS != "windows" {
		result.Error = "路由核对仅支持 Windows"
		return result
	}
	powershell, err := exec.LookPath("powershell.exe")
	if err != nil {
		result.Error = "没有找到 Windows PowerShell"
		return result
	}
	canonical := ip.String()
	// address 已经 ParseIP 并重新格式化，只含数字、十六进制和冒号，无法
	// 注入 PowerShell 表达式。脚本仅读取路由/网卡，不修改接口、DNS 或路由。
	script := `$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; ` +
		`$taskRoute=Find-NetRoute -RemoteIPAddress '` + canonical + `' | Select-Object -Last 1; ` +
		`$taskAdapter=Get-NetAdapter -InterfaceIndex $taskRoute.InterfaceIndex -ErrorAction SilentlyContinue; ` +
		`[pscustomobject]@{interface_alias=$taskRoute.InterfaceAlias; description=$taskAdapter.InterfaceDescription; next_hop=$taskRoute.NextHop} | ConvertTo-Json -Compress`
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	stdout, _, runErr := runCommand(ctx, powershell, []string{"-NoProfile", "-NonInteractive", "-Command", script})
	if runErr != nil {
		result.Error = "无法读取测试对端的 Windows 路由"
		return result
	}
	var decoded struct {
		InterfaceAlias string `json:"interface_alias"`
		Description    string `json:"description"`
		NextHop        string `json:"next_hop"`
	}
	if json.Unmarshal(stdout, &decoded) != nil || decoded.InterfaceAlias == "" {
		result.Error = "Windows 路由返回格式不兼容"
		return result
	}
	result.InterfaceAlias, result.Description, result.NextHop = decoded.InterfaceAlias, decoded.Description, decoded.NextHop
	combined := strings.ToLower(result.InterfaceAlias + " " + result.Description)
	for _, keyword := range []string{"wintun", "wireguard", "openvpn", "tap-windows", "tailscale", "zerotier", "tun ", "tun-", "clash", "mihomo", "v2ray", "sing-box", "easytier"} {
		if strings.Contains(combined, keyword) {
			result.Suspicious = true
			break
		}
	}
	return result
}

func confirmRoutes(addresses []string, confirmed bool) ([]RouteInfo, error) {
	unique := map[string]bool{}
	var results []RouteInfo
	for _, address := range addresses {
		if unique[address] {
			continue
		}
		unique[address] = true
		info := inspectRoute(address)
		results = append(results, info)
		if (info.Suspicious || info.Error != "") && !confirmed {
			return results, fmt.Errorf("测试地址 %s 的直连路由尚未核实；请关闭 TUN/VPN，经联通和爱快直连后再运行；确已核实可使用 --confirm-direct", address)
		}
	}
	return results, nil
}
