package main

import (
	"crypto/sha256"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const testPassword = "Test-account-pass-2026!"

func fixture(t *testing.T) (*App, *Store) {
	t.Helper()
	s := newStore(filepath.Join(t.TempDir(), "users.json"), 32)
	if err := s.add("admin", testPassword, 2); err != nil {
		t.Fatal(err)
	}
	return newApp(defaultConfig(), s), s
}

func request(a *App, method, path, body, token string) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, "http://localhost"+path, strings.NewReader(body))
	r.RemoteAddr = "127.0.0.1:12345"
	if body != "" {
		r.Header.Set("Content-Type", "application/json")
	}
	if token != "" {
		r.Header.Set("Authorization", "Bearer "+token)
	}
	w := httptest.NewRecorder()
	a.ServeHTTP(w, r)
	return w
}

func payload(t *testing.T, w *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var body map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil {
		t.Fatal(err, w.Body.String())
	}
	return body
}

func loginToken(t *testing.T, a *App) string {
	return loginAs(t, a, "admin", testPassword)
}

func loginAs(t *testing.T, a *App, username, password string) string {
	t.Helper()
	body, _ := json.Marshal(map[string]string{"username": username, "password": staticHash(password)})
	w := request(a, "POST", "/api/auth/login/hash", string(body), "")
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	return payload(t, w)["data"].(map[string]any)["token"].(string)
}

func TestLoginHashLogoutAndPrivateData(t *testing.T) {
	a, _ := fixture(t)
	token := loginToken(t, a)
	w := request(a, "GET", "/api/me", "", token)
	if w.Code != 200 || payload(t, w)["data"].(map[string]any)["username"] != "admin" {
		t.Fatal(w.Code, w.Body.String())
	}
	for _, secret := range []string{testPassword, "password_hash", "password_version", "salt", "iterations"} {
		if strings.Contains(w.Body.String(), secret) {
			t.Fatal("private account data leaked:", secret)
		}
	}
	if request(a, "POST", "/api/auth/logout", "{}", token).Code != 200 || request(a, "GET", "/api/me", "", token).Code != 401 {
		t.Fatal("logout did not revoke token")
	}
}

func TestSecureCookieAndOrigin(t *testing.T) {
	a, _ := fixture(t)
	a.cfg.PublicURL = "https://cloud.example.com"
	r := httptest.NewRequest("POST", "http://cloud.example.com/api/auth/login", strings.NewReader(`{"username":"admin","password":"`+testPassword+`"}`))
	r.RemoteAddr = "127.0.0.1:12345"
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Origin", "https://cloud.example.com")
	w := httptest.NewRecorder()
	a.ServeHTTP(w, r)
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	cookie := w.Result().Cookies()[0]
	if !cookie.Secure || !cookie.HttpOnly || cookie.SameSite != http.SameSiteStrictMode || cookie.MaxAge != 43200 {
		t.Fatal("incorrect session cookie flags")
	}
	r = httptest.NewRequest("GET", "http://cloud.example.com/api/me", nil)
	r.AddCookie(cookie)
	w = httptest.NewRecorder()
	a.ServeHTTP(w, r)
	if w.Code != 200 {
		t.Fatal("cookie authentication failed")
	}
	for _, origin := range []string{"https://evil.example", "null", "https://cloud.example.com/path", "https://cloud.example.com.evil.example", "https://user@cloud.example.com"} {
		r := httptest.NewRequest("POST", "http://cloud.example.com/api/auth/login", strings.NewReader("{}"))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Origin", origin)
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal("foreign origin accepted", origin)
		}
	}
}

func TestPasswordChangeRevokesAllSessionsAndPersists(t *testing.T) {
	a, s := fixture(t)
	one, two := loginToken(t, a), loginToken(t, a)
	newPass := "Changed-test-password!"
	body, _ := json.Marshal(map[string]string{"current_password": testPassword, "password": newPass})
	w := request(a, "POST", "/api/me", string(body), one)
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	for _, token := range []string{one, two} {
		if request(a, "GET", "/api/me", "", token).Code != 401 {
			t.Fatal("old session survived password change")
		}
	}
	loaded, err := loadStore(s.path, 32)
	if err != nil {
		t.Fatal(err)
	}
	user, _ := loaded.get("admin")
	if !user.verifyStatic(staticHash(newPass)) || user.verifyStatic(staticHash(testPassword)) {
		t.Fatal("saved password is incorrect")
	}
	data, _ := os.ReadFile(s.path)
	if strings.Contains(string(data), testPassword) || strings.Contains(string(data), newPass) {
		t.Fatal("password stored in plaintext")
	}
}

func TestPasswordChangeNeedsCurrentPassword(t *testing.T) {
	a, _ := fixture(t)
	token := loginToken(t, a)
	w := request(a, "POST", "/api/me", `{"current_password":"wrong","password":"Valid-new-password!"}`, token)
	if w.Code != 401 || request(a, "GET", "/api/me", "", token).Code != 200 {
		t.Fatal("incorrect current password affected the account")
	}
	if request(a, "POST", "/api/me", `{"password":"Valid-new-password!","role":2}`, token).Code != 400 {
		t.Fatal("unexpected profile fields accepted")
	}
}

func TestAuthenticationRequiredAndRemovedFeatures(t *testing.T) {
	a, _ := fixture(t)
	// 旧配置 true 也不能打开游客接口；接口强制登录与配置迁移分别保护内容。
	a.cfg.GuestEnabled = true
	if request(a, "GET", "/api/me", "", "").Code != 401 || request(a, "POST", "/api/fs/list", `{"path":"/"}`, "").Code != 401 {
		t.Fatal("anonymous content access accepted")
	}
	token := loginToken(t, a)
	w := request(a, "POST", "/api/fs/list", `{"path":"/"}`, token)
	if w.Code != 200 || payload(t, w)["data"].(map[string]any)["total"] != float64(0) {
		t.Fatal("empty file list failed")
	}
	if request(a, "POST", "/api/fs/list", `{"path":"/../../etc"}`, token).Code != 404 {
		t.Fatal("unexpected folder exposed")
	}
	for _, path := range []string{"/api/auth/register", "/api/admin/storage/list", "/api/fs/put", "/api/fs/get", "/api/fs/remove", "/api/fs/search", "/api/task/upload", "/dav", "/s3", "/metrics", "/debug/pprof/", "/config.json", "/users.json", "/third-party/provenance.json"} {
		for _, auth := range []string{"", token} {
			if request(a, "GET", path, "", auth).Code != 404 || request(a, "POST", path, "{}", auth).Code == 200 {
				t.Fatal("removed route unexpectedly available:", path)
			}
		}
	}
}

func TestLoginLimitsAndExpiry(t *testing.T) {
	a, _ := fixture(t)
	for attempt := 0; attempt < 5; attempt++ {
		if request(a, "POST", "/api/auth/login", `{"username":"unknown","password":"incorrect"}`, "").Code != 401 {
			t.Fatal("unexpected failure status")
		}
	}
	if request(a, "POST", "/api/auth/login", `{"username":"unknown","password":"incorrect"}`, "").Code != 429 {
		t.Fatal("per-IP lock missing")
	}
	if len(a.authSlot) != 0 {
		t.Fatal("auth slot leaked after throttling")
	}
	a.rates["127.0.0.1"] = rateBucket{Count: 5, Expires: time.Now().Add(-time.Second)}
	token := loginToken(t, a)
	key := sha256.Sum256([]byte(token))
	session := a.sessions[key]
	session.Expires = time.Now().Add(-time.Second)
	a.sessions[key] = session
	if request(a, "GET", "/api/me", "", token).Code != 401 {
		t.Fatal("expired session accepted")
	}
	a.global = rateBucket{Count: 30, Expires: time.Now().Add(time.Minute)}
	if request(a, "POST", "/api/auth/login", `{"username":"admin","password":"incorrect"}`, "").Code != 429 {
		t.Fatal("global auth limit missing")
	}
}

func TestAuthAndRequestConcurrencyCaps(t *testing.T) {
	a, _ := fixture(t)
	a.authSlot <- struct{}{}
	if request(a, "POST", "/api/auth/login", `{"username":"admin","password":"incorrect"}`, "").Code != 429 {
		t.Fatal("concurrent expensive authentication accepted")
	}
	<-a.authSlot
	for i := 0; i < cap(a.requests); i++ {
		a.requests <- struct{}{}
	}
	if request(a, "GET", "/", "", "").Code != 429 {
		t.Fatal("request concurrency limit missing")
	}
}

func TestSessionAndRateMapsStayBounded(t *testing.T) {
	a, s := fixture(t)
	user, _ := s.get("admin")
	first, _ := a.issueSession(user)
	for i := 0; i < 8; i++ {
		if _, err := a.issueSession(user); err != nil {
			t.Fatal(err)
		}
	}
	if len(a.sessions) != 8 || request(a, "GET", "/api/me", "", first).Code != 401 {
		t.Fatal("per-user session cap did not evict oldest session")
	}
	for len(a.rates) < 512 {
		key := string(rune(1000 + len(a.rates)))
		a.rates[key] = rateBucket{Count: 1, Expires: time.Now().Add(time.Minute)}
	}
	if request(a, "POST", "/api/auth/login", `{"username":"admin","password":"incorrect"}`, "").Code != 429 || len(a.rates) != 512 {
		t.Fatal("rate map exceeded capacity")
	}
}

func TestProxyHeadersTrustedOnlyFromLoopback(t *testing.T) {
	r := httptest.NewRequest("GET", "http://localhost/", nil)
	r.RemoteAddr = "198.51.100.1:4321"
	r.Header.Set("X-Real-IP", "203.0.113.7")
	r.Header.Set("X-Forwarded-Proto", "https")
	a := &App{}
	if clientIP(r) != "198.51.100.1" || a.secure(r) {
		t.Fatal("untrusted proxy headers accepted")
	}
	r.RemoteAddr = "127.0.0.1:4321"
	if clientIP(r) != "203.0.113.7" || !a.secure(r) {
		t.Fatal("trusted reverse proxy headers not accepted")
	}
}

func TestBodyLimitsAndUnexpectedFields(t *testing.T) {
	a, _ := fixture(t)
	for _, item := range []struct {
		body   string
		status int
	}{
		{"not-json", 400}, {`{} {}`, 400}, {`{"username":"admin","password":"x","role":2}`, 400},
		{`{"username":"admin","password":"` + strings.Repeat("a", 5000) + `"}`, 413},
	} {
		if w := request(a, "POST", "/api/auth/login", item.body, ""); w.Code != item.status {
			t.Fatal(w.Code, item.status)
		}
	}
	r := httptest.NewRequest("POST", "http://localhost/api/auth/login", strings.NewReader("{}"))
	w := httptest.NewRecorder()
	a.ServeHTTP(w, r)
	if w.Code != 415 {
		t.Fatal("unexpected content type accepted")
	}
}

func TestLoopbackConfigAndDataLock(t *testing.T) {
	for _, address := range []string{"0.0.0.0:5244", "[::]:5244", "198.51.100.1:5244", "localhost:5244"} {
		cfg := defaultConfig()
		cfg.Listen = address
		if validateConfig(&cfg) == nil {
			t.Fatal("non-literal-loopback address accepted:", address)
		}
	}
	path := filepath.Join(t.TempDir(), "process.lock")
	first, err := lockData(path)
	if err != nil {
		t.Fatal(err)
	}
	if second, err := lockData(path); err == nil {
		_ = second.Close()
		t.Fatal("concurrent account writer accepted")
	}
	_ = first.Close()
	if third, err := lockData(path); err != nil {
		t.Fatal("released data lock still held", err)
	} else {
		_ = third.Close()
	}
}

func TestOriginalStyleAssetsAndNoRegistrationUI(t *testing.T) {
	a, _ := fixture(t)
	for _, path := range []string{"/@login", "/app.js?v=" + buildVersion, "/style.css?v=" + buildVersion, "/logo.svg", "/corner-top.svg", "/corner-bottom.svg"} {
		w := request(a, "GET", path, "", "")
		if w.Code != 200 || w.Header().Get("Content-Security-Policy") == "" {
			t.Fatal("missing page or asset", path, w.Code)
		}
		if path == "/@login" && (strings.Contains(w.Body.String(), "注册") || !strings.Contains(w.Body.String(), "OpenList")) {
			t.Fatal("unexpected login page")
		}
	}
}
