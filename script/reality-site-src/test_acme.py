#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP-01 域名解析的行为回归，不联网、不修改本机解析与服务。

覆盖 IPv6-only 不需要 A 记录，以及 /etc/hosts 等 NSS 来源返回回环地址
时必须在修改 Nginx 或调用 ACME 前停止。公网验证仍由真实 CA 完成。
"""
import io
import json
import socket
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import manager as m


def address_record(value):
    """模拟系统 getaddrinfo 的真实 IPv4/IPv6 sockaddr 结构。"""
    family = socket.AF_INET6 if ":" in value else socket.AF_INET
    address = (value, 80, 0, 0) if family == socket.AF_INET6 else (value, 80)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)


class CertificateAddressTests(unittest.TestCase):
    def test_ipv6_only_keeps_actual_aaaa_without_inventing_ipv4(self):
        ipv6 = "2001:4860:4860::8888"
        with patch.object(m.socket, "getaddrinfo", return_value=[address_record(ipv6)]) as resolver:
            self.assertEqual(m.certificate_addresses("files.example.com"), [ipv6])
        resolver.assert_called_once_with("files.example.com", 80, family=socket.AF_UNSPEC,
                                         type=socket.SOCK_STREAM)

    def test_dual_stack_preserves_both_unique_addresses(self):
        records = [address_record(value) for value in ("1.1.1.1", "2606:4700:4700::1111", "1.1.1.1")]
        with patch.object(m.socket, "getaddrinfo", return_value=records):
            self.assertEqual(m.certificate_addresses("files.example.com"),
                             ["1.1.1.1", "2606:4700:4700::1111"])

    def test_loopback_nss_override_is_not_treated_as_public_ipv4(self):
        records = [address_record("127.0.0.1"), address_record("2606:4700:4700::1111")]
        with patch.object(m.socket, "getaddrinfo", return_value=records):
            with self.assertRaisesRegex(RuntimeError, r"127\.0\.0\.1.*?/etc/hosts"):
                m.certificate_addresses("files.example.com")

    def test_other_nonpublic_results_stop_instead_of_starting_issuance(self):
        for value in ("::1", "0.0.0.0", "::", "192.168.13.10", "fe80::1", "fc00::1", "224.0.0.1", "ff02::1"):
            with self.subTest(value=value), patch.object(m.socket, "getaddrinfo",
                    return_value=[address_record(value)]):
                with self.assertRaisesRegex(RuntimeError, "非公网地址"):
                    m.certificate_addresses("files.example.com")

    def test_dns_failure_explains_aaaa_alone_is_allowed(self):
        with patch.object(m.socket, "getaddrinfo", side_effect=socket.gaierror("fixture DNS failure")):
            with self.assertRaisesRegex(RuntimeError, "A 或 AAAA"):
                m.certificate_addresses("files.example.com")

    def test_empty_system_result_does_not_continue(self):
        with patch.object(m.socket, "getaddrinfo", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "没有返回"):
                m.certificate_addresses("files.example.com")

    def test_local_hostname_mapping_uses_verified_public_aaaa(self):
        records = [address_record("127.0.0.1")]
        public = Mock(return_value=["2606:4700:4700::1111"])
        with patch.object(m, "say"), patch.object(m.socket, "getaddrinfo", return_value=records):
            self.assertEqual(m.certificate_addresses("files.example.com", public_resolver=public),
                             ["2606:4700:4700::1111"])
        public.assert_called_once_with("files.example.com")

    def test_public_fallback_cannot_return_empty_or_nonpublic_results(self):
        for values in ([], ["127.0.0.1", "2606:4700:4700::1111"], ["::1"], ["not-an-address"]):
            with self.subTest(values=values), patch.object(m, "say"), patch.object(m.socket, "getaddrinfo",
                    return_value=[address_record("127.0.0.1")]):
                with self.assertRaisesRegex(RuntimeError, "公网 DNS"):
                    m.certificate_addresses("files.example.com", public_resolver=Mock(return_value=values))

    def test_system_lookup_failure_can_use_public_dns(self):
        public = Mock(return_value=["2606:4700:4700::1111"])
        with patch.object(m, "say"), patch.object(m.socket, "getaddrinfo", side_effect=socket.gaierror()):
            self.assertEqual(m.certificate_addresses("files.example.com", public_resolver=public),
                             ["2606:4700:4700::1111"])
        public.assert_called_once()

    def test_invalid_resolution_precedes_nginx_and_acme_changes(self):
        with tempfile.TemporaryDirectory() as root:
            deployment = m.Deployment(m.Paths(Path(root)), runner=Mock())
            deployment.bootstrap, deployment.install_acme = Mock(), Mock()
            settings = m.Settings(domain="files.example.com", email="operator@example.com")
            with patch.object(m, "say"), patch.object(m.socket, "getaddrinfo",
                    return_value=[address_record("127.0.0.1")]), patch.object(m, "public_certificate_addresses",
                    side_effect=RuntimeError("127.0.0.1：公网 DNS 也未确认")):
                with self.assertRaisesRegex(RuntimeError, "127.0.0.1"):
                    deployment.certificate(settings)
            deployment.bootstrap.assert_not_called()
            deployment.install_acme.assert_not_called()
            deployment.run.assert_not_called()

    def test_successful_issue_uses_acme_default_without_keylength_or_force(self):
        # 回归实际故障：旧脚本显式传 ec-256，新版官方会在验证域名前拒绝。
        # 用真实 certificate() 检查 issue 的公开参数和固定安装路径；只模拟
        # CA、外部命令与证书字节，不启动服务或发出真实证书申请。
        with tempfile.TemporaryDirectory() as root:
            calls = []
            paths = m.Paths(Path(root))

            def runner(command, **kwargs):
                calls.append(command)
                if "--install-cert" in command:
                    m.write(paths.cert, "fixture certificate")
                    m.write(paths.key, "fixture private key", 0o600)
                return subprocess.CompletedProcess(command, 0, "", "")

            deployment = m.Deployment(paths, runner=runner)
            deployment.bootstrap, deployment.install_acme = Mock(), Mock()
            deployment.validate_certificate, deployment.persist = Mock(), Mock()
            settings = m.Settings(domain="files.example.com", email="operator@example.com")
            with patch.object(m, "say"), patch.object(m.socket, "getaddrinfo",
                    return_value=[address_record("2001:4860:4860::8888")]):
                deployment.certificate(settings)
            issue, install = calls
            self.assertIn("--issue", issue)
            self.assertNotIn("--keylength", issue)
            self.assertNotIn("--force", issue)
            self.assertIn("--install-cert", install)
            self.assertIn(paths.key, install)
            self.assertIn(paths.cert, install)
            deployment.persist.assert_called_once_with(settings, "certificate")


class DNSResponse(io.BytesIO):
    status = 200


def dns_response(kind, values=(), *, status=0):
    """模拟 DoH 的 DNS JSON；A 的空 Answer 仍是成功的 NODATA 响应。"""
    value = {"Status": status, "Answer": [{"type": kind, "data": item} for item in values]}
    return DNSResponse(json.dumps(value).encode("utf-8"))


class PublicDNSQueryTests(unittest.TestCase):
    def setUp(self):
        self.say = patch.object(m, "say")
        self.say.start()
        self.addCleanup(self.say.stop)

    def test_ipv6_only_public_lookup_queries_both_types_without_proxy(self):
        address = "2606:4700:4700::1111"
        opener = Mock()
        opener.open.side_effect = [dns_response(1), dns_response(28, [address])]
        with patch.object(m.urllib.request, "build_opener", return_value=opener) as factory:
            self.assertEqual(m.public_certificate_addresses("files.example.com"), [address])
        proxy, redirect = factory.call_args.args
        self.assertIsInstance(proxy, m.urllib.request.ProxyHandler)
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirect, m.ACMEDNSHTTPSRedirect)
        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertTrue(requests[0].full_url.endswith("type=A"))
        self.assertTrue(requests[1].full_url.endswith("type=AAAA"))
        self.assertTrue(all(request.full_url.startswith("https://") for request in requests))

    def test_network_failure_uses_cloudflare_backup_and_still_checks_both_types(self):
        opener = Mock()
        opener.open.side_effect = [OSError("fixture timeout"), dns_response(1),
                                   dns_response(28, ["2606:4700:4700::1111"])]
        with patch.object(m.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(m.public_certificate_addresses("files.example.com"),
                             ["2606:4700:4700::1111"])
        calls = opener.open.call_args_list
        self.assertTrue(calls[0].args[0].full_url.startswith("https://dns.google/"))
        self.assertTrue(all(call.args[0].full_url.startswith("https://cloudflare-dns.com/")
                            for call in calls[1:]))

    def test_public_nonpublic_record_is_rejected_even_with_valid_aaaa(self):
        opener = Mock()
        opener.open.side_effect = [dns_response(1, ["127.0.0.1"]),
                                   dns_response(28, ["2606:4700:4700::1111"])]
        with patch.object(m.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(RuntimeError, "公网 DNS.*127.0.0.1"):
                m.public_certificate_addresses("files.example.com")
        self.assertEqual(opener.open.call_count, 2)

    def test_dns_errors_from_both_services_stop(self):
        opener = Mock()
        opener.open.side_effect = [dns_response(1, status=3), dns_response(1, status=3)]
        with patch.object(m.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(RuntimeError, "无法核对公网"):
                m.public_certificate_addresses("files.example.com")

    def test_redirect_cannot_downgrade_to_http(self):
        with self.assertRaisesRegex(RuntimeError, "非 HTTPS"):
            m.ACMEDNSHTTPSRedirect().redirect_request(None, None, 301, "Moved", {},
                                                    "http://example.com/dns-query")


if __name__ == "__main__":
    unittest.main()
