"""反无人机系统 —— 轻量 mock 后端（无依赖，纯 stdlib）。

作用：不跑真后端，只在 17800 端口模拟 `docs/api.md` 里前端用到的接口，
返回一套"有任务、有框、有告警"的演示数据，让前端页面动态地跑起来。

启动：
    python mock_server.py            # 默认 17800
    python mock_server.py 17801      # 指定端口

配套：
    gen_assets.py / gen_video.py 生成合成无人机海报、逐帧图和演示视频
    前端静态站用 serve.py 跑在 17880（config.js 里 apiPort=17800）
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 17800

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 24, 15, 30, 0, tzinfo=TZ)


def iso(dt: datetime) -> str:
    return dt.astimezone(TZ).isoformat(timespec="seconds")


def ago(seconds: int) -> str:
    return iso(NOW - timedelta(seconds=seconds))


# ---------------------------------------------------------------- 基础数据

USERS = {
    "admin": {"id": 1, "username": "admin", "display_name": "系统管理员", "role": "admin",
              "is_active": True, "last_login_at": iso(NOW)},
    "member": {"id": 2, "username": "member", "display_name": "成员C", "role": "user",
               "is_active": True, "last_login_at": None},
}

MEDIA = {
    14: {"id": 14, "owner_id": 1, "original_name": "合成无人机演示.webm",
         "media_type": "video", "status": "ready", "width": 3840, "height": 2160,
         "has_ir": False, "ir_width": None, "ir_height": None, "fps": 25.0,
         "duration_ms": 2400, "total_frames": 60, "frame_stride": 1,
         "size_bytes": 86899, "created_at": ago(3600 * 6)},
    38: {"id": 38, "owner_id": 1, "original_name": "avid_frame272.jpg",
         "media_type": "image", "status": "ready", "width": 640, "height": 512,
         "has_ir": False, "ir_width": None, "ir_height": None, "fps": None,
         "duration_ms": None, "total_frames": 1, "frame_stride": 1,
         "size_bytes": 47000, "created_at": ago(3600 * 3)},
}

REGIONS = {
    41: {"id": 41, "owner_id": 1, "media_id": 14, "name": "重点空域", "shape_type": "rect",
         "points": [[0.42, 0.50], [0.70, 0.50], [0.70, 0.78], [0.42, 0.78]],
         "is_active": True, "created_at": ago(3600 * 5)},
    42: {"id": 42, "owner_id": 1, "media_id": 38, "name": "警戒区", "shape_type": "rect",
         "points": [[0.30, 0.25], [0.70, 0.25], [0.70, 0.75], [0.30, 0.75]],
         "is_active": True, "created_at": ago(3600 * 3)},
}

EVIDENCE_RGB = json.dumps({
    "segments": [{"index": 0, "base": "rgb", "candidate": "rgb",
                  "mean_conf": 0.71, "pending": False, "switched": False}],
    "thresholds": {"brightness": 40, "contrast": 25, "sharpness": 100},
}, ensure_ascii=False)

EVIDENCE_FUSION = json.dumps({
    "segments": [{"index": 0, "base": "fusion", "candidate": "fusion",
                  "mean_conf": 0.58, "pending": False, "switched": False}],
    "thresholds": {"brightness": 40, "contrast": 25, "sharpness": 100},
}, ensure_ascii=False)


def make_task(tid, media_id, requested_mode, actual_mode, reason, evidence,
              status, frames_processed, elapsed_ms, inference_ms_total,
              queued_ago, created_ago):
    m = MEDIA[media_id]
    return {
        "id": tid, "owner_id": 1, "media_id": media_id,
        "media": {k: m[k] for k in ("id", "original_name", "media_type", "width", "height",
                                    "fps", "total_frames", "duration_ms", "frame_stride",
                                    "has_ir", "size_bytes")},
        "requested_mode": requested_mode, "actual_mode": actual_mode,
        "decision_reason": reason, "decision_evidence": evidence,
        "ref_modality": "rgb", "status": status, "error_message": None,
        "model_version": "yolo11s", "confidence_threshold": 0.25, "iou_threshold": 0.45,
        "imgsz": 960 if media_id == 14 else 320,
        "queued_at": ago(queued_ago), "started_at": ago(queued_ago - 1),
        "finished_at": None if status in ("pending", "running") else ago(queued_ago - 1 - 8),
        "elapsed_ms": elapsed_ms, "inference_ms_total": inference_ms_total,
        "frames_processed": frames_processed, "created_at": ago(created_ago),
    }


TASKS = {
    17: make_task(17, 14, "auto", "rgb", "光照与图像质量正常，使用可见光单模态",
                 EVIDENCE_RGB, "succeeded", 60, 7430, 6900, 3600, 4000),
    18: make_task(18, 14, "rgb", "rgb", "仅提供可见光素材，使用可见光单模态",
                 EVIDENCE_RGB, "succeeded", 60, 8120, 7510, 3000, 3400),
    19: make_task(19, 38, "auto", "rgb", "单张图片，默认可见光单模态",
                 None, "succeeded", 1, 934, 820, 2000, 2300),
    20: make_task(20, 14, "auto", None, None, None, "running", 30, None, None, 300, 600),
}

ALERTS = {
    301: {"id": 301, "owner_id": 1, "task_id": 17, "media_id": 14, "region_id": 41,
         "detection_id": 9001, "frame_index": 28, "frame_ts_ms": 1120, "score_max": 0.88,
         "snapshot_path": "frames/14/00028.jpg", "status": "unconfirmed",
         "confirmed_by_id": None, "confirmed_at": None, "occurrence_count": 12,
         "first_seen_at": ago(3900), "last_seen_at": ago(3800), "created_at": ago(3900),
         "snapshot_url": "/media/14/frames/28", "media_name": "合成无人机演示.mp4"},
    302: {"id": 302, "owner_id": 1, "task_id": 17, "media_id": 14, "region_id": 41,
         "detection_id": 9002, "frame_index": 40, "frame_ts_ms": 1600, "score_max": 0.81,
         "snapshot_path": "frames/14/00040.jpg", "status": "confirmed",
         "confirmed_by_id": 1, "confirmed_at": ago(3500), "occurrence_count": 6,
         "first_seen_at": ago(3600), "last_seen_at": ago(3520), "created_at": ago(3600),
         "snapshot_url": "/media/14/frames/40", "media_name": "合成无人机演示.mp4"},
}

_next_task = 100
_next_media = 100
_next_region = 100
_next_detection = 10000


# ---------------------------------------------------------------- 检测数据生成

def cx_at(i: int) -> float:
    """与 assets/video_14.mp4 对应的 60 帧合成无人机动画。"""
    return 0.10 + 0.0135 * i


def in_video_region(i: int) -> bool:
    return 0.42 <= cx_at(i) <= 0.70


def build_frames(media_id: int, count: int) -> list[dict]:
    frames = []
    for i in range(count):
        if media_id == 38:
            frames.append({"frame_index": 0, "frame_ts_ms": 0, "target_count": 1,
                           "intrusion_count": 1, "max_score": 0.67, "inference_ms": 42,
                           "has_image": True, "state": None})
            break
        present = i >= 4
        intr = present and in_video_region(i)
        score = round(0.66 + 0.26 * abs(__import__("math").sin(i / 8)), 3) if present else None
        frames.append({
            "frame_index": i, "frame_ts_ms": i * 40,
            "target_count": 1 if present else 0,
            "intrusion_count": 1 if intr else 0,
            "max_score": score, "inference_ms": 30 + (i % 5) * 3,
            "has_image": intr, "state": None,
        })
    return frames


def build_detections(media_id: int, count: int) -> list[dict]:
    global _next_detection
    dets = []
    for i in range(count):
        if media_id == 38:
            dets.append(det(i, 0, 0.55, 0.45, 0.67, "confirmed", True))
            break
        present = i >= 4
        if not present:
            continue
        cx = cx_at(i)
        score = round(0.66 + 0.26 * abs(__import__("math").sin(i / 8)), 3)
        state = "tentative" if i < 7 else "confirmed"
        dets.append(det(i, i * 40, cx, 0.62, score, state, True))
        # 每 7 帧加一个"重影"静态框，演示 dashed 样式和「合并重叠框」开关
        if i >= 7 and i % 7 == 0:
            dets.append(det(i, i * 40, cx + 0.03, 0.63, 0.45, "static", False, track_id=2))
    return dets


def det(frame_index, ts_ms, cx, cy, score, state, alert_allowed, track_id=1):
    global _next_detection
    _next_detection += 1
    return {
        "id": _next_detection, "frame_index": frame_index, "frame_ts_ms": ts_ms,
        "class_name": "drone", "score": score,
        "x1": round(cx - 0.045, 4), "y1": round(cy - 0.03, 4),
        "x2": round(cx + 0.045, 4), "y2": round(cy + 0.03, 4),
        "track_id": track_id, "track_state": state, "alert_allowed": alert_allowed,
        "ref_modality": "rgb",
    }


def task_frames(task: dict) -> list[dict]:
    n = task["frames_processed"] if task["status"] in ("running",) else \
        (task["media"]["total_frames"] if task["media"]["media_type"] == "video" else 1)
    return build_frames(task["media_id"], n)


def task_detections(task: dict) -> list[dict]:
    n = task["frames_processed"] if task["status"] == "running" else \
        (task["media"]["total_frames"] if task["media"]["media_type"] == "video" else 1)
    return build_detections(task["media_id"], n)


# ---------------------------------------------------------------- HTTP

def _cors() -> dict:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, DELETE, PATCH, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type",
        "Cache-Control": "no-store",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "MockBackend/1.0"

    # ---- 基础 ----
    def log_message(self, fmt, *args):  # 静音，避免刷屏
        pass

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in _cors().items():
            self.send_header(k, v)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _error(self, code, err_code, message, http=400):
        self._json({"code": err_code, "message": message, "detail": None}, http)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return {}

    def _current_user(self):
        auth = self.headers.get("Authorization") or ""
        m = re.match(r"Bearer\s+mock-(.+)$", auth)
        username = m.group(1) if m else "admin"
        return USERS.get(username, USERS["admin"])

    # ---- 路由 ----
    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in _cors().items():
            self.send_header(k, v)
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)

        if path == "/health":
            return self._json({"status": "ok"})
        if path == "/api/auth/me":
            return self._json(self._current_user())
        if path == "/api/detect-tasks":
            return self._list_tasks(q)
        m = re.match(r"^/api/detect-tasks/(\d+)/frames$", path)
        if m:
            return self._json(task_frames(self._get_task(int(m.group(1)))))
        m = re.match(r"^/api/detect-tasks/(\d+)/detections$", path)
        if m:
            return self._json(task_detections(self._get_task(int(m.group(1)))))
        m = re.match(r"^/api/detect-tasks/(\d+)/render$", path)
        if m:
            video_name, video_type, extension = self._video_asset_info()
            return self._file(video_name, video_type,
                              f'task{int(m.group(1))}_annotated.{extension}', attach=True)
        m = re.match(r"^/api/detect-tasks/(\d+)$", path)
        if m:
            return self._json(self._get_task(int(m.group(1))))
        if path == "/api/regions":
            return self._json([r for r in REGIONS.values() if r["media_id"] == int(q.get("media_id", ["14"])[0])])
        if path == "/api/alerts":
            return self._list_alerts(q)
        m = re.match(r"^/api/media/(\d+)/poster$", path)
        if m:
            fname = "poster_38.jpg" if int(m.group(1)) == 38 else "poster_14.jpg"
            return self._file(fname, "image/jpeg")
        m = re.match(r"^/api/media/(\d+)/video$", path)
        if m:
            video_name, video_type, extension = self._video_asset_info()
            return self._file(video_name, video_type, f'合成无人机演示.{extension}')
        m = re.match(r"^/api/media/(\d+)/frames/(\d+)$", path)
        if m:
            mid, fi = int(m.group(1)), int(m.group(2))
            if mid == 38:
                return self._file("frame_38_0.jpg", "image/jpeg")
            f = ASSETS / f"frames_14/{fi:05d}.jpg"
            return self._file(f"frames_14/{fi:05d}.jpg" if f.exists() else "poster_14.jpg", "image/jpeg")
        return self._error(404, "RESOURCE_NOT_FOUND", "接口不存在", 404)

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        body = self._read_json()
        self._raw_body = b""
        if path == "/api/media":
            # 上传走 multipart/form-data，不是 JSON，单独读原始体取文件名
            n = int(self.headers.get("Content-Length") or 0)
            self._raw_body = self.rfile.read(n) if n else b""

        if path == "/api/auth/login":
            return self._login(body)
        if path == "/api/auth/register":
            return self._register(body)
        if path == "/api/auth/logout":
            return self._json({})
        if path == "/api/detect-tasks":
            return self._create_task(body)
        m = re.match(r"^/api/detect-tasks/(\d+)/cancel$", path)
        if m:
            return self._cancel(int(m.group(1)))
        m = re.match(r"^/api/detect-tasks/(\d+)/retry$", path)
        if m:
            return self._json(self._get_task(int(m.group(1))), 202)
        if path == "/api/detect-tasks/bulk-delete":
            return self._json({"deleted": len(body.get("ids", [])), "skipped": [], "missing": []})
        if path == "/api/regions":
            return self._create_region(body)
        if path == "/api/media":
            return self._upload(body)
        m = re.match(r"^/api/alerts/(\d+)/confirm$", path)
        if m:
            return self._confirm_alert(int(m.group(1)))
        return self._error(404, "RESOURCE_NOT_FOUND", "接口不存在", 404)

    def do_DELETE(self):
        m = re.match(r"^/api/detect-tasks/(\d+)$", self.path)
        if m:
            self.send_response(204)
            for k, v in _cors().items():
                self.send_header(k, v)
            self.end_headers()
            return
        return self._error(404, "RESOURCE_NOT_FOUND", "接口不存在", 404)

    # ---- 业务 ----
    def _get_task(self, tid: int) -> dict:
        t = TASKS.get(tid)
        if t:
            return t
        # 未收录的任务（例如上传后新建的）→ 给一个已完成的视频任务，保证详情页有数据
        return make_task(tid, 14, "auto", "rgb", "光照与图像质量正常，使用可见光单模态",
                         EVIDENCE_RGB, "succeeded", 60, 7200, 6800, 300, 500)

    def _list_tasks(self, q):
        items = sorted(TASKS.values(), key=lambda t: -t["id"])
        if q.get("status"):
            items = [t for t in items if t["status"] == q["status"][0]]
        if q.get("requested_mode"):
            items = [t for t in items if t["requested_mode"] == q["requested_mode"][0]]
        if q.get("q"):
            kw = q["q"][0].lower()
            items = [t for t in items if kw in (t["media"]["original_name"] or "").lower()]
        total = len(items)
        page = int(q.get("page", ["1"])[0])
        size = int(q.get("page_size", ["20"])[0])
        items = items[(page - 1) * size: page * size]
        return self._json({"items": items, "total": total, "page": page, "page_size": size})

    def _list_alerts(self, q):
        items = sorted(ALERTS.values(), key=lambda a: -a["id"])
        if q.get("status"):
            items = [a for a in items if a["status"] == q["status"][0]]
        total = len(items)
        page = int(q.get("page", ["1"])[0])
        size = int(q.get("page_size", ["20"])[0])
        items = items[(page - 1) * size: page * size]
        return self._json({"items": items, "total": total, "page": page, "page_size": size})

    def _login(self, body):
        username = body.get("username", "")
        if username == "admin":
            user = USERS["admin"]
        else:
            user = USERS.setdefault(username, {
                "id": 100 + len(USERS), "username": username,
                "display_name": username, "role": "user",
                "is_active": True, "last_login_at": iso(NOW),
            })
        return self._json({
            "access_token": f"mock-{username}", "token_type": "bearer",
            "expires_in": 43200, "user": user,
        })

    def _register(self, body):
        username = body.get("username", "")
        if username in USERS:
            return self._error(409, "AUTH_USERNAME_TAKEN", "该用户名已被占用", 409)
        user = USERS[username] = {
            "id": 100 + len(USERS), "username": username,
            "display_name": body.get("display_name") or username,
            "role": "user", "is_active": True, "last_login_at": None,
        }
        return self._json(user, 201)

    def _create_task(self, body):
        global _next_task
        _next_task += 1
        media_id = body.get("media_id", 14)
        m = MEDIA.get(media_id, MEDIA[14])
        t = make_task(_next_task, m["id"], body.get("requested_mode", "auto"), "rgb",
                      "光照与图像质量正常，使用可见光单模态", EVIDENCE_RGB,
                      "succeeded", 60, 7200, 6800, 5, 5)
        TASKS[_next_task] = t
        return self._json(t, 202)

    def _cancel(self, tid):
        t = TASKS.get(tid)
        if t and t["status"] in ("pending", "running"):
            t["status"] = "cancelled"
            t["error_message"] = "用户取消"
            t["finished_at"] = iso(NOW)
        return self._json(TASKS.get(tid, self._get_task(tid)))

    def _create_region(self, body):
        global _next_region
        _next_region += 1
        r = {
            "id": _next_region, "owner_id": 1, "media_id": body.get("media_id", 14),
            "name": body.get("name", "默认区域"), "shape_type": body.get("shape_type", "rect"),
            "points": body.get("points", [[0.2, 0.2], [0.6, 0.2], [0.6, 0.6], [0.2, 0.6]]),
            "is_active": True, "created_at": iso(NOW),
        }
        REGIONS[_next_region] = r
        return self._json(r, 201)

    def _upload(self, body):
        # multipart 里取文件名（能拿到就展示，拿不到给默认名）
        global _next_media
        _next_media += 1
        raw = getattr(self, "_raw_body", b"")
        name_m = re.search(rb'filename="([^"]+)"', raw)
        name = name_m.group(1).decode("utf-8", "ignore") if name_m else "上传素材.mp4"
        is_image = name.lower().endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp"))
        m = {
            "id": _next_media, "owner_id": 1, "original_name": name,
            "media_type": "image" if is_image else "video",
            "status": "ready", "width": 640, "height": 512 if is_image else 360,
            "has_ir": b'name="ir_file"' in raw, "ir_width": None, "ir_height": None,
            "fps": None if is_image else 25.0,
            "duration_ms": None if is_image else 2400,
            "total_frames": 1 if is_image else 60, "frame_stride": 1,
            "size_bytes": 100000, "created_at": iso(NOW),
        }
        MEDIA[_next_media] = m
        return self._json(m, 201)

    def _confirm_alert(self, aid):
        a = ALERTS.get(aid)
        if not a:
            return self._error(404, "RESOURCE_NOT_FOUND", "告警不存在", 404)
        if a["status"] == "confirmed":
            return self._error(409, "ALERT_ALREADY_CONFIRMED", "该告警已确认过", 409)
        a["status"] = "confirmed"
        a["confirmed_by_id"] = 1
        a["confirmed_at"] = iso(NOW)
        return self._json({"id": a["id"], "status": a["status"],
                           "confirmed_by_id": a["confirmed_by_id"], "confirmed_at": a["confirmed_at"]})

    def _video_asset_info(self):
        if (ASSETS / "video_14.webm").exists():
            return "video_14.webm", "video/webm", "webm"
        return "video_14.mp4", "video/mp4", "mp4"

    def _file(self, rel: str, ctype: str, filename: str | None = None, attach: bool = False):
        p = ASSETS / rel
        if not p.exists():
            return self._error(404, "RESOURCE_NOT_FOUND", f"缺素材 {rel}", 404)
        extra = {}
        if filename and attach:
            extra["Content-Disposition"] = f'attachment; filename="{filename}"'
        self._send(200, p.read_bytes(), ctype, extra)


def main():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[mock] 反无人机 mock 后端已启动 http://localhost:{PORT}  (Ctrl+C 停止)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
