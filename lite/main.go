package main

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

const buildVersion = "1.0.1"

type Config struct {
	Listen    string `json:"listen"`
	SiteTitle string `json:"site_title"`
	PublicURL string `json:"public_url"`
	// 保留旧配置字段以便原位升级；精简站点统一要求登录，此开关不再允许放行游客。
	GuestEnabled bool `json:"guest_enabled"`
	MaxUsers     int  `json:"max_users"`
}

func defaultConfig() Config {
	return Config{Listen: "127.0.0.1:5244", SiteTitle: "OpenList", GuestEnabled: false, MaxUsers: 32}
}

func main() {
	if err := command(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "openlist-lite:", err)
		os.Exit(1)
	}
}

func command(args []string) error {
	if len(args) == 0 {
		fmt.Println("openlist-lite init|serve|useradd|passwd|version [--data DIR]")
		return nil
	}
	name := args[0]
	if name == "version" {
		fmt.Println("openlist-lite", buildVersion)
		return nil
	}
	if name != "init" && name != "serve" && name != "useradd" && name != "passwd" {
		return fmt.Errorf("unknown command %q", name)
	}
	flags := flag.NewFlagSet(name, flag.ContinueOnError)
	data := flags.String("data", "./data", "account and configuration directory")
	username := flags.String("username", "admin", "local account name")
	fromStdin := flags.Bool("password-stdin", false, "read a password from standard input")
	listen := flags.String("listen", "", "override loopback listen address")
	siteURL := flags.String("site-url", "", "public HTTPS URL (for init)")
	if err := flags.Parse(args[1:]); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return nil
		}
		return err
	}
	if flags.NArg() != 0 {
		return errors.New("unexpected positional arguments")
	}
	if err := os.MkdirAll(*data, 0700); err != nil {
		return err
	}
	lock, err := lockData(filepath.Join(*data, "process.lock"))
	if err != nil {
		return fmt.Errorf("data directory is busy; stop openlist-lite before changing accounts: %w", err)
	}
	defer lock.Close()
	configPath := filepath.Join(*data, "config.json")
	userPath := filepath.Join(*data, "users.json")
	if name == "init" {
		if _, err := os.Stat(userPath); err == nil {
			return errors.New("already initialized; use passwd to reset a password")
		} else if !errors.Is(err, os.ErrNotExist) {
			return err
		}
		cfg := defaultConfig()
		cfg.PublicURL = *siteURL
		if *listen != "" {
			cfg.Listen = *listen
		}
		if err := validateConfig(&cfg); err != nil {
			return err
		}
		password, err := commandPassword(*fromStdin)
		if err != nil {
			return err
		}
		store := newStore(userPath, cfg.MaxUsers)
		if err := store.add(*username, password, 2); err != nil {
			return err
		}
		if err := saveJSON(configPath, cfg); err != nil {
			return err
		}
		fmt.Printf("Initialized account: %s\n", *username)
		if !*fromStdin {
			fmt.Printf("Initial password: %s\n", password)
		}
		return nil
	}
	cfg, err := loadConfig(configPath)
	if err != nil {
		return fmt.Errorf("run init first: %w", err)
	}
	if *listen != "" {
		cfg.Listen = *listen
	}
	if err := validateConfig(&cfg); err != nil {
		return err
	}
	store, err := loadStore(userPath, cfg.MaxUsers)
	if err != nil {
		return err
	}
	if name == "useradd" || name == "passwd" {
		password, err := commandPassword(*fromStdin)
		if err != nil {
			return err
		}
		if name == "useradd" {
			err = store.add(*username, password, 0)
		} else {
			err = store.changePassword(*username, password)
		}
		if err != nil {
			return err
		}
		fmt.Printf("Updated account: %s\n", *username)
		if !*fromStdin {
			fmt.Printf("New password: %s\n", password)
		}
		return nil
	}
	return serve(cfg, store)
}

func commandPassword(fromStdin bool) (string, error) {
	if !fromStdin {
		var value [18]byte
		if _, err := rand.Read(value[:]); err != nil {
			return "", err
		}
		return base64.RawURLEncoding.EncodeToString(value[:]), nil
	}
	value, err := io.ReadAll(io.LimitReader(os.Stdin, 257))
	if err != nil {
		return "", err
	}
	password := strings.TrimSuffix(strings.TrimSuffix(string(value), "\n"), "\r")
	return password, validatePassword(password)
}

func loadConfig(path string) (Config, error) {
	cfg := defaultConfig()
	if err := readJSON(path, &cfg); err != nil {
		return cfg, err
	}
	legacyGuest := cfg.GuestEnabled
	if err := validateConfig(&cfg); err != nil {
		return cfg, err
	}
	// 旧版安装可能显式写入 true。启动时原子迁移为 false，并保留账号、端口和站点设置。
	// 迁移写入失败时拒绝启动，不使用旧版的游客权限继续提供内容。
	if legacyGuest {
		if err := saveJSON(path, cfg); err != nil {
			return cfg, fmt.Errorf("could not disable legacy guest access: %w", err)
		}
	}
	return cfg, nil
}

func validateConfig(cfg *Config) error {
	// 即使调用方直接构造配置或沿用旧字段，也不能重新开启游客内容访问。
	cfg.GuestEnabled = false
	address, err := netip.ParseAddrPort(cfg.Listen)
	if err != nil || !address.Addr().IsLoopback() {
		return errors.New("listen must be a literal loopback IP, such as 127.0.0.1:5244")
	}
	if cfg.MaxUsers < 1 || cfg.MaxUsers > 64 {
		return errors.New("max_users must be between 1 and 64")
	}
	if strings.TrimSpace(cfg.SiteTitle) == "" || len(cfg.SiteTitle) > 100 {
		return errors.New("site_title must contain 1 to 100 bytes")
	}
	if cfg.PublicURL != "" {
		u, err := url.Parse(cfg.PublicURL)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
			return errors.New("public_url must be a complete HTTP(S) origin without a path")
		}
		cfg.PublicURL = strings.TrimRight(cfg.PublicURL, "/")
	}
	return nil
}

func serve(cfg Config, store *Store) error {
	listener, err := net.Listen("tcp", cfg.Listen)
	if err != nil {
		return err
	}
	app := newApp(cfg, store)
	server := &http.Server{
		Handler: app, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second,
		WriteTimeout: 15 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192,
		ErrorLog: log.New(os.Stderr, "http: ", log.LstdFlags),
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	finished := make(chan struct{})
	go func() {
		select {
		case <-ctx.Done():
			shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			if err := server.Shutdown(shutdown); err != nil {
				_ = server.Close()
			}
		case <-finished:
		}
	}()
	log.Printf("openlist-lite %s listening on %s", buildVersion, listener.Addr())
	err = server.Serve(&limitedListener{Listener: listener, slots: make(chan struct{}, 64)})
	close(finished)
	if errors.Is(err, http.ErrServerClosed) {
		return nil
	}
	return err
}

type limitedListener struct {
	net.Listener
	slots chan struct{}
}

func (l *limitedListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		select {
		case l.slots <- struct{}{}:
			return &countedConn{Conn: conn, release: func() { <-l.slots }}, nil
		default:
			_ = conn.Close()
		}
	}
}
