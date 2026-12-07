"""Safety and compatibility checks for the deployment engine."""
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

import manager as m


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = m.Paths(self.root)
        self.paths.main.parent.mkdir(parents=True)
        self.settings = m.Settings(domain="files.example.com")

    def tearDown(self):
        self.temp.cleanup()

    def graph(self, extra="", website=""):
        hosts = self.paths.main.parent / "sites-enabled"
        hosts.mkdir(exist_ok=True)
        if website:
            (hosts / "existing.conf").write_text(website, "utf-8")
        self.paths.main.write_text("events {}\nhttp { include " +
                                  m.nginx_quote(hosts / "*.conf") + "; }\n" + extra, "utf-8")
        return m.ConfigGraph(self.paths.main)

    def test_domain_input_and_injection(self):
        self.assertEqual(m.domain("Files.Example.COM."), "files.example.com")
        self.assertTrue(m.domain("\u6d4b\u8bd5.example").startswith("xn--"))
        for value in ["https://example.com", "example.com:443", "127.0.0.1",
                      "*.example.com", "example.com;return444", "example.com\n}"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.domain(value)

    def test_parser_preserves_empty_and_punctuation_in_quotes(self):
        path = self.root / "quotes.conf"
        path.write_text('server { proxy_set_header Connection ""; return 200 "{};#"; '
                        'set $test "${foo}"; } # comment with }\n', "utf-8")
        nodes = m.parse_file(path)
        self.assertEqual(nodes[0].children[0].words, ["proxy_set_header", "Connection", ""])
        self.assertEqual(nodes[0].children[1].words[-1], "{};#")
        self.assertEqual(nodes[0].children[2].words[-1], "${foo}")

    def test_dual_stack_https_migration_preserves_business(self):
        source = ('server {\n listen 443 ssl http2 default_server;\n'
                  ' listen [::]:443 ssl http2 default_server;\n listen 80;\n'
                  ' server_name app.example.com;\n ssl_certificate /original/cert.pem;\n'
                  ' location / { proxy_pass http://127.0.0.1:9000; }\n}\n')
        graph = self.graph(website=source)
        changed, names, count = m.migrate_https(graph, self.settings, set())
        self.assertEqual(names, ["app.example.com"])
        self.assertEqual(count, 1)
        text = next(iter(changed.values()))
        self.assertEqual(text.count("listen 127.0.0.1:9443"), 1)
        self.assertIn("listen 80;", text)
        self.assertIn("ssl_certificate /original/cert.pem;", text)
        self.assertIn("proxy_pass http://127.0.0.1:9000;", text)
        self.assertEqual((self.paths.main.parent / "sites-enabled/existing.conf").read_text("utf-8"), source)

    def test_special_or_non_tls_service_refuses_migration(self):
        for listener in ["443", "443 ssl proxy_protocol", "443 ssl reuseport"]:
            graph = self.graph(website="server { listen " + listener + "; server_name app.example.com; }")
            with self.subTest(listener=listener), self.assertRaises(RuntimeError):
                m.migrate_https(graph, self.settings, set())

    def test_existing_stream_and_udp_are_distinguished(self):
        graph = self.graph(extra="stream { server { listen 443; proxy_pass 127.0.0.1:9000; } }")
        with self.assertRaises(RuntimeError):
            m.migrate_https(graph, self.settings, set())
        graph = self.graph(extra="stream { server { listen 443 udp; proxy_pass 127.0.0.1:9000; } }")
        changed, _, count = m.migrate_https(graph, self.settings, set())
        self.assertEqual((changed, count), ({}, 0))

    def test_existing_stream_gets_include_without_second_block(self):
        graph = self.graph(extra="stream { server { listen 9900; proxy_pass 127.0.0.1:9000; } }")
        deployment = m.Deployment(self.paths, runner=lambda args, **kw:
            subprocess.CompletedProcess(args, 0, "", "configure arguments: --with-stream"))
        changed = deployment.include_changes(graph, True)
        text = changed[self.paths.main.resolve()]
        self.assertEqual(text.count("stream {"), 1)
        self.assertIn("listen 9900;", text)
        self.assertIn(m.INCLUDE_HTTP, text)
        self.assertIn(m.INCLUDE_STREAM, text)
        self.paths.main.write_text(text, "utf-8")
        m.write(self.paths.http, m.http_config(self.settings, self.paths))
        m.write(self.paths.stream, m.stream_config(self.settings))
        # An include must not be duplicated by rerunning configuration.
        second = deployment.include_changes(m.ConfigGraph(self.paths.main), True)
        self.assertEqual(second, {})

    def test_inline_virtual_host_migration_and_includes_merge_safely(self):
        self.paths.main.write_text("events {}\nhttp { server { listen 443 ssl; "
            "server_name app.example.com; return 200 'original'; } }\n", "utf-8")
        graph = m.ConfigGraph(self.paths.main)
        deployment = m.Deployment(self.paths, runner=lambda args, **kw:
            subprocess.CompletedProcess(args, 0, "", "configure arguments: --with-stream"))
        edits, names, count = m.migrate_https(graph, self.settings, set(), raw=True)
        for path, changes in deployment.include_changes(graph, True, raw=True).items():
            edits.setdefault(path, []).extend(changes)
        content = m.apply_edits(edits)[self.paths.main.resolve()]
        self.assertIn("listen 127.0.0.1:9443 ssl;", content)
        self.assertIn("return 200 'original';", content)
        self.assertIn(m.INCLUDE_HTTP, content)
        self.assertIn(m.INCLUDE_STREAM, content)
        self.assertEqual(names, ["app.example.com"])
        self.assertEqual(count, 1)

    def test_explicit_name_conflict_refuses_overwrite(self):
        graph = self.graph(website="server { listen 80; server_name files.example.com; }")
        with self.assertRaises(RuntimeError):
            m.Deployment(self.paths).check_domain_conflicts(graph, self.settings)

    def test_same_domain_existing_https_is_not_replaced(self):
        graph = self.graph(website="server { listen 443 ssl; server_name files.example.com; }")
        with self.assertRaises(RuntimeError):
            m.migrate_https(graph, self.settings, set())

    def test_internal_tls_port_cannot_merge_with_other_business(self):
        graph = self.graph(website="server { listen 8443 ssl; server_name app.example.com; }")
        with self.assertRaises(RuntimeError):
            m.Deployment(self.paths).check_internal_conflicts(graph, self.settings)

    def test_domain_conflict_is_case_insensitive(self):
        graph = self.graph(website="server { listen 80; server_name Files.Example.COM; }")
        with self.assertRaises(RuntimeError):
            m.Deployment(self.paths).check_domain_conflicts(graph, self.settings)

    def test_snapshot_restores_files_and_does_not_delete_foreign_paths(self):
        original = self.root / "original.conf"
        original.write_text("original", "utf-8")
        new = self.root / "new.conf"
        unrelated = self.root / "unrelated.conf"
        unrelated.write_text("keep", "utf-8")
        snapshot = m.Snapshot(self.paths, "unit")
        snapshot.replace(original, "changed")
        snapshot.replace(new, "created")
        snapshot.restore()
        self.assertEqual(original.read_text(), "original")
        self.assertFalse(new.exists())
        self.assertEqual(unrelated.read_text(), "keep")

    def test_foreign_managed_location_is_not_overwritten(self):
        path = self.root / "managed.conf"
        path.write_text("foreign configuration", "utf-8")
        with self.assertRaises(RuntimeError):
            m.guarded(path)

    def test_cert_and_http_compatibility_templates(self):
        http = m.http_config(self.settings, self.paths, default=True)
        self.assertEqual(http.count("ipv6only=on"), 1)
        self.assertIn("/.well-known/acme-challenge/", http)
        self.assertIn("return 444", http)
        old_tls = m.tls_config(self.settings, self.paths, (1, 22, 1))
        modern_tls = m.tls_config(self.settings, self.paths, (1, 26, 3))
        self.assertIn("ssl http2;", old_tls)
        self.assertNotIn("http2 on;", old_tls)
        self.assertIn("http2 on;", modern_tls)
        self.assertIn("ssl_reject_handshake on;", modern_tls)
        self.assertIn("return 421;", modern_tls)
        self.assertIn("ssl_ecdh_curve X25519;", modern_tls)

    def test_other_tls_backends_are_loopback_and_cannot_loop(self):
        self.settings.sni_backends = {"other.example.com": "127.0.0.1:9555"}
        self.settings.validate()
        self.assertIn("other.example.com 127.0.0.1:9555;", m.stream_config(self.settings))
        for value in ["other.example.com=203.0.113.1:9555", "other.example.com=127.0.0.1:443",
                      "files.example.com=127.0.0.1:9555", "other.example.com=127.0.0.1:8443"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                host, target = m.sni_backend(value)
                m.Settings(domain="files.example.com", sni_backends={host:target}).validate()

    def test_auto_and_manual_mapping_collision_is_not_silent(self):
        settings = m.Settings(domain="files.example.com", legacy_hosts=["app.example.com"],
                              sni_backends={"app.example.com":"127.0.0.1:9555"})
        with self.assertRaises(ValueError):
            m.stream_config(settings)


if __name__ == "__main__":
    unittest.main()
