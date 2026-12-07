package main

import (
	"fmt"
	"math"
	"net"
	"net/netip"
	"strings"
)

const (
	ClientVersion   = "1.0.0"
	ProtocolVersion = 1
	maxToolOutput   = 4 << 20
)

// Case 是允许执行的测速描述。服务端不能传入命令、程序路径或额外参数；
// 客户端只根据下列受限字段生成 ping.exe / iperf3.exe 的固定参数。
type Case struct {
	ID        string `json:"id"`
	Phase     string `json:"phase,omitempty"`
	Kind      string `json:"kind"`
	Family    int    `json:"family"`
	Address   string `json:"address"`
	Port      int    `json:"port,omitempty"`
	Direction string `json:"direction,omitempty"`
	Streams   int    `json:"streams,omitempty"`
	Seconds   int    `json:"seconds,omitempty"`
	Omit      int    `json:"omit,omitempty"`
	Bitrate   uint64 `json:"bitrate_bps,omitempty"`
	Payload   int    `json:"payload_bytes,omitempty"`
	Count     int    `json:"count,omitempty"`
	Algorithm string `json:"algorithm,omitempty"`
}

func validID(value string) bool {
	if len(value) < 1 || len(value) > 80 {
		return false
	}
	for _, ch := range value {
		if !(ch >= 'a' && ch <= 'z' || ch >= 'A' && ch <= 'Z' || ch >= '0' && ch <= '9' || ch == '-' || ch == '_') {
			return false
		}
	}
	return true
}

// 正式会话只允许公网单播地址。net.IP.IsGlobalUnicast 本身仍会把文档、
// 基准测试、共享地址等特殊范围视作单播，因此必须额外排除这些不可作为
// VPS 公网测速入口的范围。控制端点与任务地址共同使用同一检查，不开放
// “允许内网”的命令行开关；本机控制协议测试直接注入 httptest 的 Fixture。
var nonPublicPrefixes = []netip.Prefix{
	netip.MustParsePrefix("0.0.0.0/8"),
	netip.MustParsePrefix("100.64.0.0/10"),
	netip.MustParsePrefix("192.0.0.0/24"),
	netip.MustParsePrefix("192.0.2.0/24"),
	netip.MustParsePrefix("192.88.99.0/24"),
	netip.MustParsePrefix("198.18.0.0/15"),
	netip.MustParsePrefix("198.51.100.0/24"),
	netip.MustParsePrefix("203.0.113.0/24"),
	netip.MustParsePrefix("240.0.0.0/4"),
	netip.MustParsePrefix("::/96"),
	netip.MustParsePrefix("64:ff9b:1::/48"),
	netip.MustParsePrefix("100::/64"),
	netip.MustParsePrefix("2001:db8::/32"),
	netip.MustParsePrefix("2001:2::/48"),
	netip.MustParsePrefix("2001:10::/28"),
	netip.MustParsePrefix("3fff::/20"),
	netip.MustParsePrefix("fec0::/10"),
}

func publicIP(ip net.IP) bool {
	if ip == nil || !ip.IsGlobalUnicast() || ip.IsPrivate() || ip.IsLoopback() {
		return false
	}
	address, err := netip.ParseAddr(ip.String())
	if err != nil {
		return false
	}
	address = address.Unmap()
	for _, prefix := range nonPublicPrefixes {
		if prefix.Contains(address) {
			return false
		}
	}
	return true
}

func (c Case) Validate() error {
	if !validID(c.ID) {
		return fmt.Errorf("测试编号格式无效")
	}
	if c.Phase != "baseline" && c.Phase != "algorithm" && c.Phase != "candidate" && c.Phase != "fallback" && c.Phase != "verify" {
		return fmt.Errorf("测试阶段不是协议允许的阶段")
	}
	if c.Family != 4 && c.Family != 6 {
		return fmt.Errorf("测试 IP 家族无效")
	}
	ip := net.ParseIP(c.Address)
	if ip == nil || strings.Contains(c.Address, "%") || (c.Family == 4) != (ip.To4() != nil) {
		return fmt.Errorf("测试地址必须是与家族对应的 IP，不接受域名或命令字符串")
	}
	if !publicIP(ip) {
		return fmt.Errorf("测试地址必须是公网单播 IP")
	}
	if c.Port < 1024 || c.Port > 65535 {
		return fmt.Errorf("测试端口不在临时高端口范围内")
	}
	if c.Kind == "ping" {
		if c.Count < 4 || c.Count > 60 || c.Payload < 32 || c.Payload > 1472 {
			return fmt.Errorf("ICMP 测量次数或载荷超出边界")
		}
		if c.Direction != "download" || c.Streams != 1 || c.Seconds != 5 || c.Omit != 0 || c.Bitrate != 0 || c.Algorithm != "" {
			return fmt.Errorf("ICMP 描述含不适用字段")
		}
		return nil
	}
	if c.Kind != "tcp" && c.Kind != "udp" {
		return fmt.Errorf("未知测试类型")
	}
	if c.Direction != "upload" && c.Direction != "download" {
		return fmt.Errorf("测试方向无效")
	}
	// -O 表示额外预热，不会从 -t 测量时长扣除。omit < seconds 是本协议
	// 自己的任务边界，防止预热占比过大；执行超时仍按 seconds + omit 计算。
	if c.Streams < 1 || c.Streams > 4 || c.Seconds < 5 || c.Seconds > 30 || c.Omit < 0 || c.Omit > 5 || c.Omit >= c.Seconds || c.Count != 0 {
		return fmt.Errorf("测试时长或流数超出边界")
	}
	if c.Kind == "udp" {
		if c.Streams != 1 || c.Bitrate < 1 || c.Bitrate > 2000000000 || c.Payload != 1200 || c.Algorithm != "" {
			return fmt.Errorf("UDP 测试速率或载荷超出边界")
		}
	} else if c.Bitrate != 0 || c.Payload != 0 {
		return fmt.Errorf("TCP 描述含不适用的 UDP 字段")
	}
	if c.Algorithm != "" && c.Algorithm != "bbr" && c.Algorithm != "cubic" {
		return fmt.Errorf("拥塞算法不是允许的对照项")
	}
	return nil
}

// Result 只传输测速结果与必要错误，不包含令牌、Windows 用户名或原始命令。
type Result struct {
	ID        string       `json:"id"`
	Kind      string       `json:"kind"`
	Family    int          `json:"family"`
	Direction string       `json:"direction,omitempty"`
	Success   bool         `json:"success"`
	Error     string       `json:"error,omitempty"`
	Ping      *PingResult  `json:"ping,omitempty"`
	Iperf     *IperfResult `json:"iperf,omitempty"`
}

type PingResult struct {
	Sent        int       `json:"sent"`
	Received    int       `json:"received"`
	LossPercent float64   `json:"loss_percent"`
	MinMS       float64   `json:"min_ms"`
	MeanMS      float64   `json:"mean_ms"`
	P95MS       float64   `json:"p95_ms"`
	MaxMS       float64   `json:"max_ms"`
	SamplesMS   []float64 `json:"samples_ms"`
}

type IperfResult struct {
	Protocol         string   `json:"protocol"`
	Seconds          float64  `json:"seconds"`
	SenderBytes      uint64   `json:"sender_bytes"`
	ReceiverBytes    uint64   `json:"receiver_bytes"`
	SenderBPS        float64  `json:"sender_bps"`
	ReceiverBPS      float64  `json:"receiver_bps"`
	Retransmits      *uint64  `json:"retransmits,omitempty"`
	JitterMS         *float64 `json:"jitter_ms,omitempty"`
	LostPackets      *uint64  `json:"lost_packets,omitempty"`
	Packets          *uint64  `json:"packets,omitempty"` // 实际 lost_percent 所用的包计数分母。
	LossPercent      *float64 `json:"loss_percent,omitempty"`
	MaxRTTUS         *float64 `json:"max_rtt_us,omitempty"`
	LocalCPUPercent  *float64 `json:"local_cpu_percent,omitempty"`
	RemoteCPUPercent *float64 `json:"remote_cpu_percent,omitempty"`
}

func finiteRange(value float64, max float64) bool {
	return !math.IsNaN(value) && !math.IsInf(value, 0) && value >= 0 && value <= max
}

func safeError(err error) string {
	if err == nil {
		return ""
	}
	value := strings.Map(func(ch rune) rune {
		if ch < 32 || ch == 127 {
			return ' '
		}
		return ch
	}, err.Error())
	if len(value) > 512 {
		value = value[:512]
	}
	return value
}
