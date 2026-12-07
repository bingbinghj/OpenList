package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// 此测试仅连接 httptest 的本机端口，Runner 返回固定结果，绝不启动
// ping/iperf 或访问公网。模拟“服务端已收到结果，但回复中途断线”，
// 同时再次交付已完成任务，验证恢复不会重复执行真实流量测试。
func TestSessionCachesResultsAndRetriesWithFreshNonces(t *testing.T) {
	for _, scenario := range []struct {
		name       string
		disconnect bool
		changed    bool
	}{
		{name: "lost_reply_and_duplicate_case", disconnect: true},
		{name: "changed_descriptor_must_stop", changed: true},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			key := make([]byte, 32)
			for index := range key {
				key[index] = byte(index)
			}
			session := strings.Repeat("a", 32)
			var lock sync.Mutex
			nonces := map[string]bool{}
			nextCalls, resultCalls := 0, 0
			firstResult := ""
			server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
				lock.Lock()
				defer lock.Unlock()
				body, _ := io.ReadAll(request.Body)
				nonce, epoch := request.Header.Get("X-RT-Nonce"), request.Header.Get("X-RT-Time")
				if nonces[nonce] || request.Header.Get("X-RT-Signature") != sign(key, requestMessage(request.Method, request.URL.Path, session, epoch, nonce, body)) {
					t.Error("retry reused nonce or changed authenticated payload")
				}
				nonces[nonce] = true
				response := map[string]any{"protocol": ProtocolVersion, "session_id": session}
				switch request.URL.Path {
				case "/api/v1/join":
				case "/api/v1/next":
					nextCalls++
					if nextCalls <= 2 {
						plan := tcpCase()
						if scenario.changed && nextCalls == 2 {
							plan.Streams = 2
						}
						response["state"], response["case"] = "case", plan
					} else {
						response["state"] = "done"
					}
				case "/api/v1/result":
					resultCalls++
					if firstResult == "" {
						firstResult = string(body)
					} else if firstResult != string(body) {
						t.Error("same case was submitted with changed result bytes")
					}
					var submitted map[string]any
					if json.Unmarshal(body, &submitted) != nil || submitted["protocol"] != float64(ProtocolVersion) || submitted["session_id"] != session || submitted["id"] != tcpCase().ID || submitted["result"] != nil {
						t.Error("result is not the frozen flat protocol envelope")
					}
					if scenario.disconnect && resultCalls == 1 {
						connection, _, err := writer.(http.Hijacker).Hijack()
						if err != nil {
							t.Error(err)
							return
						}
						connection.Close()
						return
					}
				default:
					t.Errorf("unexpected control endpoint: %s", request.URL.Path)
				}
				raw, _ := json.Marshal(response)
				serverEpoch := strconv.FormatInt(time.Now().Unix(), 10)
				writer.Header().Set("X-RT-Nonce", nonce)
				writer.Header().Set("X-RT-Time", serverEpoch)
				writer.Header().Set("X-RT-Signature", sign(key, responseMessage(nonce, 200, serverEpoch, raw)))
				writer.Write(raw)
			}))
			defer server.Close()
			// 公网 task IP 仅用于契约校验；控制连接显式注入本机 Fixture，
			// 不调用正式 Bootstrap 解码，不给正式程序添加内网绕过选项。
			bootstrap := Bootstrap{Protocol: 1, SessionID: session, Secret: hex.EncodeToString(key), Endpoints: []Endpoint{{URL: "http://213.179.69.49:31002", Family: 4}}, Expires: time.Now().Unix() + 300}
			control, err := newControl(bootstrap)
			if err != nil {
				t.Fatal(err)
			}
			defer control.close()
			control.endpoint = server.URL
			executions := 0
			runner := func(_ context.Context, _ string, plan Case) Result {
				executions++
				return Result{ID: plan.ID, Kind: plan.Kind, Family: plan.Family, Direction: plan.Direction, Success: true,
					Iperf: &IperfResult{Protocol: "TCP", Seconds: 10, SenderBytes: 10000000, ReceiverBytes: 10000000, SenderBPS: 8000000, ReceiverBPS: 8000000}}
			}
			report := Report{IperfVersion: "iperf 3.19.1"}
			err = runSessionWithRunner(context.Background(), control, "never-executed", io.Discard, &report, runner)
			if scenario.changed {
				if err == nil || !strings.Contains(err.Error(), "更改") || report.Completed {
					t.Fatalf("changed case was not rejected: %v", err)
				}
			} else if err != nil || !report.Completed {
				t.Fatalf("recoverable lost response stopped session: %v", err)
			}
			if executions != 1 || len(report.Results) != 1 {
				t.Fatalf("case executed or recorded twice: executions=%d results=%d", executions, len(report.Results))
			}
			lock.Lock()
			defer lock.Unlock()
			expectedResults := 3 // 首次丢回复、恢复重报、重复任务再重报。
			if scenario.changed {
				expectedResults = 1
			}
			if resultCalls != expectedResults {
				t.Fatalf("unexpected cached submits: %d, want %d", resultCalls, expectedResults)
			}
		})
	}
}
