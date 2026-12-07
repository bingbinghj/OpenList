//go:build !windows

package main

func maskConsoleInput() func() { return func() {} }
