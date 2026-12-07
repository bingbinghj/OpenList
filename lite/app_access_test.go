package main

import (
	"encoding/json"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

// 以下测试覆盖服务端权限、真实账号变更和旧安装迁移，不以浏览器隐藏元素作为验收依据。
func TestLoginPageAndProtectedPageNavigation(t *testing.T) {
	a, _ := fixture(t)
	for _, path := range []string{"/", "/@manage", "/@manage/", "/@manage/profile"} {
		w := request(a, "GET", path, "", "")
		if w.Code != 302 || w.Header().Get("Location") != "/@login" || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatal("anonymous page did not redirect to login", path, w.Code)
		}
	}
	w := request(a, "GET", "/@login", "", "")
	for _, content := range []string{`id="home"`, `id="profile"`, `id="guest"`, `id="username-form"`, "/api/auth/register"} {
		if strings.Contains(w.Body.String(), content) {
			t.Fatal("private or removed UI present in public login HTML:", content)
		}
	}
	if !strings.Contains(w.Body.String(), `id="login" class="auth-page page">`) || !strings.Contains(w.Body.String(), "/app.js?v="+buildVersion) || !strings.Contains(w.Body.String(), "/style.css?v="+buildVersion) {
		t.Fatal("default login or versioned assets missing")
	}
	if w := request(a, "HEAD", "/@login", "", ""); w.Code != 200 || w.Body.Len() != 0 {
		t.Fatal("HEAD login response is incorrect")
	}
	if request(a, "GET", "/index.html", "", "").Code != 404 {
		t.Fatal("raw template can bypass the page handler")
	}
	token := loginToken(t, a)
	for _, path := range []string{"/", "/@manage/profile"} {
		w := request(a, "GET", path, "", token)
		if w.Code != 200 || !strings.Contains(w.Body.String(), `data-authenticated="true"`) || !strings.Contains(w.Body.String(), `id="username-form"`) {
			t.Fatal("authenticated page missing", path, w.Code)
		}
	}
	if request(a, "POST", "/api/auth/logout", "{}", token).Code != 200 || request(a, "GET", "/", "", token).Code != 302 {
		t.Fatal("logged-out browser can still load home")
	}
}

func TestBrowserCookieAndRevokedSessionCannotAccessContent(t *testing.T) {
	a, _ := fixture(t)
	body, _ := json.Marshal(map[string]string{"username": "admin", "password": testPassword})
	w := request(a, "POST", "/api/auth/login", string(body), "")
	if w.Code != 200 {
		t.Fatal(w.Code)
	}
	cookie := w.Result().Cookies()[0]
	r := httptest.NewRequest("GET", "http://localhost/", nil)
	r.AddCookie(cookie)
	w = httptest.NewRecorder()
	a.ServeHTTP(w, r)
	if w.Code != 200 || !strings.Contains(w.Body.String(), `id="home"`) {
		t.Fatal("browser cookie cannot open authenticated home")
	}
	if request(a, "POST", "/api/auth/logout", "{}", cookie.Value).Code != 200 {
		t.Fatal("could not revoke browser cookie")
	}
	w = httptest.NewRecorder()
	a.ServeHTTP(w, r)
	if w.Code != 302 || w.Header().Get("Location") != "/@login" || strings.Contains(w.Body.String(), `id="home"`) {
		t.Fatal("revoked browser cookie can access the page")
	}
}

func TestLegacyGuestConfigurationMigratesWithoutChangingOtherSettings(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.json")
	cfg := defaultConfig()
	cfg.GuestEnabled, cfg.Listen, cfg.SiteTitle, cfg.PublicURL = true, "127.0.0.1:15244", "私有列表", "https://cloud.example.com"
	if err := saveJSON(path, cfg); err != nil {
		t.Fatal(err)
	}
	loaded, err := loadConfig(path)
	if err != nil || loaded.GuestEnabled || loaded.Listen != cfg.Listen || loaded.SiteTitle != cfg.SiteTitle || loaded.PublicURL != cfg.PublicURL {
		t.Fatal("legacy configuration did not migrate", loaded, err)
	}
	var persisted Config
	if err := readJSON(path, &persisted); err != nil || persisted != loaded {
		t.Fatal("guest migration not persisted", err)
	}
}

func TestUsernameChangePersistsAndRevokesEveryOldSession(t *testing.T) {
	a, s := fixture(t)
	before, _ := s.get("admin")
	one, two := loginToken(t, a), loginToken(t, a)
	body, _ := json.Marshal(map[string]string{"username": "新管理员-2026", "current_password": testPassword})
	w := request(a, "PATCH", "/api/me", string(body), one)
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	for _, token := range []string{one, two} {
		if request(a, "GET", "/api/me", "", token).Code != 401 || request(a, "GET", "/", "", token).Code != 302 {
			t.Fatal("old identity still authorized")
		}
	}
	if _, exists := s.get("admin"); exists {
		t.Fatal("old username remains in memory")
	}
	loaded, err := loadStore(s.path, 32)
	if err != nil {
		t.Fatal(err)
	}
	updated, exists := loaded.get("新管理员-2026")
	if !exists || updated.ID != before.ID || updated.Role != before.Role || updated.Salt != before.Salt || updated.Hash != before.Hash || updated.Version != before.Version+1 {
		t.Fatal("rename changed unrelated account data or failed to persist")
	}
	if request(a, "POST", "/api/auth/login", `{"username":"admin","password":"`+testPassword+`"}`, "").Code != 401 {
		t.Fatal("old username still signs in")
	}
	newToken := loginAs(t, a, "新管理员-2026", testPassword)
	if request(a, "GET", "/api/me", "", newToken).Code != 200 {
		t.Fatal("new username cannot sign in")
	}
}

func TestUsernameValidationConflictAndCurrentPassword(t *testing.T) {
	a, s := fixture(t)
	if err := s.add("other", testPassword, 0); err != nil {
		t.Fatal(err)
	}
	token := loginToken(t, a)
	before, _ := s.get("admin")
	for _, name := range []string{"", " ", "has space", "../../etc", strings.Repeat("中", 22)} {
		body, _ := json.Marshal(map[string]string{"username": name, "current_password": testPassword})
		if w := request(a, "POST", "/api/me", string(body), token); w.Code != 400 {
			t.Fatal("invalid username accepted", name, w.Code)
		}
	}
	for _, item := range []struct {
		body   string
		status int
	}{
		{`{"username":"other","current_password":"` + testPassword + `","password":"Different-valid-password!"}`, 409},
		{`{"username":"new-admin","current_password":"incorrect"}`, 401},
		{`{"username":"new-admin"}`, 401},
		{`{"username":"admin","current_password":"` + testPassword + `"}`, 400},
		{`{"username":"new-admin","current_password":"` + testPassword + `","role":2}`, 400},
	} {
		if w := request(a, "POST", "/api/me", item.body, token); w.Code != item.status {
			t.Fatal(w.Code, item.status, w.Body.String())
		}
	}
	after, _ := s.get("admin")
	if before != after || request(a, "GET", "/api/me", "", token).Code != 200 {
		t.Fatal("failed account edit changed identity, password or sessions")
	}
}

func TestCombinedAccountUpdateAndFailedWriteAreAtomic(t *testing.T) {
	a, s := fixture(t)
	token := loginToken(t, a)
	before, _ := s.get("admin")
	originalPath := s.path
	s.path = filepath.Join(t.TempDir(), "missing-parent", "users.json")
	body := `{"username":"new-admin","current_password":"` + testPassword + `","password":"New-valid-password-2026!"}`
	if w := request(a, "POST", "/api/me", body, token); w.Code != 500 {
		t.Fatal("failed write reported success", w.Code)
	}
	after, _ := s.get("admin")
	if before != after || request(a, "GET", "/api/me", "", token).Code != 200 {
		t.Fatal("failed write changed memory or revoked the valid session")
	}
	s.path = originalPath
	if w := request(a, "POST", "/api/me", body, token); w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	if request(a, "GET", "/api/me", "", token).Code != 401 {
		t.Fatal("combined update did not revoke old session")
	}
	loaded, err := loadStore(s.path, 32)
	if err != nil {
		t.Fatal(err)
	}
	account, exists := loaded.get("new-admin")
	if !exists || account.ID != before.ID || account.Role != before.Role || !account.verifyStatic(staticHash("New-valid-password-2026!")) || account.verifyStatic(staticHash(testPassword)) {
		t.Fatal("combined update did not preserve identity and save the new password")
	}
	loginAs(t, a, "new-admin", "New-valid-password-2026!")
}
