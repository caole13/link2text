"""完整 PWA 静态路由、图标校验、安全性与前端集成单元测试。"""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

import app as app_mod  # noqa: E402


class TestPWA(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app_mod.app)

    def test_manifest_json(self):
        r = self.client.get("/manifest.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("application/manifest+json", r.headers.get("content-type", ""))
        data = r.json()
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertEqual(data["theme_color"], "#6366f1")
        sizes = {icon["sizes"] for icon in data.get("icons", [])}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        self.assertIn("share_target", data)

    def test_service_worker_route(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r.headers.get("content-type", ""))
        self.assertEqual(r.headers.get("service-worker-allowed"), "/")
        body = r.text
        self.assertIn("link2text-shell", body)
        self.assertIn("/api/", body)

    def test_pwa_icons_and_png_dimensions(self):
        for fname, expected_dim in [
            ("icon-192.png", 192),
            ("icon-512.png", 512),
            ("icon-maskable-512.png", 512),
        ]:
            r = self.client.get(f"/icons/{fname}")
            self.assertEqual(r.status_code, 200, fname)
            self.assertEqual(r.headers.get("content-type"), "image/png")
            raw = r.content
            # PNG signature + IHDR width/height check
            self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h = struct.unpack(">II", raw[16:24])
            self.assertEqual((w, h), (expected_dim, expected_dim))

        r_svg = self.client.get("/icons/icon.svg")
        self.assertEqual(r_svg.status_code, 200)
        self.assertIn("image/svg+xml", r_svg.headers.get("content-type", ""))
        self.assertIn("<svg", r_svg.text)

    def test_icon_path_traversal_blocked(self):
        for bad in [
            "/icons/../../backend/config.py",
            "/icons/..%2F..%2Fbackend%2Fconfig.py",
            "/icons/nonexistent.png",
            "/icons/index.html",
        ]:
            r = self.client.get(bad)
            self.assertEqual(r.status_code, 404, bad)

    def test_index_hooks_pwa_manifest_and_sw(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.text
        self.assertIn('<link rel="manifest" href="/manifest.json">', html)
        self.assertIn('<link rel="apple-touch-icon" href="/icons/icon-192.png">', html)
        self.assertIn('id="installBtn"', html)
        self.assertIn('navigator.serviceWorker.register("/sw.js")', html)

    def test_release_version_and_packaging_files(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json().get("version"), app_mod.APP_VERSION)
        root = Path(__file__).resolve().parent.parent
        for rel in ("Dockerfile", "docker-compose.yml", ".dockerignore", "CHANGELOG.md"):
            self.assertTrue((root / rel).is_file(), f"Missing release artifact: {rel}")


if __name__ == "__main__":
    unittest.main()
