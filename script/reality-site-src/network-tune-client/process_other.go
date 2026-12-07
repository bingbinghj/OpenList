//go:build !windows

package main

import "os/exec"

// 其他系统只用于源代码/解析器回归；正式交付是 Windows 可执行文件。
func hideChildWindow(command *exec.Cmd) {}
