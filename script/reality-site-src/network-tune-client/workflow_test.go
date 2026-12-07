package main

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"testing"
	"time"
)

// 精确构造完整工作流：每族 baseline/candidate/fallback 各 14 项
// （两种 ping 载荷、两轮单双流双向 TCP、两档双向 UDP），再加入每族
// 16 项 ABBA 算法对照。此处只生成描述，测试 Runner 不运行任何工具。
func fullWorkflowCases() []Case {
	var plans []Case
	appendPlan := func(phase string, family int, kind, direction string, streams, payload int, bitrate uint64, algorithm string) {
		address := "213.179.69.49"
		if family == 6 {
			address = "2602:f988:84:40b::2f7"
		}
		plan := Case{ID: fmt.Sprintf("workflow-%03d", len(plans)+1), Phase: phase, Kind: kind, Family: family, Address: address,
			Port: 31001, Direction: direction, Streams: streams, Seconds: 10, Omit: 3, Payload: payload, Bitrate: bitrate, Algorithm: algorithm}
		if kind == "ping" {
			plan.Seconds, plan.Omit, plan.Count = 5, 0, 4
		}
		plans = append(plans, plan)
	}
	for _, phase := range []string{"baseline", "algorithm", "candidate", "fallback"} {
		for _, family := range []int{4, 6} {
			if phase == "algorithm" {
				for _, algorithm := range []string{"bbr", "cubic", "cubic", "bbr"} {
					for _, streams := range []int{1, 4} {
						for _, direction := range []string{"upload", "download"} {
							appendPlan(phase, family, "tcp", direction, streams, 0, 0, algorithm)
						}
					}
				}
				continue
			}
			for _, payload := range []int{32, 1200} {
				appendPlan(phase, family, "ping", "download", 1, payload, 0, "")
			}
			for round := 0; round < 2; round++ {
				for _, streams := range []int{1, 4} {
					for _, direction := range []string{"upload", "download"} {
						appendPlan(phase, family, "tcp", direction, streams, 0, 0, "")
					}
				}
			}
			for _, bitrate := range []uint64{1000000, 10000000} {
				for _, direction := range []string{"upload", "download"} {
					appendPlan(phase, family, "udp", direction, 1, 1200, bitrate, "")
				}
			}
		}
	}
	return plans
}

type workflowRoundTripper func(*http.Request) (*http.Response, error)

func (roundTrip workflowRoundTripper) RoundTrip(request *http.Request) (*http.Response, error) {
	return roundTrip(request)
}

func TestFullDualStackWorkflowAndUniqueCaseLimit(t *testing.T) {
	full := fullWorkflowCases()
	if len(full) != 116 {
		t.Fatalf("workflow fixture has %d cases, want 116", len(full))
	}
	phaseCounts, familyCounts := map[string]int{}, map[int]int{}
	for _, plan := range full {
		if err := plan.Validate(); err != nil {
			t.Fatalf("workflow case %s violates the protocol: %v", plan.ID, err)
		}
		phaseCounts[plan.Phase]++
		familyCounts[plan.Family]++
	}
	for phase, expected := range map[string]int{"baseline": 28, "algorithm": 32, "candidate": 28, "fallback": 28} {
		if phaseCounts[phase] != expected {
			t.Fatalf("%s has %d cases, want %d", phase, phaseCounts[phase], expected)
		}
	}
	if familyCounts[4] != 58 || familyCounts[6] != 58 {
		t.Fatalf("workflow is not dual stack: %+v", familyCounts)
	}
	for _, exceed := range []bool{false, true} {
		name := "complete_116_with_cached_redeliveries"
		if exceed {
			name = "stop_before_unique_case_129"
		}
		t.Run(name, func(t *testing.T) {
			plans := append([]Case(nil), full...)
			if exceed {
				// 补到 129 个合法唯一任务，验证 128 边界仍然有效；
				// 第 128 项后的重复交付也必须只重报缓存，不误触上限。
				for len(plans) < 129 {
					plan := tcpCase()
					plan.ID, plan.Phase = fmt.Sprintf("workflow-%03d", len(plans)+1), "verify"
					plans = append(plans, plan)
				}
			}
			var deliveries []Case
			for index, plan := range plans {
				deliveries = append(deliveries, plan)
				if (index+1)%8 == 0 || index == len(plans)-1 {
					deliveries = append(deliveries, plan)
				}
			}
			if len(deliveries) <= 128 {
				t.Fatal("fixture must exceed 128 deliveries to distinguish unique cases from cached retries")
			}
			key := bytes.Repeat([]byte{0x42}, 32)
			session := strings.Repeat("a", 32)
			bootstrap := Bootstrap{Protocol: 1, SessionID: session, Secret: hex.EncodeToString(key), Expires: time.Now().Unix() + 300,
				Endpoints: []Endpoint{{URL: "http://213.179.69.49:31002", Family: 4}, {URL: "http://[2602:f988:84:40b::2f7]:31002", Family: 6}}}
			control, err := newControl(bootstrap)
			if err != nil {
				t.Fatal(err)
			}
			defer control.close()
			nonces, resultBodies := map[string]bool{}, map[string]string{}
			nextIndex, submissions := 0, 0
			// 内存 RoundTripper 生成已签名响应，不创建网络连接或进程。
			// 保留正式 request/next/submit/runSession 逻辑，用于覆盖实际
			// 任务上限分支以及重复交付的缓存重报分支。
			control.http.Transport = workflowRoundTripper(func(request *http.Request) (*http.Response, error) {
				body, _ := io.ReadAll(request.Body)
				nonce, epoch := request.Header.Get("X-RT-Nonce"), request.Header.Get("X-RT-Time")
				if nonces[nonce] || request.Header.Get("X-RT-Signature") != sign(key, requestMessage(request.Method, request.URL.Path, session, epoch, nonce, body)) {
					t.Error("workflow control request reused nonce or failed authentication")
				}
				nonces[nonce] = true
				response := map[string]any{"protocol": ProtocolVersion, "session_id": session}
				switch request.URL.Path {
				case "/api/v1/join":
				case "/api/v1/next":
					if nextIndex < len(deliveries) {
						response["state"], response["case"] = "case", deliveries[nextIndex]
						nextIndex++
					} else {
						response["state"] = "done"
					}
				case "/api/v1/result":
					var submitted Result
					if json.Unmarshal(body, &submitted) != nil {
						t.Error("result cannot be parsed")
					}
					if previous, exists := resultBodies[submitted.ID]; exists && previous != string(body) {
						t.Error("cached result changed during redelivery")
					}
					resultBodies[submitted.ID] = string(body)
					submissions++
				default:
					t.Errorf("unexpected endpoint: %s", request.URL.Path)
				}
				raw, _ := json.Marshal(response)
				serverEpoch := strconv.FormatInt(time.Now().Unix(), 10)
				headers := make(http.Header)
				headers.Set("X-RT-Nonce", nonce)
				headers.Set("X-RT-Time", serverEpoch)
				headers.Set("X-RT-Signature", sign(key, responseMessage(nonce, 200, serverEpoch, raw)))
				return &http.Response{StatusCode: 200, Header: headers, Body: io.NopCloser(bytes.NewReader(raw)), Request: request}, nil
			})
			executions := map[string]int{}
			runner := func(_ context.Context, _ string, plan Case) Result {
				executions[plan.ID]++
				result := Result{ID: plan.ID, Kind: plan.Kind, Family: plan.Family, Direction: plan.Direction, Success: true}
				if plan.Kind == "ping" {
					result.Ping = &PingResult{Sent: 4, Received: 4, MinMS: 177, MeanMS: 177, P95MS: 177, MaxMS: 177, SamplesMS: []float64{177, 177, 177, 177}}
				} else {
					result.Iperf = &IperfResult{Protocol: strings.ToUpper(plan.Kind), Seconds: 10, SenderBytes: 1250000, ReceiverBytes: 1250000, SenderBPS: 1000000, ReceiverBPS: 1000000}
					if plan.Kind == "udp" {
						zero, packets, jitter := uint64(0), uint64(1000), float64(0)
						result.Iperf.LostPackets, result.Iperf.Packets, result.Iperf.JitterMS, result.Iperf.LossPercent = &zero, &packets, &jitter, &jitter
					}
				}
				return result
			}
			report := Report{IperfVersion: "iperf 3.19.1"}
			err = runSessionWithRunner(context.Background(), control, "never-executed", io.Discard, &report, runner)
			expectedUnique := 116
			if exceed {
				expectedUnique = 128
				if err == nil || !strings.Contains(err.Error(), "上限") || report.Completed || executions["workflow-129"] != 0 {
					t.Fatalf("case 129 must stop before execution: %v", err)
				}
			} else if err != nil || !report.Completed || submissions != len(deliveries) {
				t.Fatalf("complete workflow failed: %v, submissions=%d, deliveries=%d", err, submissions, len(deliveries))
			}
			if len(report.Results) != expectedUnique || len(executions) != expectedUnique || len(resultBodies) != expectedUnique {
				t.Fatalf("unique case accounting failed: report=%d executions=%d submitted=%d, want %d", len(report.Results), len(executions), len(resultBodies), expectedUnique)
			}
			for id, count := range executions {
				if count != 1 {
					t.Fatalf("cached task %s was executed %d times", id, count)
				}
			}
		})
	}
}
