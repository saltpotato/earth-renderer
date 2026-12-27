#!/usr/bin/env python3
"""Local dev server for TERRA Earth Raytracer with persistent disk cache & local Real-ESRGAN GPU upscaling."""

import functools
import hashlib
import http.server
import io
import json
import os
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import urllib.parse

try:
    from PIL import Image
except ImportError:
    Image = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AI_CACHE_DIR = os.path.join(BASE_DIR, "textures", "ai_cache")
ESRGAN_DIR = os.path.join(BASE_DIR, "tools", "realesrgan")
ESRGAN_BIN = os.path.join(ESRGAN_DIR, "realesrgan-ncnn-vulkan")
ESRGAN_MODELS = os.path.join(ESRGAN_DIR, "models")
os.makedirs(AI_CACHE_DIR, exist_ok=True)

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
MODEL_CONFIGS = {
    "realesrgan-x4plus": ("realesrgan-x4plus", 4),
    "realesr-animevideov3-x2": ("realesr-animevideov3", 2),
    "realesr-animevideov3-x4": ("realesr-animevideov3", 4),
}
PIPELINE_VERSION = "native-png-lanczos-v1"
MAX_PAYLOAD = 64 * 1024 * 1024
MAX_INPUT_PIXELS = 4096 * 4096
MAX_OUTPUT_PIXELS = 8192 * 8192
GPU_LOCK = threading.Lock()


def has_esrgan():
    return os.path.isfile(ESRGAN_BIN) and os.access(ESRGAN_BIN, os.X_OK)


@functools.lru_cache(maxsize=16)
def _file_digest(path, signature):
    # The stat signature invalidates the memoized digest after a model update.
    digest = hashlib.sha256()
    with open(path, "rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def model_fingerprint(model):
    paths = [ESRGAN_BIN] + [
        os.path.join(ESRGAN_MODELS, model + ext) for ext in (".param", ".bin")
    ]
    hashes = []
    for path in paths:
        stat = os.stat(path)
        hashes.append(_file_digest(path, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)))
    return hashes


def image_type(path):
    return "image/jpeg" if path.endswith((".jpg", ".jpeg")) else (
        "image/webp" if path.endswith(".webp") else "image/png"
    )


class TerraHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def _safe_cache_path(self, name):
        if not name or not SAFE_NAME_RE.match(name) or ".." in name:
            return None
        return os.path.join(AI_CACHE_DIR, name)

    def _json_error(self, status, message):
        payload = json.dumps({"error": message}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_image(self, path, cache_hit=False):
        with open(path, "rb") as src:
            data = src.read()
        self.send_response(200)
        self.send_header("Content-Type", image_type(path))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Terra-Cache", "hit" if cache_hit else "miss")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/ai-cache":
            files = sorted(
                f for f in os.listdir(AI_CACHE_DIR)
                if f.endswith((".png", ".jpg", ".jpeg", ".webp"))
            )
            payload = json.dumps({
                "count": len(files),
                "files": files,
                "esrgan": has_esrgan(),
                "preserveSize": Image is not None,
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path.startswith("/api/ai-cache/"):
            name = self.path[len("/api/ai-cache/"):].split("?", 1)[0]
            cache_path = self._safe_cache_path(name)
            if cache_path is None or not os.path.isfile(cache_path):
                self.send_error(404, "Not cached")
                return
            self._send_image(cache_path, cache_hit=True)
            return

        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/ai-upscale":
            self.send_error(404, "Not found")
            return

        if not has_esrgan():
            self._json_error(503, "Real-ESRGAN ist nicht installiert. Original-PNG ist weiterhin verfügbar.")
            return

        qs = urllib.parse.parse_qs(parsed.query)
        name = (qs.get("key") or [""])[0]
        model = (qs.get("model") or ["realesrgan-x4plus"])[0]
        if model not in MODEL_CONFIGS:
            self._json_error(400, "Unbekanntes Real-ESRGAN-Modell.")
            return
        cli_model, scale = MODEL_CONFIGS[model]
        preserve_size = (qs.get("preserve_size") or ["0"])[0] == "1"
        if preserve_size and Image is None:
            self._json_error(503, "Für PNG-Nachbearbeitung bitte Pillow installieren (requirements.txt).")
            return
        cache_path = None if preserve_size else self._safe_cache_path(name)
        if not preserve_size and (cache_path is None or not name.endswith((".png", ".jpg", ".jpeg"))):
            self._json_error(400, "Invalid cache key")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_PAYLOAD:
            self._json_error(413, "Invalid payload size")
            return
        in_bytes = self.rfile.read(length)
        if len(in_bytes) != length:
            self._json_error(400, "Incomplete image")
            return

        dimensions = None
        try:
            if preserve_size:
                with Image.open(io.BytesIO(in_bytes)) as source:
                    width, height = dimensions = source.size
                    if width * height > MAX_INPUT_PIXELS or width * height * scale * scale > MAX_OUTPUT_PIXELS:
                        self._json_error(413, "Bild zu groß für dieses Modell. Die Eingabe wird nicht verkleinert.")
                        return
                    source.verify()
                # Include source bytes, model weights, executable and every output option.
                settings = json.dumps([PIPELINE_VERSION, model, scale, dimensions,
                                       model_fingerprint(model)], sort_keys=True).encode()
                key = hashlib.sha256(settings + b"\0" + in_bytes).hexdigest() + ".png"
                cache_dir = os.path.join(AI_CACHE_DIR, "postprocess")
                os.makedirs(cache_dir, exist_ok=True)
                cache_path = os.path.join(cache_dir, key)
        except FileNotFoundError:
            self._json_error(503, "Real-ESRGAN-Modelldateien fehlen.")
            return
        except Exception:
            self._json_error(400, "Ungültiges oder nicht unterstütztes Eingabebild.")
            return

        try:
            out_fmt = "jpg" if cache_path.endswith((".jpg", ".jpeg")) else "png"
            # Check, compute and publish under one lock: concurrent identical requests
            # must not launch duplicate GPU jobs or overwrite each other's temp files.
            with GPU_LOCK:
                hit = os.path.isfile(cache_path)
                if not hit:
                    with tempfile.TemporaryDirectory(dir=os.path.dirname(cache_path)) as work:
                        tmp_in = os.path.join(work, "input.png" if preserve_size else "input.jpg")
                        tmp_out = os.path.join(work, "upscaled." + out_fmt)
                        if preserve_size:
                            with Image.open(io.BytesIO(in_bytes)) as source:
                                source.convert("RGB").save(tmp_in, "PNG")
                        else:
                            with open(tmp_in, "wb") as dest:
                                dest.write(in_bytes)
                        cmd = [ESRGAN_BIN, "-i", tmp_in, "-o", tmp_out,
                               "-m", ESRGAN_MODELS, "-n", cli_model,
                               "-s", str(scale), "-t", "256", "-f", out_fmt]
                        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                        if res.returncode != 0 or not os.path.isfile(tmp_out):
                            self._json_error(500, "Real-ESRGAN konnte das Bild nicht verarbeiten.")
                            return
                        if preserve_size:
                            with Image.open(tmp_out) as result:
                                expected = (dimensions[0] * scale, dimensions[1] * scale)
                                if result.size != expected:
                                    self._json_error(500, "Real-ESRGAN lieferte eine unerwartete Bildgröße.")
                                    return
                                native = result.resize(dimensions, Image.Resampling.LANCZOS)
                            tmp_out = os.path.join(work, "native.png")
                            native.save(tmp_out, "PNG")
                            native.close()
                        os.replace(tmp_out, cache_path)
                self._send_image(cache_path, cache_hit=hit)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except subprocess.TimeoutExpired:
            self._json_error(504, "Real-ESRGAN hat das Zeitlimit überschritten. Original-PNG ist weiterhin verfügbar.")
        except Exception:
            self._json_error(500, "Bildnachbearbeitung fehlgeschlagen.")

    def do_PUT(self):
        if not self.path.startswith("/api/ai-cache/"):
            self.send_error(400, "Invalid path")
            return
        name = self.path[len("/api/ai-cache/"):].split("?", 1)[0]
        cache_path = self._safe_cache_path(name)
        if cache_path is None:
            self.send_error(400, "Invalid cache key")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_PAYLOAD:
            self.send_error(413, "Payload too large or empty")
            return
        data = self.rfile.read(length)
        if len(data) != length:
            self._json_error(400, "Incomplete image")
            return
        with GPU_LOCK, tempfile.TemporaryDirectory(dir=AI_CACHE_DIR) as work:
            tmp = os.path.join(work, "upload")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cache_path)
        self.send_response(204)
        self.end_headers()

    def do_DELETE(self):
        if self.path == "/api/ai-cache":
            removed = 0
            with GPU_LOCK:
                for directory in (AI_CACHE_DIR, os.path.join(AI_CACHE_DIR, "postprocess")):
                    if not os.path.isdir(directory):
                        continue
                    for f in os.listdir(directory):
                        if f.endswith((".png", ".jpg", ".jpeg", ".webp")):
                            os.remove(os.path.join(directory, f))
                            removed += 1
            payload = json.dumps({"removed": removed}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_error(404, "Not found")


class ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


if __name__ == "__main__":
    PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    with ReusableTCPServer(("", PORT), TerraHandler) as httpd:
        mode = "Real-ESRGAN Metal GPU READY" if has_esrgan() else "Cache only"
        print(f"TERRA server listening on http://localhost:{PORT} ({mode}, cache: {AI_CACHE_DIR})", flush=True)
        httpd.serve_forever()

