package main

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"
)

func controlFixture(t *testing.T, badSignature bool) (*Control, *httptest.Server, *[]string) {
	t.Helper()
	key := make([]byte, 32)
	for index := range key {
		key[index] = byte(index)
	}
	session := strings.Repeat("a", 32)
	var nonces []string
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		body, _ := io.ReadAll(request.Body)
		if strings.Contains(string(body), hex.EncodeToString(key)) || request.Header.Get("Authorization") != "" || request.URL.RawQuery != "" {
			t.Error("secret/query/Bearer leaked")
		}
		nonce := request.Header.Get("X-RT-Nonce")
		epoch := request.Header.Get("X-RT-Time")
		for _, old := range nonces {
			if old == nonce {
				t.Error("nonce reused")
			}
		}
		nonces = append(nonces, nonce)
		if request.Header.Get("X-RT-Session") != session || request.Header.Get("X-RT-Signature") != sign(key, requestMessage(request.Method, request.URL.Path, session, epoch, nonce, body)) {
			t.Error("request HMAC mismatch")
		}
		if request.URL.Path == "/api/v1/join" && epoch != "0" {
			t.Error("join clock should not rely on Windows wall time")
		}
		if request.URL.Path != "/api/v1/join" && epoch == "0" {
			t.Error("nonjoin request needs synchronized time")
		}
		raw, _ := json.Marshal(map[string]any{"protocol": ProtocolVersion, "session_id": session, "state": "wait", "retry_after_ms": 1000})
		serverEpoch := strconv.FormatInt(time.Now().Unix(), 10)
		writer.Header().Set("Content-Type", "application/json")
		writer.Header().Set("X-RT-Nonce", nonce)
		writer.Header().Set("X-RT-Time", serverEpoch)
		signature := sign(key, responseMessage(nonce, 200, serverEpoch, raw))
		if badSignature {
			signature = strings.Repeat("0", 64)
		}
		writer.Header().Set("X-RT-Signature", signature)
		writer.Write(raw)
	}))
	bootstrap := Bootstrap{Protocol: ProtocolVersion, SessionID: session, Secret: hex.EncodeToString(key), Endpoints: []Endpoint{{URL: server.URL, Family: 4}}, Expires: time.Now().Unix() + 300}
	control, err := newControl(bootstrap)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Close)
	t.Cleanup(control.close)
	return control, server, &nonces
}

func TestHMACControlNoBearerAndMonotonicTime(t *testing.T) {
	control, _, nonces := controlFixture(t, false)
	if err := control.join(context.Background(), "iperf 3.19.1", true, true); err != nil {
		t.Fatal(err)
	}
	if _, err := control.next(context.Background()); err != nil {
		t.Fatal(err)
	}
	if len(*nonces) != 2 || control.serverEpoch <= 0 {
		t.Fatal("join/next not authenticated")
	}
	transport := control.http.Transport.(*http.Transport)
	if transport.Proxy != nil {
		t.Fatal("HTTP control must bypass system proxy")
	}
	if !transport.DisableKeepAlives {
		t.Fatal("transport must not implicitly replay GET with an old nonce")
	}
	if control.bootstrap.Secret != "" {
		t.Fatal("secret retained in serializable bootstrap")
	}
}

func TestResponseMustAuthenticateBeforeParsing(t *testing.T) {
	control, _, _ := controlFixture(t, true)
	if err := control.join(context.Background(), "iperf 3.19.1", true, true); err == nil || !strings.Contains(err.Error(), "签名") {
		t.Fatalf("bad HMAC accepted: %v", err)
	}
	if control.serverEpoch != 0 {
		t.Fatal("unauthenticated time accepted")
	}
}

func TestBootstrapRejectsDangerousURLsAndUnknownFields(t *testing.T) {
	bootstrap := Bootstrap{Protocol: 1, SessionID: strings.Repeat("a", 32), Secret: strings.Repeat("b", 64), Endpoints: []Endpoint{{URL: "http://213.179.69.49:31002", Family: 4}}, Expires: 2000000000}
	encode := func(value any) string {
		raw, _ := json.Marshal(value)
		return base64.RawURLEncoding.EncodeToString(raw)
	}
	if _, err := decodeBootstrap(encode(bootstrap)); err != nil {
		t.Fatal(err)
	}
	for _, endpoint := range []string{"http://name.example:31002", "http://user:secret@213.179.69.49:31002", "http://213.179.69.49:31002/?secret=a", "http://213.179.69.49:22", "http://127.0.0.1:31002", "http://203.0.113.10:31002", "http://[2001:db8::1]:31002", "file:///etc/passwd"} {
		copy := bootstrap
		copy.Endpoints = []Endpoint{{URL: endpoint, Family: 4}}
		if _, err := decodeBootstrap(encode(copy)); err == nil {
			t.Fatalf("bad endpoint accepted: %s", endpoint)
		}
	}
	var raw map[string]any
	json.Unmarshal([]byte(`{"protocol":1}`), &raw)
	raw["shell_command"] = "whoami"
	if _, err := decodeBootstrap(encode(raw)); err == nil {
		t.Fatal("unknown bootstrap field accepted")
	}
}

func TestCaseCannotRedirectTestToDifferentHost(t *testing.T) {
	control, server, _ := controlFixture(t, false)
	parsed, _ := url.Parse(server.URL)
	if !control.allowedAddress(parsed.Hostname()) || control.allowedAddress("203.0.113.10") {
		t.Fatal("case IP not bound to bootstrap endpoints")
	}
}

func TestReportNeverContainsBootstrapSecret(t *testing.T) {
	control, _, _ := controlFixture(t, false)
	path := t.TempDir() + "/report.json"
	if err := writeReport(path, Report{Protocol: 1, ClientVersion: ClientVersion, Results: []Result{{ID: "tcp4", Kind: "tcp", Family: 4, Success: false, Error: "fixture"}}}); err != nil {
		t.Fatal(err)
	}
	if control.bootstrap.Secret != "" {
		t.Fatal("retained secret")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), hex.EncodeToString(control.key)) || strings.Contains(string(raw), "session_id") || strings.Contains(string(raw), "signature") {
		t.Fatal("report persisted session capabilities")
	}
}

func TestMainSelfTestAndVersionRunWithoutNetwork(t *testing.T) {
	for _, argument := range []string{"--version", "--self-test", "--help"} {
		var output strings.Builder
		code, pause := run([]string{argument}, strings.NewReader(""), &output)
		if code != 0 || pause || output.Len() == 0 {
			t.Fatalf("%s failed code=%d pause=%v output=%s", argument, code, pause, output.String())
		}
	}
	if err := selfTest(io.Discard); err != nil {
		t.Fatal(fmt.Errorf("self test failed: %w", err))
	}
}
