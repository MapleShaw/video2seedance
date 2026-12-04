"""
test_server.py

本地服务的安全边界（Host / Origin / 静态白名单 / 路径穿越）、Range、API 形状与 job 持久化。
重试 / 补传时阶段重置、服务重启时标记中断阶段、DELETE 只移除任务记录。
修改意见接口：附件上传校验、提交意见与 409、列出各轮、恢复版本、revise 任务重试与重启恢复。
服务起在随机端口、根目录是临时目录；pipeline 执行用假 runner 代替，不联网、不调 LLM。
"""

import http.client
import io
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import server  # noqa: E402
import revisions  # noqa: E402
from domain import ErrorCode  # noqa: E402
from pipeline import Job  # noqa: E402
from server import JobStore, JsonFileJobRepository, Server, parse_range, upload_name  # noqa: E402

VIDEO = bytes(range(256)) * 4
PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)
MP4 = b"\x00\x00\x00\x18ftypisom" + bytes(64)
LINK = "https://v.douyin.com/AbC123xy/"
FILES = "/api/cases/1129_001/feedback-files"
REVISIONS = "/api/cases/1129_001/revisions"


class PureTest(unittest.TestCase):
    def test_parse_range(self):
        self.assertEqual(parse_range("bytes=10-19", 100), (10, 19))
        self.assertEqual(parse_range("bytes=90-", 100), (90, 99))
        self.assertEqual(parse_range("bytes=-5", 100), (95, 99))
        self.assertEqual(parse_range("bytes=50-500", 100), (50, 99))
        for bad in ("bytes=100-", "bytes=-0", "bytes=-", "bytes=5-1", "bytes=0-1,4-5", "items=0-1"):
            self.assertIsNone(parse_range(bad, 100), bad)
        self.assertIsNone(parse_range("bytes=0-", 0))

    def test_upload_name(self):
        self.assertEqual(upload_name("../../etc/évil\x00.mp4"), "évil.mp4")
        self.assertEqual(upload_name("C:\\Users\\me\\clip.MOV"), "clip.MOV")
        self.assertEqual(upload_name(None), "")

    def test_refuses_port_held_on_wildcard(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.bind(("0.0.0.0", 0))
        holder.listen()
        port = holder.getsockname()[1]
        try:
            self.assertTrue(server.port_taken("127.0.0.1", port))
            err = io.StringIO()
            with (mock.patch.object(sys, "argv", ["server.py", "--port", str(port)]),
                  mock.patch.object(server, "JobStore") as store, mock.patch("sys.stderr", err)):
                self.assertEqual(server.main(), 1)
            store.assert_not_called()
            self.assertIn("--port", err.getvalue())
        finally:
            holder.close()
        self.assertFalse(server.port_taken("127.0.0.1", port))


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "output" / "1129_001").mkdir(parents=True)
        (self.root / "output" / "index.html").write_text("<html>index</html>", encoding="utf-8")
        (self.root / "output" / "1129_001" / "report.html").write_text("<html>report</html>", encoding="utf-8")
        (self.root / "downloads" / "1129").mkdir(parents=True)
        (self.root / "downloads" / "1129" / "1.mp4").write_bytes(VIDEO)
        (self.root / "goodcase").mkdir()
        (self.root / "goodcase" / "video01.md").write_text("prompt", encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "server.py").write_text("source", encoding="utf-8")
        (self.root / ".env").write_text("GEMINI_API_KEY=secret", encoding="utf-8")
        self.outcomes = []
        self.runs = []
        quiet = mock.patch.object(server.Handler, "log_message", lambda *args: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.start()

    def start(self):
        self.store = JobStore(self.root, runner=self.fake_run)
        self.store.start(1)
        self.httpd = Server(("127.0.0.1", 0), self.store)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def fake_run(self, job, root):
        self.runs.append(job["id"])
        status = self.outcomes.pop(0) if self.outcomes else "done"
        if status != "done":
            job.fail_stage(status)
        job.update(status=status, step="完成" if status == "done" else status, case_id=job["case_id"] or "1129_002")

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def post_json(self, path, obj, headers=None):
        resp, data = self.request("POST", path, json.dumps(obj).encode(),
                                  {"Content-Type": "application/json", **(headers or {})})
        return resp, json.loads(data or b"{}")

    def wait_status(self, job_id, *statuses):
        for _ in range(200):
            job = self.store.get(job_id)
            if job and job["status"] in statuses and job_id not in self.store.busy:
                return job
            time.sleep(0.01)
        self.fail(f"job {job_id} 没有进入 {statuses}")

    def test_host_header_is_checked(self):
        resp, _ = self.request("GET", "/output/index.html", headers={"Host": "evil.example:80"})
        self.assertEqual(resp.status, 403)
        resp, _ = self.request("GET", "/output/index.html", headers={"Host": f"localhost:{self.port}"})
        self.assertEqual(resp.status, 200)

    def test_root_redirect_favicon_and_html_no_cache(self):
        resp, _ = self.request("GET", "/")
        self.assertEqual((resp.status, resp.getheader("Location")), (302, "/output/index.html"))
        resp, _ = self.request("GET", "/favicon.ico")
        self.assertEqual(resp.status, 204)
        resp, body = self.request("GET", "/output/1129_001/report.html")
        self.assertEqual((resp.status, body), (200, b"<html>report</html>"))
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        resp, body = self.request("GET", "/goodcase/video01.md")
        self.assertEqual((resp.status, body), (200, b"prompt"))

    def test_static_whitelist_and_traversal(self):
        (self.root / "output" / ".jobs.json").write_text("[]", encoding="utf-8")
        for path in ("/.env", "/src/server.py", "/output/../.env", "/output/%2e%2e/.env",
                     "/downloads/..%2f.env", "/output/.jobs.json", "/output", "/output/1129_001/",
                     "/output/%00.html", "/output/..\\.env"):
            resp, body = self.request("GET", path)
            self.assertEqual(resp.status, 404, path)
            self.assertNotIn(b"secret", body)

    def test_range_requests(self):
        resp, body = self.request("GET", "/downloads/1129/1.mp4", headers={"Range": "bytes=10-19"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(body, VIDEO[10:20])
        self.assertEqual(resp.getheader("Content-Range"), f"bytes 10-19/{len(VIDEO)}")
        self.assertEqual(resp.getheader("Content-Type"), "video/mp4")
        resp, body = self.request("GET", "/downloads/1129/1.mp4", headers={"Range": "bytes=-4"})
        self.assertEqual((resp.status, body), (206, VIDEO[-4:]))
        resp, _ = self.request("GET", "/downloads/1129/1.mp4", headers={"Range": "bytes=99999-"})
        self.assertEqual((resp.status, resp.getheader("Content-Range")), (416, f"bytes */{len(VIDEO)}"))
        resp, body = self.request("GET", "/downloads/1129/1.mp4")
        self.assertEqual((resp.status, body, resp.getheader("Accept-Ranges")), (200, VIDEO, "bytes"))
        resp, body = self.request("HEAD", "/downloads/1129/1.mp4")
        self.assertEqual((resp.status, body, resp.getheader("Content-Length")), (200, b"", str(len(VIDEO))))

    def test_health_shape(self):
        with (mock.patch.object(server, "yt_dlp_version", return_value="2026.10.26"),
              mock.patch.object(server, "available_clis", return_value=["claude"])):
            resp, body = self.request("GET", "/api/health")
        data = json.loads(body)
        self.assertEqual(resp.status, 200)
        self.assertEqual(set(data), {"ok", "tools", "analyzers", "agent_clis", "cookies_browser"})
        self.assertEqual(set(data["tools"]), {"yt_dlp", "ffmpeg"})
        self.assertEqual(data["tools"]["yt_dlp"], "2026.10.26")
        self.assertEqual(set(data["analyzers"]), {"gemini", "frames", "agent"})
        self.assertTrue(data["analyzers"]["agent"])
        self.assertEqual(data["agent_clis"], ["claude"])

    def test_create_job(self):
        resp, data = self.post_json("/api/jobs", {"input": "一段没有链接的文字"})
        self.assertEqual(resp.status, 400)
        self.assertIn("链接", data["error"])
        resp, data = self.post_json("/api/jobs", {"input": LINK, "analyzer": "nope"})
        self.assertEqual(resp.status, 400)
        resp, data = self.post_json("/api/jobs", {"input": f"复制打开抖音 {LINK} 看看", "style_hint": "暗黑仙侠"})
        self.assertEqual(resp.status, 201)
        self.assertEqual(set(data), {"id", "case_id", "input", "url", "platform", "analyzer", "style_hint",
                                     "origin", "status", "step", "error", "log", "created_at", "updated_at",
                                     "video", "report", "next", "agent_cli", "progress", "stages", "kind",
                                     "revision_id"})
        self.assertEqual((data["kind"], data["revision_id"]), ("analyze", None))
        self.assertEqual([(s["key"], s["status"]) for s in data["stages"]],
                         [("fetch", "pending"), ("frames", "pending"), ("agent", "pending"), ("report", "pending")])
        self.assertEqual((data["url"], data["analyzer"], data["style_hint"]), (LINK, "agent", "暗黑仙侠"))
        self.wait_status(data["id"], "done")
        resp, data = self.post_json("/api/jobs", {"input": LINK, "analyzer": "gemini"})
        self.assertEqual((resp.status, data["analyzer"]), (201, "gemini"))
        self.wait_status(data["id"], "done")
        resp, listing = self.request("GET", "/api/jobs")
        self.assertEqual(json.loads(listing)["jobs"][0]["id"], data["id"])
        resp, one = self.request("GET", f"/api/jobs/{data['id']}")
        self.assertEqual(json.loads(one)["status"], "done")
        resp, _ = self.request("GET", "/api/jobs/000000000000")
        self.assertEqual(resp.status, 404)

    def test_cross_origin_post_rejected(self):
        resp, _ = self.post_json("/api/jobs", {"input": LINK}, {"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        resp, _ = self.post_json("/api/jobs", {"input": LINK}, {"Origin": f"http://localhost:{self.port}"})
        self.assertEqual(resp.status, 201)

    def test_upload_new(self):
        resp, _ = self.request("POST", "/api/upload?filename=notes.txt", b"x")
        self.assertEqual(resp.status, 400)
        resp, _ = self.request("POST", "/api/upload?filename=clip.mp4", b"")
        self.assertEqual(resp.status, 400)
        with mock.patch.object(server, "MAX_UPLOAD", 10):
            resp, _ = self.request("POST", "/api/upload?filename=clip.mp4", b"x" * 11)
        self.assertEqual(resp.status, 413)
        resp, body = self.request("POST", "/api/upload?filename=%E7%B4%A0%E6%9D%90.mov&analyzer=frames", VIDEO)
        data = json.loads(body)
        self.assertEqual(resp.status, 201)
        self.assertEqual((data["origin"], data["input"], data["analyzer"]), ("upload", "素材.mov", "frames"))
        day, seq = data["case_id"].split("_")
        self.assertEqual((self.root / "downloads" / day / f"{int(seq)}.mov").read_bytes(), VIDEO)
        self.assertTrue((self.root / "output" / data["case_id"]).is_dir())
        self.assertEqual(list((self.root / "downloads" / day).glob("*.part")), [])
        resp, body = self.request("POST", "/api/upload?filename=clip.mp4", VIDEO)
        self.assertEqual((resp.status, json.loads(body)["analyzer"]), (201, "agent"))

    def test_attach_upload_and_retry(self):
        self.outcomes = ["needs_upload"]
        _, job = self.post_json("/api/jobs", {"input": LINK})
        self.wait_status(job["id"], "needs_upload")
        self.assertEqual(self.store.get(job["id"])["stages"][0]["status"], "failed")
        (self.root / "output" / "1129_002").mkdir()
        resp, body = self.request("POST", f"/api/jobs/{job['id']}/upload?filename=manual.mp4", VIDEO)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual({s["status"] for s in json.loads(body)["stages"]}, {"pending"})
        self.assertEqual((self.root / "downloads" / "1129" / "2.mp4").read_bytes(), VIDEO)
        done = self.wait_status(job["id"], "done")
        self.assertEqual((done["origin"], done["case_id"]), ("upload", "1129_002"))
        self.assertEqual(self.runs, [job["id"], job["id"]])
        resp, _ = self.request("POST", f"/api/jobs/{job['id']}/upload?filename=again.mp4", VIDEO)
        self.assertEqual(resp.status, 409)
        resp, _ = self.request("POST", f"/api/jobs/{job['id']}/retry")
        self.assertEqual(resp.status, 409)

        self.outcomes = ["failed"]
        _, failing = self.post_json("/api/jobs", {"input": LINK})
        self.wait_status(failing["id"], "failed")
        resp, body = self.request("POST", f"/api/jobs/{failing['id']}/retry")
        retried = json.loads(body)
        self.assertEqual((resp.status, retried["error"], retried["progress"]), (200, None, None))
        self.assertEqual({s["status"] for s in retried["stages"]}, {"pending"})
        self.wait_status(failing["id"], "done")

        self.outcomes = ["ready_for_agent"]
        _, waiting = self.post_json("/api/jobs", {"input": LINK})
        self.wait_status(waiting["id"], "ready_for_agent")
        resp, _ = self.request("POST", f"/api/jobs/{waiting['id']}/retry")
        self.assertEqual(resp.status, 200)
        self.wait_status(waiting["id"], "done")

    def test_jobs_persist_across_restart(self):
        running = Job.create(LINK, origin="download", case_id="1129_001")
        running.update(status="agent_running", agent_cli="codex", progress=55.0)
        running.set_stage("fetch", "done")
        running.set_stage("frames", "done")
        running.set_stage("agent", "running", "Codex 分析中")
        waiting = Job.create(LINK, origin="download", case_id="1129_003")
        waiting.update(status="needs_upload")
        legacy = {k: v for k, v in Job.create(LINK, origin="download", case_id="1129_001").to_dict().items()
                  if k not in ("stages", "progress", "agent_cli")}
        legacy["status"] = "done"
        (self.root / "output" / ".jobs.json").write_text(
            json.dumps([running.to_dict(), waiting.to_dict(), legacy]), encoding="utf-8")
        restored = JobStore(self.root, runner=self.fake_run)
        self.assertEqual(restored.get(running["id"])["status"], "failed")
        self.assertEqual(restored.get(running["id"])["error"]["reason"], "服务重启中断")
        self.assertEqual([(s["status"], s["note"]) for s in restored.get(running["id"])["stages"]][1:3],
                         [("done", None), ("failed", "服务重启中断")])
        self.assertEqual(restored.get(waiting["id"])["status"], "needs_upload")
        self.assertEqual({s["status"] for s in restored.get(legacy["id"])["stages"]}, {"done"})
        saved = json.loads((self.root / "output" / ".jobs.json").read_text(encoding="utf-8"))
        self.assertEqual([j["status"] for j in saved], ["failed", "needs_upload", "done"])
        self.assertTrue(all("stages" in j and "progress" in j for j in saved))

    def test_delete_removes_record_only(self):
        _, done = self.post_json("/api/jobs", {"input": LINK})
        self.wait_status(done["id"], "done")
        case_dir = self.root / "output" / "1129_002"
        case_dir.mkdir()
        (case_dir / "analysis.json").write_text("{}", encoding="utf-8")
        resp, _ = self.request("DELETE", f"/api/jobs/{done['id']}", headers={"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        resp, body = self.request("DELETE", f"/api/jobs/{done['id']}")
        self.assertEqual((resp.status, json.loads(body)), (200, {"removed": done["id"]}))
        self.assertTrue((case_dir / "analysis.json").exists())
        resp, _ = self.request("GET", f"/api/jobs/{done['id']}")
        self.assertEqual(resp.status, 404)
        saved = json.loads((self.root / "output" / ".jobs.json").read_text(encoding="utf-8"))
        self.assertNotIn(done["id"], [j["id"] for j in saved])
        resp, _ = self.request("DELETE", f"/api/jobs/{done['id']}")
        self.assertEqual(resp.status, 404)
        resp, _ = self.request("DELETE", f"/api/jobs/{done['id']}/retry")
        self.assertEqual(resp.status, 404)

        self.outcomes = ["needs_upload"]
        _, waiting = self.post_json("/api/jobs", {"input": LINK})
        self.wait_status(waiting["id"], "needs_upload")
        empty = self.root / "output" / "1129_005"
        empty.mkdir()
        self.store.get(waiting["id"]).update(case_id="1129_005")
        resp, _ = self.request("DELETE", f"/api/jobs/{waiting['id']}")
        self.assertEqual(resp.status, 200)
        self.assertFalse(empty.exists(), "空的占位案例目录随记录一起释放")

        running = Job.create(LINK, origin="download")
        running.update(status="downloading")
        self.store.jobs[running["id"]] = running
        resp, _ = self.request("DELETE", f"/api/jobs/{running['id']}")
        self.assertEqual(resp.status, 409)
        self.assertIsNotNone(self.store.get(running["id"]))

    def make_case(self):
        self.case = self.root / "output" / "1129_001"
        (self.case / "analysis.json").write_text("{}", encoding="utf-8")
        (self.case / "prompts.md").write_text("# v0", encoding="utf-8")

    def upload(self, name, body, path=FILES):
        return self.request("POST", path, body, {"X-Filename": quote(name)})

    def test_feedback_file_upload(self):
        self.make_case()
        for path, status in (("/api/cases/1129_009/feedback-files", 404), ("/api/cases/..%2F..%2Fsrc/feedback-files", 404),
                             ("/api/cases/1129_001%2F..%2F..%2Fsrc/feedback-files", 404)):
            resp, body = self.upload("a.png", PNG, path)
            self.assertEqual(resp.status, status, path)
        resp, body = self.upload("notes.txt", b"x")
        self.assertEqual(resp.status, 400)
        self.assertIn("png", json.loads(body)["error"])
        resp, _ = self.upload("a.png", b"")
        self.assertEqual(resp.status, 400)
        resp, body = self.upload("fake.png", b"<script>alert(1)</script>")
        self.assertEqual((resp.status, json.loads(body)["error"]), (400, "文件内容不是有效的图片"))
        resp, _ = self.upload("clip.mp4", PNG)
        self.assertEqual(resp.status, 400)
        with mock.patch.dict(revisions.FILE_KINDS, {".png": ("image", 0)}):
            resp, _ = self.upload("a.png", PNG)
        self.assertEqual(resp.status, 413)
        resp, _ = self.request("POST", FILES, PNG, {"X-Filename": "a.png", "Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertEqual(list((self.case / "revisions" / "files").iterdir()), [])

        resp, body = self.upload("../../生成 结果?.PNG", PNG)
        data = json.loads(body)
        self.assertEqual((resp.status, data["kind"], data["bytes"]), (201, "image", len(PNG)))
        self.assertRegex(data["file"], r"^revisions/files/\d{8}-\d{9}_生成_结果\.png$")
        self.assertEqual((self.case / data["file"]).read_bytes(), PNG)
        resp, body = self.request("GET", f"/output/1129_001/{quote(data['file'])}")
        self.assertEqual((resp.status, body), (200, PNG))
        resp, body = self.upload("seedance.mov", MP4)
        self.assertEqual((resp.status, json.loads(body)["kind"]), (201, "video"))

    def test_create_and_list_revisions(self):
        resp, _ = self.post_json(REVISIONS, {"text": "改"})
        self.assertEqual(resp.status, 404)
        self.make_case()
        resp, data = self.request("GET", REVISIONS)
        self.assertEqual((resp.status, json.loads(data)), (200, {"revisions": []}))
        for body, message in (({"text": " "}, "请填写修改意见"), ({"text": "改", "targets": ["X"]}, "targets"),
                              ({"text": "改", "files": ["revisions/files/nope.png"]}, "附件不存在"), ([], "JSON")):
            resp, data = self.post_json(REVISIONS, body)
            self.assertEqual(resp.status, 400, body)
            self.assertIn(message, data["error"])
        _, uploaded = self.upload("face.png", PNG)
        file = json.loads(uploaded)["file"]
        resp, data = self.post_json(REVISIONS, {"text": "B 版换短发", "targets": ["B.image", "B.video"], "files": [file]},
                                    {"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(resp.status, 202, data)
        job, record = data["job"], data["revision"]
        self.assertEqual((job["kind"], job["revision_id"], job["case_id"], job["input"]),
                         ("revise", "r1", "1129_001", "1129_001 · 修改意见 r1"))
        self.assertEqual([s["key"] for s in job["stages"]], ["prepare", "revise", "report"])
        self.assertEqual((record["id"], record["status"], record["files"], record["job_id"]), ("r1", "queued", [file], job["id"]))
        self.wait_status(job["id"], "done")
        resp, data = self.request("GET", REVISIONS)
        self.assertEqual([r["id"] for r in json.loads(data)["revisions"]], ["r1"])

        busy = Job.create("x", origin="revise", case_id="1129_001", kind="revise")
        busy.update(status="agent_running")
        self.store.jobs[busy["id"]] = busy
        resp, data = self.post_json(REVISIONS, {"text": "再改"})
        self.assertEqual(resp.status, 409)
        self.assertEqual(len(revisions.load(self.case)), 1)
        busy.update(status="done")
        resp, _ = self.post_json(REVISIONS, {"text": "再改"})
        self.assertEqual(resp.status, 202)

    def test_restore_revision_api(self):
        self.make_case()
        record = revisions.add(self.case, "feedback", "改", ["all"], [], "done")
        revisions.take_snapshot(self.case, record)
        (self.case / "prompts.md").write_text("# v1", encoding="utf-8")
        resp, _ = self.request("POST", f"{REVISIONS}/r9/restore")
        self.assertEqual(resp.status, 404)
        busy = Job.create("x", origin="revise", case_id="1129_001", kind="revise")
        self.store.jobs[busy["id"]] = busy
        resp, _ = self.request("POST", f"{REVISIONS}/r1/restore")
        self.assertEqual(resp.status, 409)
        busy.update(status="failed")
        with mock.patch.object(server.pipeline, "build_case_report", return_value=(0, "1 pass · 0 warn · 0 fail · 0 skipped")):
            resp, body = self.request("POST", f"{REVISIONS}/r1/restore")
        data = json.loads(body)["revision"]
        self.assertEqual(resp.status, 200)
        self.assertEqual((data["id"], data["kind"], data["restored_from"], data["status"]), ("r2", "restore", "r1", "done"))
        self.assertEqual((self.case / "prompts.md").read_text(encoding="utf-8"), "# v0")
        self.assertEqual(self.store.case_busy, set())
        with mock.patch.object(server.pipeline, "build_case_report", return_value=(1, None)):
            resp, body = self.request("POST", f"{REVISIONS}/r2/restore")
        self.assertEqual(resp.status, 500)
        self.assertIn("已撤回", json.loads(body)["error"])
        self.assertEqual((self.case / "prompts.md").read_text(encoding="utf-8"), "# v0")

    def test_retry_revise_job_reuses_round(self):
        self.make_case()
        self.outcomes = ["failed"]
        _, data = self.post_json(REVISIONS, {"text": "改"})
        job = self.wait_status(data["job"]["id"], "failed")
        revisions.update(self.case, "r1", status="failed", error="按意见修改未成功")
        resp, body = self.request("POST", f"/api/jobs/{job['id']}/retry")
        self.assertEqual(resp.status, 200)
        self.assertEqual([s["key"] for s in json.loads(body)["stages"]], ["prepare", "revise", "report"])
        self.wait_status(job["id"], "done")
        self.assertEqual([(r["id"], r["status"], r["error"]) for r in revisions.load(self.case)], [("r1", "queued", None)])
        self.assertEqual(self.runs, [job["id"], job["id"]])

    def test_restart_restores_interrupted_revision(self):
        self.make_case()
        record = revisions.add(self.case, "feedback", "改", ["all"], [], "running")
        revisions.take_snapshot(self.case, record)
        (self.case / "prompts.md").write_text("半成品", encoding="utf-8")
        job = Job.create("1129_001 · 修改意见 r1", origin="revise", case_id="1129_001", kind="revise", revision_id="r1")
        job.update(status="agent_running")
        (self.root / "output" / ".jobs.json").write_text(json.dumps([job.to_dict()]), encoding="utf-8")
        restored = JobStore(self.root, runner=self.fake_run)
        self.assertEqual(restored.get(job["id"])["status"], "failed")
        self.assertEqual((self.case / "prompts.md").read_text(encoding="utf-8"), "# v0")
        self.assertEqual((revisions.get(self.case, "r1")["status"], revisions.get(self.case, "r1")["error"]),
                         ("failed", "服务重启中断"))

    def test_api_v1_headers_and_structured_errors(self):
        with (mock.patch.object(server, "yt_dlp_version", return_value="2026.10.26"),
              mock.patch.object(server, "available_clis", return_value=["claude"])):
            resp, body = self.request("GET", "/api/v1/health")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("X-API-Version"), "1")
        self.assertEqual(set(json.loads(body)), {"ok", "tools", "analyzers", "agent_clis", "cookies_browser"})

        resp, data = self.post_json("/api/v1/jobs", {"input": LINK})
        self.assertEqual(resp.status, 201)
        self.assertEqual(resp.getheader("X-API-Version"), "1")
        self.wait_status(data["id"], "done")

        resp, body = self.request("GET", "/api/v1/jobs")
        self.assertEqual((resp.status, resp.getheader("X-API-Version")), (200, "1"))
        self.assertEqual(json.loads(body)["jobs"][0]["id"], data["id"])

        resp, err = self.post_json("/api/v1/jobs", {"input": "没有链接"})
        self.assertEqual((resp.status, resp.getheader("X-API-Version")), (400, "1"))
        self.assertIsInstance(err["error"], dict)
        self.assertEqual(set(err["error"]), {"code", "message", "hint"})
        self.assertEqual(err["error"]["code"], ErrorCode.INVALID_URL)
        self.assertIn("链接", err["error"]["message"])

        resp, body = self.request("GET", "/api/v1/jobs/000000000000")
        self.assertEqual((resp.status, resp.getheader("X-API-Version")), (404, "1"))
        self.assertEqual(json.loads(body)["error"]["code"], ErrorCode.NOT_FOUND)

        resp, err = self.post_json("/api/v1/jobs", {"input": LINK}, {"Origin": "https://evil.example"})
        self.assertEqual((resp.status, resp.getheader("X-API-Version")), (403, "1"))
        self.assertEqual(err["error"]["code"], ErrorCode.FORBIDDEN)

        self.make_case()
        busy = Job.create("x", origin="revise", case_id="1129_001", kind="revise")
        busy.update(status="agent_running")
        self.store.jobs[busy["id"]] = busy
        resp, err = self.post_json("/api/v1/cases/1129_001/revisions", {"text": "改一下"})
        self.assertEqual((resp.status, resp.getheader("X-API-Version")), (409, "1"))
        self.assertEqual(err["error"]["code"], ErrorCode.CASE_BUSY)

    def test_legacy_api_errors_keep_string_error_and_code(self):
        resp, err = self.post_json("/api/jobs", {"input": "没有链接"})
        self.assertEqual(resp.status, 400)
        self.assertIsNone(resp.getheader("X-API-Version"))
        self.assertIsInstance(err["error"], str)
        self.assertEqual(err["code"], ErrorCode.INVALID_URL)

        resp, body = self.request("GET", "/api/jobs/000000000000")
        data = json.loads(body)
        self.assertEqual(resp.status, 404)
        self.assertIsInstance(data["error"], str)
        self.assertEqual(data["code"], ErrorCode.NOT_FOUND)

        self.make_case()
        busy = Job.create("x", origin="revise", case_id="1129_001", kind="revise")
        busy.update(status="agent_running")
        self.store.jobs[busy["id"]] = busy
        resp, err = self.post_json(REVISIONS, {"text": "改一下"})
        self.assertEqual(resp.status, 409)
        self.assertIsInstance(err["error"], str)
        self.assertEqual(err["code"], ErrorCode.CASE_BUSY)

    def test_job_repository_schema_compat_and_custom_injection(self):
        job = Job.create(LINK, origin="download", case_id="1129_001")
        job.update(status="done")
        repo_path = self.root / "output" / ".custom-jobs.json"
        repo_path.write_text(json.dumps({"schema": 1, "jobs": [job.to_dict()]}), encoding="utf-8")
        repo = JsonFileJobRepository(repo_path)
        loaded = repo.load_all()
        self.assertEqual([item["id"] for item in loaded], [job["id"]])
        repo.save_all(loaded)
        persisted = json.loads(repo_path.read_text(encoding="utf-8"))
        self.assertIsInstance(persisted, list)
        self.assertEqual([item["id"] for item in persisted], [job["id"]])

        class MemoryRepo:
            def __init__(self, initial):
                self.items = list(initial)
                self.saves = 0

            def load_all(self):
                return list(self.items)

            def save_all(self, jobs):
                self.saves += 1
                self.items = list(jobs)

        mem = MemoryRepo([job.to_dict()])
        store = JobStore(self.root, runner=self.fake_run, repo=mem)
        self.assertIn(job["id"], store.jobs)
        new_job = Job.create(LINK, origin="download")
        store.submit(new_job)
        self.assertGreaterEqual(mem.saves, 2)
        self.assertEqual(len(mem.items), 2)

    def test_store_cancel_and_on_job_event_hook(self):
        started = threading.Event()
        finished = threading.Event()
        seen_tokens = []
        events = []

        def cancellable_runner(job, root, cancel=None):
            seen_tokens.append(cancel)
            job.update(status="analyzing", step="分析中")
            started.set()
            cancel.wait(5)
            if cancel.is_cancelled:
                job.cancel_stage("任务已取消")
                job.update(status="cancelled", step="已取消")
            finished.set()

        def flaky_hook(snapshot):
            events.append((snapshot["id"], snapshot["status"]))
            if len(events) == 1:
                raise RuntimeError("observer failed")

        store = JobStore(self.root, runner=cancellable_runner, on_job_event=flaky_hook)
        store.start(1)
        job = store.submit(Job.create(LINK, origin="download"))
        self.assertTrue(started.wait(5))
        self.assertTrue(store.cancel(job["id"]))
        self.assertTrue(finished.wait(5))
        self.assertTrue(seen_tokens[0].is_cancelled)
        self.assertEqual(job["status"], "cancelled")
        self.assertFalse(store.cancel(job["id"]))
        self.assertFalse(store.cancel("000000000000"))
        statuses = [status for jid, status in events if jid == job["id"]]
        self.assertIn("queued", statuses)
        self.assertIn("cancelled", statuses)

        idle_store = JobStore(self.root, runner=cancellable_runner)
        queued_job = idle_store.submit(Job.create(LINK, origin="download"))
        self.assertTrue(idle_store.cancel(queued_job["id"]))
        self.assertEqual(queued_job["status"], "cancelled")
        self.assertEqual(queued_job["error"]["code"], ErrorCode.JOB_CANCELLED)


if __name__ == "__main__":
    unittest.main()
