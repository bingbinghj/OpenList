package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

type Endpoint struct {
	URL    string `json:"url"`
	Family int    `json:"family"`
}
type Bootstrap struct {
	Protocol  int        `json:"protocol"`
	SessionID string     `json:"session_id"`
	Secret    string     `json:"secret"`
	Endpoints []Endpoint `json:"endpoints"`
	Expires   int64      `json:"expires_unix"`
}

func decodeBootstrap(code string) (Bootstrap, error) {
	var result Bootstrap
	if len(code) < 32 || len(code) > 16384 {
		return result, fmt.Errorf("一次性会话代码长度无效")
	}
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimSpace(code))
	if err != nil {
		return result, fmt.Errorf("会话代码不是有效的 base64url")
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&result) != nil {
		return result, fmt.Errorf("会话代码结构不兼容")
	}
	var trailing any
	if decoder.Decode(&trailing) != io.EOF {
		return result, fmt.Errorf("会话代码包含多余数据")
	}
	if result.Protocol != ProtocolVersion || len(result.SessionID) != 32 || len(result.Secret) != 64 || len(result.Endpoints) < 1 || len(result.Endpoints) > 2 || result.Expires <= 0 {
		return result, fmt.Errorf("会话协议、密钥或有效期不兼容")
	}
	for _, text := range []string{result.SessionID, result.Secret} {
		if _, err := hex.DecodeString(text); err != nil {
			return result, fmt.Errorf("会话标识或密钥格式错误")
		}
	}
	seen := map[string]bool{}
	for _, endpoint := range result.Endpoints {
		parsed, err := url.Parse(endpoint.URL)
		if err != nil || parsed.Scheme != "http" || parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" || (parsed.Path != "" && parsed.Path != "/") {
			return result, fmt.Errorf("控制端点必须是无查询参数的临时 HTTP 地址")
		}
		ip := net.ParseIP(parsed.Hostname())
		port, err := strconv.Atoi(parsed.Port())
		if !publicIP(ip) || err != nil || port < 1024 || port > 65535 ||
			(endpoint.Family != 4 && endpoint.Family != 6) || (endpoint.Family == 4) != (ip.To4() != nil) || seen[ip.String()] {
			return result, fmt.Errorf("控制端点 IP、家族或临时端口无效")
		}
		seen[ip.String()] = true
	}
	return result, nil
}

func digest(raw []byte) string { sum := sha256.Sum256(raw); return hex.EncodeToString(sum[:]) }
func sign(key []byte, message string) string {
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(message))
	return hex.EncodeToString(mac.Sum(nil))
}
func requestMessage(method, path, session, epoch, nonce string, body []byte) string {
	return method + "\n" + path + "\n" + session + "\n" + epoch + "\n" + nonce + "\n" + digest(body)
}
func responseMessage(nonce string, status int, epoch string, body []byte) string {
	return "RESPONSE\n" + nonce + "\n" + strconv.Itoa(status) + "\n" + epoch + "\n" + digest(body)
}

type Control struct {
	bootstrap    Bootstrap
	key          []byte
	endpoint     string
	http         *http.Client
	serverEpoch  int64
	synchronized time.Time
}

func newControl(bootstrap Bootstrap) (*Control, error) {
	key, err := hex.DecodeString(bootstrap.Secret)
	if err != nil || len(key) != 32 {
		return nil, fmt.Errorf("会话密钥无效")
	}
	bootstrap.Secret = ""
	// HMAC 密钥只在用户粘贴代码中存在，不会作为 HTTP header、query 或
	// Bearer 发送。双向签名保护完整性，测速指标本身通过 HTTP 明文传输。
	transport := &http.Transport{Proxy: nil, DialContext: (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 15 * time.Second}).DialContext,
		// 禁止连接复用，避免 net/http 对旧连接上的 GET 隐式重试时沿用
		// 原 nonce。所有恢复都由下面的有界重试处理，逐次重新签名。
		DisableKeepAlives: true, ResponseHeaderTimeout: 10 * time.Second}
	return &Control{bootstrap: bootstrap, key: key, http: &http.Client{Transport: transport, Timeout: 15 * time.Second,
		CheckRedirect: func(_ *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }}}, nil
}

func (c *Control) epoch(join bool) string {
	if join && c.serverEpoch == 0 {
		return "0"
	}
	return strconv.FormatInt(c.serverEpoch+int64(time.Since(c.synchronized)/time.Second), 10)
}

// 只有传输失败和响应中途断线可以重试；签名、时间、长度及已签名 HTTP
// 拒绝属于协议错误，不能靠重试掩盖。错误消息不携带 URL、请求或密钥。
type controlTransportError struct{ message string }

func (e *controlTransportError) Error() string { return e.message }

func (c *Control) request(ctx context.Context, method, path string, payload any, join bool) ([]byte, error) {
	for attempt := 0; attempt < 3; attempt++ {
		if ctx.Err() != nil {
			return nil, fmt.Errorf("控制请求已取消")
		}
		if c.serverEpoch != 0 && c.serverEpoch+int64(time.Since(c.synchronized)/time.Second) >= c.bootstrap.Expires {
			return nil, fmt.Errorf("一次性测速会话已过期")
		}
		raw, err := c.attemptRequest(ctx, method, path, payload, join)
		if err == nil {
			return raw, nil
		}
		var transient *controlTransportError
		if !errors.As(err, &transient) || attempt == 2 {
			return nil, err
		}
		// next 保留相同任务，result 按 ID/内容摘要幂等，join 只绑定同一
		// 客户端。重新请求不会再次启动 iperf；每次 attempt 生成新 nonce。
		select {
		case <-ctx.Done():
			return nil, fmt.Errorf("控制请求已取消")
		case <-time.After(time.Duration(attempt+1) * time.Second):
		}
	}
	return nil, fmt.Errorf("控制请求恢复失败")
}

func (c *Control) attemptRequest(ctx context.Context, method, path string, payload any, join bool) ([]byte, error) {
	if path != "/api/v1/join" && path != "/api/v1/next" && path != "/api/v1/result" && path != "/api/v1/abort" {
		return nil, fmt.Errorf("未知控制路径")
	}
	var body []byte
	var err error
	if payload != nil {
		body, err = json.Marshal(payload)
		if err != nil {
			return nil, fmt.Errorf("控制请求无法编码")
		}
	}
	if len(body) > 2<<20 {
		return nil, fmt.Errorf("控制请求超过大小限制")
	}
	var endpoints []string
	if c.endpoint != "" {
		endpoints = []string{c.endpoint}
	} else {
		for _, endpoint := range c.bootstrap.Endpoints {
			endpoints = append(endpoints, strings.TrimRight(endpoint.URL, "/"))
		}
	}
	for index, endpoint := range endpoints {
		nonceBytes := make([]byte, 16)
		if _, err := rand.Read(nonceBytes); err != nil {
			return nil, fmt.Errorf("无法创建安全请求随机数")
		}
		nonce := hex.EncodeToString(nonceBytes)
		epoch := c.epoch(join)
		request, err := http.NewRequestWithContext(ctx, method, endpoint+path, bytes.NewReader(body))
		if err != nil {
			return nil, fmt.Errorf("控制请求地址无效")
		}
		request.Header.Set("Content-Type", "application/json")
		request.Header.Set("X-RT-Session", c.bootstrap.SessionID)
		request.Header.Set("X-RT-Nonce", nonce)
		request.Header.Set("X-RT-Time", epoch)
		request.Header.Set("X-RT-Signature", sign(c.key, requestMessage(method, path, c.bootstrap.SessionID, epoch, nonce, body)))
		var connected atomic.Bool
		request = request.WithContext(httptrace.WithClientTrace(request.Context(), &httptrace.ClientTrace{
			GotConn: func(_ httptrace.GotConnInfo) { connected.Store(true) },
		}))
		response, err := c.http.Do(request)
		if err != nil {
			if ctx.Err() != nil {
				return nil, fmt.Errorf("控制请求已取消")
			}
			// 首次 join 只在 TCP 从未连接成功时尝试另一个地址家族。
			// 一旦请求可能送达，就固定此端点，以免响应丢失后改用另一
			// 个家族、改变服务端已绑定的来源地址而被拒绝。
			if connected.Load() {
				c.endpoint = endpoint
				return nil, &controlTransportError{"临时控制连接中断，恢复重试后仍未成功"}
			}
			if index+1 < len(endpoints) {
				continue
			}
			return nil, &controlTransportError{"无法连接临时控制端口；请核对 VPS 防火墙、地址及会话是否仍在等待"}
		}
		c.endpoint = endpoint
		raw, readErr := readLimited(response.Body, 2<<20)
		response.Body.Close()
		if readErr != nil {
			if errors.Is(readErr, errDataLimit) {
				return nil, fmt.Errorf("控制响应超过大小限制")
			}
			return nil, &controlTransportError{"控制响应中途断线，恢复重试后仍未成功"}
		}
		responseNonce, responseEpoch, responseSig := response.Header.Get("X-RT-Nonce"), response.Header.Get("X-RT-Time"), response.Header.Get("X-RT-Signature")
		serverEpoch, err := strconv.ParseInt(responseEpoch, 10, 64)
		if err != nil || serverEpoch <= 0 || responseNonce != nonce || len(responseSig) != 64 {
			return nil, fmt.Errorf("控制响应缺少签名或时间")
		}
		expected := sign(c.key, responseMessage(nonce, response.StatusCode, responseEpoch, raw))
		provided, decodeErr := hex.DecodeString(responseSig)
		expectedBytes, _ := hex.DecodeString(expected)
		if decodeErr != nil || !hmac.Equal(provided, expectedBytes) {
			return nil, fmt.Errorf("控制响应签名不正确，未采用任何测速或调优结果")
		}
		if c.serverEpoch != 0 && serverEpoch < c.serverEpoch-60 {
			return nil, fmt.Errorf("控制服务器时间异常，未继续执行")
		}
		c.serverEpoch, c.synchronized = serverEpoch, time.Now()
		if serverEpoch >= c.bootstrap.Expires {
			return nil, fmt.Errorf("一次性测速会话已过期")
		}
		if c.bootstrap.Expires-serverEpoch > 45*60 {
			return nil, fmt.Errorf("一次性测速会话超出最长 45 分钟期限")
		}
		c.endpoint = endpoint
		if response.StatusCode != http.StatusOK {
			return nil, fmt.Errorf("控制请求被拒绝（HTTP %d），未重复提交其他结果", response.StatusCode)
		}
		return raw, nil
	}
	return nil, fmt.Errorf("没有可连接的临时控制端点")
}

type NextResponse struct {
	Protocol     int            `json:"protocol"`
	SessionID    string         `json:"session_id"`
	State        string         `json:"state"`
	RetryAfterMS int            `json:"retry_after_ms"`
	Case         *Case          `json:"case,omitempty"`
	Summary      map[string]any `json:"summary,omitempty"`
	Message      string         `json:"message,omitempty"`
}

func (c *Control) allowedAddress(address string) bool {
	ip := net.ParseIP(address)
	if ip == nil {
		return false
	}
	for _, endpoint := range c.bootstrap.Endpoints {
		parsed, _ := url.Parse(endpoint.URL)
		if ip.Equal(net.ParseIP(parsed.Hostname())) {
			return true
		}
	}
	return false
}

func (c *Control) next(ctx context.Context) (NextResponse, error) {
	var response NextResponse
	raw, err := c.request(ctx, http.MethodGet, "/api/v1/next", nil, false)
	if err != nil {
		return response, err
	}
	if json.Unmarshal(raw, &response) != nil || response.Protocol != ProtocolVersion || response.SessionID != c.bootstrap.SessionID {
		return response, fmt.Errorf("控制计划协议或会话不一致")
	}
	if response.State != "wait" && response.State != "case" && response.State != "done" && response.State != "error" {
		return response, fmt.Errorf("未知控制状态")
	}
	if response.State == "case" {
		if response.Case == nil {
			return response, fmt.Errorf("控制状态没有测试描述")
		}
		if err := response.Case.Validate(); err != nil {
			return response, err
		}
		if !c.allowedAddress(response.Case.Address) {
			return response, fmt.Errorf("测试对端不属于本次 VPS 会话")
		}
	}
	return response, nil
}

func (c *Control) join(ctx context.Context, iperfVersion string, ipv4, ipv6 bool) error {
	payload := map[string]any{"protocol": ProtocolVersion, "session_id": c.bootstrap.SessionID, "client": map[string]any{
		"platform": "windows", "arch": "amd64", "iperf_version": iperfVersion, "ipv4": ipv4, "ipv6": ipv6, "direct_confirmed": true}}
	raw, err := c.request(ctx, http.MethodPost, "/api/v1/join", payload, true)
	if err != nil {
		return err
	}
	var response struct {
		Protocol  int    `json:"protocol"`
		SessionID string `json:"session_id"`
	}
	if json.Unmarshal(raw, &response) != nil || response.Protocol != ProtocolVersion || response.SessionID != c.bootstrap.SessionID {
		return fmt.Errorf("控制加入响应不兼容")
	}
	return nil
}

func (c *Control) submit(ctx context.Context, result Result) error {
	payload := struct {
		Protocol  int    `json:"protocol"`
		SessionID string `json:"session_id"`
		Result
	}{ProtocolVersion, c.bootstrap.SessionID, result}
	_, err := c.request(ctx, http.MethodPost, "/api/v1/result", payload, false)
	return err
}

func (c *Control) abort(reason string) {
	if c.endpoint == "" {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	c.request(ctx, http.MethodPost, "/api/v1/abort", map[string]any{"protocol": ProtocolVersion, "session_id": c.bootstrap.SessionID, "reason": reason}, false)
}

func (c *Control) close() {
	c.http.CloseIdleConnections()
	c.bootstrap.Secret = ""
	for index := range c.key {
		c.key[index] = 0
	}
}
