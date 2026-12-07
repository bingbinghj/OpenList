package main

import (
	"encoding/json"
	"strings"
	"testing"
)

func tcpCase() Case {
	return Case{ID: "tcp4-down-1", Phase: "baseline", Kind: "tcp", Family: 4, Address: "213.179.69.49", Port: 31001, Direction: "download", Streams: 1, Seconds: 10, Omit: 3, Algorithm: "bbr"}
}
func fixtureIperf(kind, direction string) []byte {
	reverse := 0
	if direction == "download" {
		reverse = 1
	}
	sent := map[string]any{"seconds": 10.0, "bytes": 10000000, "bits_per_second": 8000000.0, "retransmits": 23}
	received := map[string]any{"seconds": 10.1, "bytes": 9900000, "bits_per_second": 7841584.0}
	if kind == "UDP" {
		delete(sent, "retransmits")
		received["jitter_ms"] = 0.25
		received["lost_packets"] = 10
		received["packets"] = 1000
		received["lost_percent"] = 1.0
	}
	document := map[string]any{"start": map[string]any{"version": "iperf 3.19.1", "connected": []any{map[string]any{"remote_host": "213.179.69.49", "remote_port": 31001}},
		"test_start": map[string]any{"protocol": kind, "num_streams": 1, "reverse": reverse, "duration": 10, "omit": 3, "blksize": 1200}}, "end": map[string]any{"sum_sent": sent, "sum_received": received,
		"streams": []any{map[string]any{"sender": map[string]any{"max_rtt": 223000.0}}}, "cpu_utilization_percent": map[string]any{"host_total": 5.0, "remote_total": 7.0}}}
	value, _ := json.Marshal(document)
	return value
}

func TestPingLocalizedSamplesExcludeSummary(t *testing.T) {
	output := []byte("来自 203.0.113.10 的回复: 字节=32 时间=222ms TTL=50\n来自 203.0.113.10 的回复: 字节=32 时间=223ms TTL=50\n来自 203.0.113.10 的回复: 字节=32 时间=225ms TTL=50\n请求超时。\n最短 = 222ms，最长 = 225ms，平均 = 223ms\n")
	result, err := parsePing(output, 4)
	if err != nil {
		t.Fatal(err)
	}
	if result.Received != 3 || result.LossPercent != 25 || result.P95MS != 225 || result.MinMS != 222 {
		t.Fatalf("summary polluted samples: %+v", result)
	}
}

func TestPingEnglishIPv6UnderOneMS(t *testing.T) {
	output := []byte("Reply from 2001:db8::10: time<1ms\nReply from 2001:db8::10: time=2ms\nReply from 2001:db8::10: time=3ms\nReply from 2001:db8::10: time=4ms\nMinimum = 0ms, Maximum = 4ms, Average = 2ms\n")
	result, err := parsePing(output, 4)
	if err != nil || result.MinMS != 0.5 || result.Received != 4 {
		t.Fatalf("under1ms/IPv6 failed: %+v %v", result, err)
	}
}

func TestPingTimeoutCannotBecomeZeroLatency(t *testing.T) {
	if _, err := parsePing([]byte("请求超时。\n请求超时。\n请求超时。\n请求超时。"), 4); err == nil {
		t.Fatal("no replies must fail")
	}
}

func TestTCPPreservesReceiverSpeedAndUnknownCounters(t *testing.T) {
	value := fixtureIperf("TCP", "download")
	result, err := parseIperf(value, tcpCase())
	if err != nil {
		t.Fatal(err)
	}
	if result.ReceiverBytes != 9900000 || result.SenderBPS != 8000000 || result.Retransmits == nil || *result.Retransmits != 23 || result.MaxRTTUS == nil || *result.MaxRTTUS != 223000 {
		t.Fatalf("unexpected metrics: %+v", result)
	}
	var document map[string]any
	json.Unmarshal(value, &document)
	delete(document["end"].(map[string]any)["sum_sent"].(map[string]any), "retransmits")
	value, _ = json.Marshal(document)
	result, err = parseIperf(value, tcpCase())
	if err != nil || result.Retransmits != nil {
		t.Fatalf("unknown retransmits became zero: %+v %v", result, err)
	}
}

func TestIperfRejectsWrongProtocolDirectionHostAndDuplicateTail(t *testing.T) {
	base := string(fixtureIperf("TCP", "download"))
	variants := []string{
		strings.Replace(base, `"protocol":"TCP"`, `"protocol":"UDP"`, 1),
		strings.Replace(base, `"reverse":1`, `"reverse":0`, 1),
		strings.Replace(base, `"duration":10`, `"duration":30`, 1),
		strings.Replace(base, `"omit":3`, `"omit":0`, 1),
		strings.Replace(base, "213.179.69.49", "213.179.69.50", 1),
		base + "{}", base + "truncated trailing text", base[:len(base)/2],
	}
	for _, variant := range variants {
		if _, err := parseIperf([]byte(variant), tcpCase()); err == nil {
			t.Fatalf("bad shape accepted: %s", variant)
		}
	}
}

func TestUDPRequiresReceiverLossMetrics(t *testing.T) {
	plan := tcpCase()
	plan.Kind = "udp"
	plan.Algorithm = ""
	plan.Bitrate = 10000000
	plan.Payload = 1200
	value := fixtureIperf("UDP", "download")
	result, err := parseIperf(value, plan)
	if err != nil || result.LossPercent == nil || *result.LossPercent != 1 {
		t.Fatalf("udp metrics: %+v %v", result, err)
	}
	var document map[string]any
	json.Unmarshal(value, &document)
	delete(document["end"].(map[string]any)["sum_received"].(map[string]any), "lost_percent")
	value, _ = json.Marshal(document)
	if _, err = parseIperf(value, plan); err == nil {
		t.Fatal("missing loss cannot become 0%")
	}
}

func TestUDPRejectsContradictoryCounters(t *testing.T) {
	plan := tcpCase()
	plan.Kind = "udp"
	plan.Algorithm = ""
	plan.Bitrate = 10000000
	plan.Payload = 1200
	var document map[string]any
	json.Unmarshal(fixtureIperf("UDP", "download"), &document)
	document["end"].(map[string]any)["sum_received"].(map[string]any)["lost_packets"] = 1001
	value, _ := json.Marshal(document)
	if _, err := parseIperf(value, plan); err == nil {
		t.Fatal("contradictory loss accepted")
	}
}

func TestCaseWhitelistCannotExecuteCommandsOrFlood(t *testing.T) {
	base := tcpCase()
	bad := []Case{func() Case { c := base; c.Address = "1.2.3.4; whoami"; return c }(),
		func() Case { c := base; c.Algorithm = "$(id)"; return c }(),
		func() Case { c := base; c.Streams = 100; return c }(),
		func() Case { c := base; c.Seconds = 86400; return c }(),
		func() Case { c := base; c.Family = 6; return c }(),
		func() Case { c := base; c.Phase = "unknown"; return c }(),
		func() Case { c := base; c.Phase = ""; return c }(),
		func() Case { c := base; c.Seconds = 5; c.Omit = 5; return c }(),
		func() Case { c := base; c.Port = 22; return c }()}
	for _, plan := range bad {
		if plan.Validate() == nil {
			t.Fatalf("bad case accepted: %+v", plan)
		}
	}
	if base.Validate() != nil {
		t.Fatal("valid plan rejected")
	}
	args, err := iperfArgs(base)
	if err != nil {
		t.Fatal(err)
	}
	for _, arg := range args {
		if arg == "-C" || arg == "bbr" {
			t.Fatal("Linux-only algorithm set on Windows")
		}
	}
	if !strings.Contains(strings.Join(args, " "), "--get-server-output") {
		t.Fatal("server result output must be explicitly requested")
	}
}

func TestCaseRequiresPublicEndpointsAndPerKindParameters(t *testing.T) {
	for _, address := range []string{"127.0.0.1", "192.168.13.2", "100.64.0.1", "169.254.1.2", "203.0.113.10", "0.0.0.1", "240.0.0.1", "::1", "fe80::1", "fc00::1", "2001:db8::1", "3fff::1"} {
		plan := tcpCase()
		plan.Address = address
		if strings.Contains(address, ":") {
			plan.Family = 6
		}
		if plan.Validate() == nil {
			t.Fatalf("nonpublic endpoint accepted: %s", address)
		}
	}
	plan := tcpCase()
	plan.Family, plan.Address = 6, "2602:f988:84:40b::2f7"
	if err := plan.Validate(); err != nil {
		t.Fatalf("public IPv6 rejected: %v", err)
	}
	plan = tcpCase()
	plan.Kind, plan.Algorithm, plan.Bitrate, plan.Payload = "udp", "", 1, 1200
	if err := plan.Validate(); err != nil {
		t.Fatalf("protocol minimum UDP rate rejected: %v", err)
	}
	plan.Payload = 1199
	if plan.Validate() == nil {
		t.Fatal("nonprotocol UDP payload accepted")
	}
	plan = tcpCase()
	plan.Kind, plan.Algorithm, plan.Seconds, plan.Omit, plan.Payload, plan.Count = "ping", "", 5, 0, 32, 20
	if err := plan.Validate(); err != nil {
		t.Fatalf("protocol ping defaults rejected: %v", err)
	}
	plan.Algorithm = "bbr"
	if plan.Validate() == nil {
		t.Fatal("inapplicable ping algorithm accepted")
	}
}

func TestIperfRejectsInconsistentRatesAndPrematureSummary(t *testing.T) {
	for _, field := range []string{"bits_per_second", "seconds", "bytes"} {
		var document map[string]any
		json.Unmarshal(fixtureIperf("TCP", "download"), &document)
		summary := document["end"].(map[string]any)["sum_received"].(map[string]any)
		if field == "seconds" {
			summary[field] = 0.5
		} else {
			summary[field] = 1000000000
		}
		value, _ := json.Marshal(document)
		if _, err := parseIperf(value, tcpCase()); err == nil {
			t.Fatalf("inconsistent %s accepted", field)
		}
	}
}

func TestUDPLossUsesActualSummaryDenominatorWithoutLegacyThroughput(t *testing.T) {
	plan := tcpCase()
	plan.Kind, plan.Algorithm, plan.Bitrate, plan.Payload = "udp", "", 10000000, 1200
	var document map[string]any
	json.Unmarshal(fixtureIperf("UDP", "download"), &document)
	end := document["end"].(map[string]any)
	receiver := end["sum_received"].(map[string]any)
	receiver["lost_percent"] = 100.0 * 10 / 1200
	end["sum_sent"].(map[string]any)["packets"] = 1200
	// 3.19 的旧 sum 只提供真实 lost_percent 分母；故意放置歧义吞吐，
	// 确认解析器仍采用 sum_received 的明确 bytes/bps。
	end["sum"] = map[string]any{"bytes": 777, "bits_per_second": 123, "packets": 1200, "lost_packets": 10}
	value, _ := json.Marshal(document)
	result, err := parseIperf(value, plan)
	if err != nil || result.ReceiverBytes != 9900000 || result.Packets == nil || *result.Packets != 1200 {
		t.Fatalf("valid differing UDP denominator rejected: %+v %v", result, err)
	}
	receiver["lost_percent"] = 80
	value, _ = json.Marshal(document)
	if _, err := parseIperf(value, plan); err == nil {
		t.Fatal("invented loss percentage accepted")
	}
	delete(end, "sum_received")
	value, _ = json.Marshal(document)
	if _, err := parseIperf(value, plan); err == nil {
		t.Fatal("ambiguous legacy UDP sum accepted as receiver throughput")
	}
}

func TestBoundedOutputCannotGrowWithoutLimit(t *testing.T) {
	buffer := &boundedBuffer{limit: 10}
	if n, err := buffer.Write([]byte("012345678901234")); err == nil || n != 10 || buffer.Len() != 10 {
		t.Fatalf("output bound failed n=%d err=%v size=%d", n, err, buffer.Len())
	}
}
