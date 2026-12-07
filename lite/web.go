package main

import (
	"crypto/rand"
	"crypto/sha256"
	"embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"html/template"
	"io"
	"io/fs"
	"mime"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strings"
	"sync"
	"time"
)

//go:embed web/*
var webFiles embed.FS

// 同一份模板按登录状态输出页面；游客只能收到登录表单，不能拿到文件页或资料页 HTML。
var pageTemplate = template.Must(template.ParseFS(webFiles, "web/index.html"))

const sessionCookie = "openlist_session"

type Session struct {
	Username string
	Version  uint64
	Expires  time.Time
	Created  time.Time
	Order    uint64
}

type rateBucket struct {
	Count   int
	Expires time.Time
}

type App struct {
	cfg             Config
	store           *Store
	static          http.Handler
	authSlot        chan struct{}
	requests        chan struct{}
	mu              sync.Mutex
	sessions        map[[32]byte]Session
	rates           map[string]rateBucket
	global          rateBucket
	dummy           Account
	sessionSequence uint64
}

func newApp(cfg Config, store *Store) *App {
	cfg.GuestEnabled = false
	assets, _ := fs.Sub(webFiles, "web")
	// A fixed, non-secret dummy account makes unknown usernames perform the same KDF.
	salt := base64.RawURLEncoding.EncodeToString(make([]byte, 16))
	hash := base64.RawURLEncoding.EncodeToString(make([]byte, 32))
	return &App{
		cfg: cfg, store: store, static: http.FileServer(http.FS(assets)),
		authSlot: make(chan struct{}, 1), requests: make(chan struct{}, 16),
		sessions: make(map[[32]byte]Session), rates: make(map[string]rateBucket),
		dummy: Account{Salt: salt, Hash: hash, Iterations: passwordIterations},
	}
}

func (a *App) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "same-origin")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
	select {
	case a.requests <- struct{}{}:
		defer func() { <-a.requests }()
	default:
		response(w, 429, "Too many requests", nil)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead && !a.originAllowed(r) {
		response(w, 403, "Invalid request origin", nil)
		return
	}
	if strings.HasPrefix(r.URL.Path, "/api/") {
		w.Header().Set("Cache-Control", "no-store")
		a.api(w, r)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		response(w, 405, "Method not allowed", nil)
		return
	}
	switch r.URL.Path {
	case "/@login":
		a.page(w, r, "login", false)
	case "/", "/@manage", "/@manage/", "/@manage/profile":
		// 页面入口和接口使用同一套服务端会话检查，不依赖浏览器隐藏元素来保护内容。
		w.Header().Set("Cache-Control", "no-store")
		if _, ok := a.authenticated(r); !ok {
			a.clearCookie(w, r)
			http.Redirect(w, r, "/@login", http.StatusFound)
			return
		}
		if r.URL.Path == "/@manage" || r.URL.Path == "/@manage/" {
			http.Redirect(w, r, "/@manage/profile", http.StatusFound)
			return
		}
		view := "home"
		if r.URL.Path == "/@manage/profile" {
			view = "profile"
		}
		a.page(w, r, view, true)
	case "/app.js", "/style.css", "/logo.svg", "/corner-top.svg", "/corner-bottom.svg":
		w.Header().Set("Cache-Control", "public, max-age=3600")
		a.static.ServeHTTP(w, r)
	default:
		http.NotFound(w, r)
	}
}

func (a *App) page(w http.ResponseWriter, r *http.Request, view string, authenticated bool) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	if r.Method == http.MethodHead {
		return
	}
	_ = pageTemplate.Execute(w, struct {
		View          string
		Authenticated bool
		SiteTitle     string
		AssetVersion  string
	}{view, authenticated, a.cfg.SiteTitle, buildVersion})
}

func (a *App) api(w http.ResponseWriter, r *http.Request) {
	switch r.Method + " " + r.URL.Path {
	case "GET /api/public/settings":
		response(w, 200, "success", map[string]string{
			"site_title": a.cfg.SiteTitle, "logo": "/logo.svg", "favicon": "/logo.svg", "main_color": "#1890ff",
			"webauthn_login_enabled": "false", "sso_login_enabled": "false", "ldap_login_enabled": "false",
			"allow_registration": "false", "hide_files": "", "external_previews": "{}", "iframe_previews": "{}",
		})
	case "GET /api/public/init/status":
		response(w, 200, "success", map[string]bool{"initialized": true})
	case "GET /api/public/media_status":
		response(w, 200, "success", map[string]bool{"enabled": false})
	case "GET /api/public/archive_extensions":
		response(w, 200, "success", []string{})
	case "POST /api/auth/login", "POST /api/auth/login/hash":
		a.login(w, r)
	case "GET /api/me":
		user, ok := a.current(w, r)
		if ok {
			response(w, 200, "success", publicUser(user))
		}
	case "GET /api/auth/logout", "POST /api/auth/logout":
		if !a.originAllowed(r) {
			response(w, 403, "Invalid request origin", nil)
			return
		}
		a.mu.Lock()
		delete(a.sessions, sha256.Sum256([]byte(requestToken(r))))
		a.mu.Unlock()
		a.clearCookie(w, r)
		response(w, 200, "success", nil)
	case "POST /api/me", "PATCH /api/me":
		a.updateAccount(w, r)
	case "POST /api/fs/list":
		if _, ok := a.current(w, r); !ok {
			return
		}
		var req struct {
			Path     string `json:"path"`
			Password string `json:"password"`
			Page     int    `json:"page"`
			PerPage  int    `json:"per_page"`
			Refresh  bool   `json:"refresh"`
		}
		if !decodeRequest(w, r, &req) {
			return
		}
		if req.Path != "/" {
			response(w, 404, "Folder not found", nil)
			return
		}
		response(w, 200, "success", map[string]any{"content": []any{}, "total": 0, "readme": "", "header": "", "write": false, "provider": ""})
	default:
		response(w, 404, "Not found", nil)
	}
}

func response(w http.ResponseWriter, code int, message string, data any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(struct {
		Code    int    `json:"code"`
		Message string `json:"message"`
		Data    any    `json:"data"`
	}{code, message, data})
}

func decodeRequest(w http.ResponseWriter, r *http.Request, value any) bool {
	contentType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || contentType != "application/json" {
		response(w, 415, "Content-Type must be application/json", nil)
		return false
	}
	r.Body = http.MaxBytesReader(w, r.Body, 4096)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	err = decoder.Decode(value)
	if err == nil {
		if decoder.Decode(new(any)) != io.EOF {
			err = errors.New("unexpected trailing data")
		}
	}
	if err != nil {
		var tooBig *http.MaxBytesError
		if errors.As(err, &tooBig) {
			response(w, 413, "Request body is too large", nil)
		} else {
			response(w, 400, "Invalid request data", nil)
		}
		return false
	}
	return true
}

func (a *App) login(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Username string `json:"username"`
		Password string `json:"password"`
		OTP      string `json:"otp_code"`
	}
	if !decodeRequest(w, r, &req) {
		return
	}
	if validateUsername(req.Username) != nil || len(req.Password) > 128 {
		response(w, 401, "Invalid username or password", nil)
		return
	}
	if !a.beginAuth(w, r) {
		return
	}
	defer func() { <-a.authSlot }()
	user, exists := a.store.get(req.Username)
	if !exists {
		user = a.dummy
	}
	password := req.Password
	if r.URL.Path == "/api/auth/login" {
		password = staticHash(password)
	}
	valid := user.verifyStatic(password)
	if !exists || !valid {
		response(w, 401, "Invalid username or password", nil)
		return
	}
	token, err := a.issueSession(user)
	if err != nil {
		response(w, 429, "Too many active sessions", nil)
		return
	}
	a.mu.Lock()
	delete(a.rates, clientIP(r))
	a.mu.Unlock()
	http.SetCookie(w, &http.Cookie{
		Name: sessionCookie, Value: token, Path: "/", HttpOnly: true, Secure: a.secure(r),
		SameSite: http.SameSiteStrictMode, MaxAge: 12 * 3600,
	})
	response(w, 200, "success", map[string]string{"token": token})
}

func (a *App) beginAuth(w http.ResponseWriter, r *http.Request) bool {
	select {
	case a.authSlot <- struct{}{}:
	default:
		w.Header().Set("Retry-After", "1")
		response(w, 429, "Please retry in a moment", nil)
		return false
	}
	now, ip := time.Now(), clientIP(r)
	a.mu.Lock()
	defer a.mu.Unlock()
	for key, bucket := range a.rates {
		if !now.Before(bucket.Expires) {
			delete(a.rates, key)
		}
	}
	if !now.Before(a.global.Expires) {
		a.global = rateBucket{Expires: now.Add(time.Minute)}
	}
	bucket, exists := a.rates[ip]
	if a.global.Count >= 30 || bucket.Count >= 5 || (!exists && len(a.rates) >= 512) {
		<-a.authSlot
		w.Header().Set("Retry-After", "300")
		response(w, 429, "Too many sign-in attempts. Try again later.", nil)
		return false
	}
	if !exists {
		bucket.Expires = now.Add(5 * time.Minute)
	}
	bucket.Count++
	a.rates[ip] = bucket
	a.global.Count++
	return true
}

func clientIP(r *http.Request) string {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	peer, err := netip.ParseAddr(host)
	if err == nil && peer.IsLoopback() {
		if forwarded, err := netip.ParseAddr(r.Header.Get("X-Real-IP")); err == nil {
			return forwarded.Unmap().String()
		}
	}
	return host
}

func (a *App) issueSession(user Account) (string, error) {
	var random [32]byte
	if _, err := rand.Read(random[:]); err != nil {
		return "", err
	}
	token, now := base64.RawURLEncoding.EncodeToString(random[:]), time.Now()
	a.mu.Lock()
	defer a.mu.Unlock()
	count := 0
	var oldest [32]byte
	var oldestOrder uint64
	for key, session := range a.sessions {
		if !now.Before(session.Expires) {
			delete(a.sessions, key)
			continue
		}
		if session.Username == user.Username {
			count++
			if oldestOrder == 0 || session.Order < oldestOrder {
				oldest, oldestOrder = key, session.Order
			}
		}
	}
	if count >= 8 {
		delete(a.sessions, oldest)
	}
	if len(a.sessions) >= 128 {
		return "", errors.New("session capacity reached")
	}
	a.sessionSequence++
	a.sessions[sha256.Sum256([]byte(token))] = Session{
		Username: user.Username, Version: user.Version, Created: now, Expires: now.Add(12 * time.Hour),
		Order: a.sessionSequence,
	}
	return token, nil
}

func requestToken(r *http.Request) string {
	if token := r.Header.Get("Authorization"); token != "" {
		if strings.HasPrefix(token, "Bearer ") {
			token = strings.TrimPrefix(token, "Bearer ")
		}
		if len(token) > 128 {
			return "invalid"
		}
		return token
	}
	if cookie, err := r.Cookie(sessionCookie); err == nil {
		if len(cookie.Value) > 128 {
			return "invalid"
		}
		return cookie.Value
	}
	return ""
}

// authenticated 只验证真实账号会话；不存在游客身份回退。
// 页面调用时重定向到登录页，接口调用时由 current 返回 HTTP 401。
func (a *App) authenticated(r *http.Request) (Account, bool) {
	token := requestToken(r)
	if token == "" {
		return Account{}, false
	}
	key := sha256.Sum256([]byte(token))
	a.mu.Lock()
	session, ok := a.sessions[key]
	if ok && !time.Now().Before(session.Expires) {
		delete(a.sessions, key)
		ok = false
	}
	a.mu.Unlock()
	user, exists := a.store.get(session.Username)
	if !ok || !exists || user.Version != session.Version {
		return Account{}, false
	}
	return user, true
}

func (a *App) current(w http.ResponseWriter, r *http.Request) (Account, bool) {
	user, ok := a.authenticated(r)
	if !ok {
		a.clearCookie(w, r)
		response(w, 401, "Please sign in", nil)
	}
	return user, ok
}

func publicUser(user Account) map[string]any {
	return map[string]any{
		"id": user.ID, "username": user.Username, "role": user.Role, "base_path": "/", "permission": 0,
		"password": "", "sso_id": "", "disabled": false, "allow_ldap": false, "otp": false,
	}
}

func (a *App) updateAccount(w http.ResponseWriter, r *http.Request) {
	user, ok := a.current(w, r)
	if !ok {
		return
	}
	var req struct {
		Current string  `json:"current_password"`
		New     *string `json:"password"`
		Name    *string `json:"username"`
	}
	if !decodeRequest(w, r, &req) {
		return
	}
	if req.New == nil && req.Name == nil {
		response(w, 400, "No account changes requested", nil)
		return
	}
	newName := user.Username
	if req.Name != nil {
		if err := validateUsername(*req.Name); err != nil {
			response(w, 400, "Username must contain 1 to 64 bytes using letters, numbers, dot, underscore or hyphen", nil)
			return
		}
		newName = *req.Name
	}
	if req.New == nil && newName == user.Username {
		response(w, 400, "No account changes requested", nil)
		return
	}
	if len(req.Current) > 128 || (req.New != nil && validatePassword(*req.New) != nil) {
		response(w, 400, "New password must contain at least 12 characters and at most 128 bytes", nil)
		return
	}
	if !a.beginAuth(w, r) {
		return
	}
	defer func() { <-a.authSlot }()
	// Refresh after acquiring the auth slot in case another password change completed.
	latest, exists := a.store.get(user.Username)
	if !exists || latest.Version != user.Version {
		response(w, 401, "Please sign in", nil)
		return
	}
	if !latest.verifyStatic(staticHash(req.Current)) {
		response(w, 401, "Current password is incorrect", nil)
		return
	}
	if err := a.store.updateAccount(user.Username, latest.Version, newName, req.New); err != nil {
		if errors.Is(err, errUsernameTaken) {
			response(w, 409, "Username is already in use", nil)
		} else if errors.Is(err, errAccountChanged) {
			response(w, 401, "Please sign in", nil)
		} else {
			response(w, 500, "Could not save the account", nil)
		}
		return
	}
	a.mu.Lock()
	for key, session := range a.sessions {
		if session.Username == user.Username {
			delete(a.sessions, key)
		}
	}
	delete(a.rates, clientIP(r))
	a.mu.Unlock()
	a.clearCookie(w, r)
	response(w, 200, "success", nil)
}

func (a *App) clearCookie(w http.ResponseWriter, r *http.Request) {
	http.SetCookie(w, &http.Cookie{Name: sessionCookie, Value: "", Path: "/", MaxAge: -1, HttpOnly: true, Secure: a.secure(r), SameSite: http.SameSiteStrictMode})
}

func (a *App) secure(r *http.Request) bool {
	if strings.HasPrefix(a.cfg.PublicURL, "https://") || r.TLS != nil {
		return true
	}
	host, _, _ := net.SplitHostPort(r.RemoteAddr)
	peer, _ := netip.ParseAddr(host)
	return peer.IsLoopback() && r.Header.Get("X-Forwarded-Proto") == "https"
}

func (a *App) originAllowed(r *http.Request) bool {
	origin := r.Header.Get("Origin")
	if origin == "" {
		return true
	}
	u, err := url.Parse(origin)
	if err != nil || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Path != "" || (u.Scheme != "http" && u.Scheme != "https") {
		return false
	}
	expected := a.cfg.PublicURL
	if expected == "" {
		scheme := "http"
		if a.secure(r) {
			scheme = "https"
		}
		expected = scheme + "://" + r.Host
	}
	return strings.EqualFold(origin, expected)
}

type countedConn struct {
	net.Conn
	once    sync.Once
	release func()
}

func (c *countedConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(c.release)
	return err
}
