package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// Windows 的 ICMP 回包行每行只有一项毫秒数；汇总行有三项，不能混入
// 样本。匹配 ASCII 的 ms 与数字，避免依赖英文/中文界面的固定标签。
var pingMilliseconds = regexp.MustCompile(`(?:=\s*(\d+)|(<)\s*1)\s*ms`)

func parsePing(output []byte, requested int) (*PingResult, error) {
	if requested < 4 || requested > 60 {
		return nil, fmt.Errorf("ICMP 计划次数无效")
	}
	var samples []float64
	for _, line := range strings.Split(string(output), "\n") {
		matches := pingMilliseconds.FindAllStringSubmatch(line, -1)
		if len(matches) != 1 {
			continue
		}
		var value float64
		if matches[0][2] == "<" {
			// Windows 只能报告 <1 ms；0.5 ms 是明确的近似值，不伪造精度。
			value = 0.5
		} else {
			parsed, err := strconv.ParseFloat(matches[0][1], 64)
			if err != nil {
				continue
			}
			value = parsed
		}
		if !finiteRange(value, 60000) {
			return nil, fmt.Errorf("ICMP 延迟结果超出合理范围")
		}
		samples = append(samples, value)
	}
	if len(samples) == 0 {
		return nil, fmt.Errorf("没有收到可识别的 ICMP 回包，不能用超时推断 RTT")
	}
	if len(samples) > requested {
		return nil, fmt.Errorf("ICMP 回包数量与计划不一致")
	}
	ordered := append([]float64(nil), samples...)
	sort.Float64s(ordered)
	var total float64
	for _, value := range samples {
		total += value
	}
	index := int(math.Ceil(0.95*float64(len(ordered)))) - 1
	return &PingResult{Sent: requested, Received: len(samples), LossPercent: 100 * float64(requested-len(samples)) / float64(requested),
		MinMS: ordered[0], MeanMS: total / float64(len(samples)), P95MS: ordered[index], MaxMS: ordered[len(ordered)-1], SamplesMS: samples}, nil
}

type iperfSum struct {
	Seconds     float64  `json:"seconds"`
	Bytes       uint64   `json:"bytes"`
	BPS         float64  `json:"bits_per_second"`
	Retransmits *uint64  `json:"retransmits"`
	JitterMS    *float64 `json:"jitter_ms"`
	LostPackets *uint64  `json:"lost_packets"`
	Packets     *uint64  `json:"packets"`
	LostPercent *float64 `json:"lost_percent"`
	MaxRTTUS    *float64 `json:"max_rtt"`
}

type iperfDocument struct {
	Error string `json:"error"`
	Start struct {
		Version   string `json:"version"`
		Connected []struct {
			RemoteHost string `json:"remote_host"`
			RemotePort int    `json:"remote_port"`
		} `json:"connected"`
		Test struct {
			Protocol  string `json:"protocol"`
			Streams   int    `json:"num_streams"`
			Reverse   int    `json:"reverse"`
			Duration  int    `json:"duration"`
			Omit      int    `json:"omit"`
			BlockSize int    `json:"blksize"`
		} `json:"test_start"`
	} `json:"start"`
	End struct {
		Sent     *iperfSum `json:"sum_sent"`
		Received *iperfSum `json:"sum_received"`
		Sum      *iperfSum `json:"sum"`
		Streams  []struct {
			Sender *iperfSum `json:"sender"`
			UDP    *iperfSum `json:"udp"`
		} `json:"streams"`
		CPU struct {
			HostTotal   *float64 `json:"host_total"`
			RemoteTotal *float64 `json:"remote_total"`
		} `json:"cpu_utilization_percent"`
	} `json:"end"`
}

func parseIperf(output []byte, plan Case) (*IperfResult, error) {
	if len(output) == 0 || len(output) > maxToolOutput {
		return nil, fmt.Errorf("iperf3 JSON 输出缺失或过大")
	}
	var document iperfDocument
	decoder := json.NewDecoder(bytes.NewReader(output))
	if err := decoder.Decode(&document); err != nil {
		return nil, fmt.Errorf("iperf3 没有返回完整的 JSON 结果")
	}
	// 不接受多个 JSON 或尾随输出，否则截断日志可能被误判为完整测速。
	var remainder any
	if decoder.Decode(&remainder) != io.EOF {
		return nil, fmt.Errorf("iperf3 JSON 含多余或损坏数据")
	}
	if document.Error != "" {
		return nil, fmt.Errorf("iperf3 测试失败：%s", safeError(fmt.Errorf("%s", document.Error)))
	}
	expected := strings.ToUpper(plan.Kind)
	if document.Start.Test.Protocol != expected || document.Start.Test.Streams != plan.Streams ||
		(document.Start.Test.Reverse != 0) != (plan.Direction == "download") ||
		document.Start.Test.Duration != plan.Seconds || document.Start.Test.Omit != plan.Omit ||
		(expected == "UDP" && document.Start.Test.BlockSize != plan.Payload) {
		return nil, fmt.Errorf("iperf3 实际协议、流数、方向或测量参数与计划不一致")
	}
	if len(document.Start.Connected) != plan.Streams {
		return nil, fmt.Errorf("iperf3 连接数量与计划不一致")
	}
	for _, connected := range document.Start.Connected {
		if remote := net.ParseIP(connected.RemoteHost); remote == nil || !remote.Equal(net.ParseIP(plan.Address)) || connected.RemotePort != plan.Port {
			return nil, fmt.Errorf("iperf3 实际对端与计划不一致")
		}
	}
	sender, receiver := document.End.Sent, document.End.Received
	// 旧 UDP sum 混合了发送/接收端的 bytes 和计时，不能当成实际交付
	// 吞吐。只采明确的 sum_sent / sum_received，缺失时如实报失败。
	if sender == nil || receiver == nil {
		return nil, fmt.Errorf("iperf3 缺少发送端或接收端汇总")
	}
	for _, summary := range []*iperfSum{sender, receiver} {
		if !finiteRange(summary.BPS, 2e12) || !finiteRange(summary.Seconds, 90) || summary.Seconds <= 0 || summary.Bytes > 64<<30 {
			return nil, fmt.Errorf("iperf3 吞吐量、时长或字节数超出合理范围")
		}
		if summary.Seconds < float64(plan.Seconds)*0.9 {
			return nil, fmt.Errorf("iperf3 汇总时长不足，未采用提前结束的测量")
		}
		// iperf 的现代汇总由 bytes * 8 / seconds 直接形成。给 JSON
		// 数值舍入留出 0.1% 误差，拒绝字节、时长与速率彼此矛盾的结果。
		calculatedBPS := float64(summary.Bytes) * 8 / summary.Seconds
		if math.Abs(summary.BPS-calculatedBPS) > math.Max(1, calculatedBPS*0.001) {
			return nil, fmt.Errorf("iperf3 字节数、时长和吞吐量不一致")
		}
	}
	if receiver.BPS <= 0 || receiver.Bytes == 0 {
		return nil, fmt.Errorf("iperf3 实际接收吞吐为零")
	}
	result := &IperfResult{Protocol: expected, Seconds: receiver.Seconds, SenderBytes: sender.Bytes, ReceiverBytes: receiver.Bytes,
		SenderBPS: sender.BPS, ReceiverBPS: receiver.BPS, Retransmits: sender.Retransmits,
		LocalCPUPercent: document.End.CPU.HostTotal, RemoteCPUPercent: document.End.CPU.RemoteTotal}
	if result.Retransmits != nil && *result.Retransmits > 100000000 {
		return nil, fmt.Errorf("iperf3 重传计数超出合理范围")
	}
	for _, cpu := range []*float64{result.LocalCPUPercent, result.RemoteCPUPercent} {
		if cpu != nil && !finiteRange(*cpu, 100*float64(plan.Streams)) {
			return nil, fmt.Errorf("iperf3 CPU 指标超出合理范围")
		}
	}
	for _, stream := range document.End.Streams {
		if stream.Sender != nil && stream.Sender.MaxRTTUS != nil {
			value := *stream.Sender.MaxRTTUS
			if !finiteRange(value, 6e7) {
				return nil, fmt.Errorf("iperf3 RTT 指标超出合理范围")
			}
			if result.MaxRTTUS == nil || value > *result.MaxRTTUS {
				copyValue := value
				result.MaxRTTUS = &copyValue
			}
		}
	}
	if expected == "UDP" {
		result.JitterMS, result.LostPackets, result.Packets, result.LossPercent = receiver.JitterMS, receiver.LostPackets, receiver.Packets, receiver.LostPercent
		if result.JitterMS == nil || result.LostPackets == nil || result.Packets == nil || result.LossPercent == nil {
			return nil, fmt.Errorf("iperf3 缺少 UDP 丢包或抖动汇总，不能假定零丢包")
		}
		if !finiteRange(*result.JitterMS, 60000) || !finiteRange(*result.LossPercent, 100) || *result.Packets == 0 || *result.Packets > 100000000 || *result.LostPackets > *result.Packets {
			return nil, fmt.Errorf("iperf3 UDP 汇总超出合理范围")
		}
		denominator := *result.Packets
		// iperf 3.19 的 sum_received.packets 是接收端序号计数，但它的
		// lost_percent 使用历史 sum.packets（优先发送端序号）作分母。
		// 尾包/预热边界可让两种计数不同；旧 sum 这里只校验丢包分母，
		// 从不拿它的混合 bytes/bps 当接收吞吐。缺少旧 sum 时使用明确
		// 的 sender.packets，二者都缺少时才按 receiver.packets 校验。
		if legacy := document.End.Sum; legacy != nil && legacy.Packets != nil && legacy.LostPackets != nil {
			if *legacy.LostPackets != *result.LostPackets || *legacy.Packets == 0 || *legacy.Packets > 100000000 || *legacy.LostPackets > *legacy.Packets {
				return nil, fmt.Errorf("iperf3 UDP 汇总计数彼此矛盾")
			}
			denominator = *legacy.Packets
		} else if sender.Packets != nil {
			if *sender.Packets == 0 || *sender.Packets > 100000000 || *result.LostPackets > *sender.Packets {
				return nil, fmt.Errorf("iperf3 UDP 发送端包计数无效")
			}
			denominator = *sender.Packets
		}
		calculatedLoss := 100 * float64(*result.LostPackets) / float64(denominator)
		if math.Abs(*result.LossPercent-calculatedLoss) > 0.005 {
			return nil, fmt.Errorf("iperf3 UDP 丢包率与包计数不一致")
		}
		// 协议中的 packets 明确表示这份 lost_percent 实际使用的包计数
		// 分母，避免远端再次校验时误用另一份接收端序号计数。此值直接
		// 来自 iperf 的真实汇总；接收吞吐仍保留现代 receiver 的字节数。
		packetCount := denominator
		result.Packets = &packetCount
	}
	return result, nil
}
