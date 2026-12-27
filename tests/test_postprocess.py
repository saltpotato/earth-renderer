"""HTTP integration tests; GPU inference is replaced with a deterministic stub."""
import concurrent.futures
import http.client
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image
import server


class QuietHandler(server.TerraHandler):
    def log_message(self, *args):
        pass


def png(size=(160, 90), color=(25, 80, 130)):
    result = io.BytesIO()
    Image.new("RGB", size, color).save(result, "PNG")
    return result.getvalue()


class PostprocessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.cache = root / "cache"
        self.cache.mkdir()
        self.models = root / "models"
        self.models.mkdir()
        binary = root / "realesrgan"
        binary.write_bytes(b"test binary")
        binary.chmod(0o755)
        for model in server.MODEL_CONFIGS:
            for ext in (".param", ".bin"):
                (self.models / (model + ext)).write_bytes(b"test weights")
        for name, value in (("AI_CACHE_DIR", str(self.cache)),
                            ("ESRGAN_MODELS", str(self.models)), ("ESRGAN_BIN", str(binary))):
            p = patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.calls = []
        self.failure = False
        self.wrong_size = False

        def fake_inference(cmd, **kwargs):
            def arg(flag):
                return cmd[cmd.index(flag) + 1]
            with Image.open(arg("-i")) as source:
                self.calls.append((cmd, source.size, source.getpixel((0, 0))))
                if self.failure:
                    return subprocess.CompletedProcess(cmd, 1, "", "test failure")
                scale = int(arg("-s"))
                size = source.size if self.wrong_size else (source.width * scale, source.height * scale)
                source.resize(size, Image.Resampling.NEAREST).save(arg("-o"))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        p = patch.object(server.subprocess, "run", side_effect=fake_inference)
        self.inference = p.start()
        self.addCleanup(p.stop)
        self.httpd = server.ReusableTCPServer(("127.0.0.1", 0), QuietHandler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def request(self, body=None, path="/api/ai-upscale?preserve_size=1&model=realesr-animevideov3-x2", method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=15)
        conn.request(method, path, body=body, headers={"Content-Type": "image/png"})
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return result

    def test_full_input_and_original_output_dimensions(self):
        for size in ((321, 181), (2048, 2048)):
            with self.subTest(size=size):
                original = png(size)
                status, headers, data = self.request(original)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/png")
                self.assertEqual(self.calls[-1][1], size)
                self.assertEqual(self.calls[-1][2], (25, 80, 130))
                with Image.open(io.BytesIO(data)) as output:
                    self.assertEqual(output.size, size)
                cmd = self.calls[-1][0]
                self.assertEqual(cmd[cmd.index("-n") + 1], "realesr-animevideov3")
                self.assertEqual(cmd[cmd.index("-s") + 1], "2")

    def test_cache_uses_input_and_model_contents(self):
        first = self.request(png())
        second = self.request(png())
        self.assertEqual(second[1]["X-Terra-Cache"], "hit")
        self.assertEqual(first[2], second[2])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.request(png(color=(1, 2, 3)))[1]["X-Terra-Cache"], "miss")
        (self.models / "realesr-animevideov3-x2.bin").write_bytes(b"updated weights")
        self.assertEqual(self.request(png())[1]["X-Terra-Cache"], "miss")
        self.assertEqual(len(self.calls), 3)

    def test_concurrent_identical_requests_compute_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.request(png()), range(4)))
        self.assertTrue(all(r[0] == 200 for r in results))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(sum(r[1]["X-Terra-Cache"] == "hit" for r in results), 3)

    def test_wrong_output_size_and_failed_job_are_not_cached(self):
        self.wrong_size = True
        self.assertEqual(self.request(png())[0], 500)
        self.wrong_size = False
        self.failure = True
        self.assertEqual(self.request(png())[0], 500)
        self.failure = False
        self.assertEqual(self.request(png())[1]["X-Terra-Cache"], "miss")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(list((self.cache / "postprocess").iterdir())), 1)

    def test_invalid_image_model_and_large_dimensions(self):
        self.assertEqual(self.request(b"not an image")[0], 400)
        self.assertEqual(self.request(png(), path="/api/ai-upscale?preserve_size=1&model=unknown")[0], 400)
        with patch.object(server, "MAX_INPUT_PIXELS", 100):
            self.assertEqual(self.request(png())[0], 413)
        self.assertEqual(len(self.calls), 0)

    def test_missing_dependencies_and_timeout(self):
        with patch.object(server, "Image", None):
            self.assertEqual(self.request(png())[0], 503)
        with patch.object(server, "has_esrgan", return_value=False):
            self.assertEqual(self.request(png())[0], 503)
        with patch.object(server.subprocess, "run", side_effect=subprocess.TimeoutExpired("esrgan", 600)):
            self.assertEqual(self.request(png())[0], 504)
        self.assertEqual(len(list((self.cache / "postprocess").iterdir())), 0)

    def test_legacy_jpeg_hit_has_correct_mime_and_clear_includes_png_cache(self):
        old = self.cache / "old.jpg"
        old.write_bytes(b"existing jpeg")
        status, headers, data = self.request(png(), path="/api/ai-upscale?key=old.jpg")
        self.assertEqual((status, headers["Content-Type"], data), (200, "image/jpeg", b"existing jpeg"))
        self.request(png())
        status, _, data = self.request(path="/api/ai-cache", method="DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["removed"], 2)
        self.assertEqual(list((self.cache / "postprocess").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
