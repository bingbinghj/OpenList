//go:build windows

package main

import (
	"os"
	"syscall"
	"unsafe"
)

// 只在用户粘贴一次性会话代码时关闭控制台回显。代码不会作为子进程参数，
// 也不会写入报告或日志；读完立即恢复原模式，不改变用户长期终端设置。
func maskConsoleInput() func() {
	kernel := syscall.NewLazyDLL("kernel32.dll")
	getMode, setMode := kernel.NewProc("GetConsoleMode"), kernel.NewProc("SetConsoleMode")
	var previous uint32
	handle := os.Stdin.Fd()
	ok, _, _ := getMode.Call(handle, uintptr(unsafe.Pointer(&previous)))
	if ok == 0 {
		return func() {}
	}
	ok, _, _ = setMode.Call(handle, uintptr(previous&^0x0004))
	if ok == 0 {
		return func() {}
	}
	return func() { setMode.Call(handle, uintptr(previous)) }
}
