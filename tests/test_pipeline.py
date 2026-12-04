"""
test_pipeline.py

pipeline 的案例编号、source.json、抽帧数量规则与 job 状态迁移。
job.stages（阶段 / 耗时 / CLI 尝试）、下载进度解析与旧版 .jobs.json 兼容。
修改意见：意见校验、快照与 revisions.json、成功 / 失败回滚 / 重试复用同一轮、恢复版本、重启中断恢复。
下载、ffprobe、分析子进程与 agent CLI 全部 mock，不联网、不调 LLM。
"""

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pipeline  # noqa: E402
import revisions  # noqa: E402
from agent_runner import CLI_LABELS, AgentResult  # noqa: E402
from config import load_config  # noqa: E402
from domain import CancelToken, ErrorCode  # noqa: E402
from pipeline import Case, Job, allocate_case, frames_for, new_job, release_case, run_job  # noqa: E402
from test_agent_runner import PROMPTS, VALID  # noqa: E402

LINK = "7.68 复制打开抖音，看看【某某的作品】 https://v.douyin.com/AbC123xy/ 08/12 tRk:/"


class AllocateCaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_case_of_day(self):
        case = allocate_case("1129", self.root)
        self.assertEqual(case.case_id, "1129_001")
        self.assertTrue(case.case_dir.is_dir())
        self.assertEqual(case.video_path(), self.root / "downloads" / "1129" / "1.mp4")

    def test_max_of_downloads_and_output(self):
        videos = self.root / "downloads" / "1129"
        videos.mkdir(parents=True)
        for name in ("1.mp4", "3.mp4", "7.part.mp4", "analysis.json"):
            (videos / name).write_bytes(b"")
        for name in ("1129_002", "1129_004_pub", "1128_009", "notes"):
            (self.root / "output" / name).mkdir(parents=True)
        self.assertEqual(allocate_case("1129", self.root).case_id, "1129_005")
        self.assertEqual(allocate_case("1129", self.root).case_id, "1129_006")
        self.assertEqual(allocate_case("1128", self.root).case_id, "1128_010")
        (videos / "12.mov").write_bytes(b"")
        self.assertEqual(allocate_case("1129", self.root).case_id, "1129_013")

    def test_concurrent_allocation_is_unique(self):
        ids, lock = [], threading.Lock()

        def grab():
            case = allocate_case("1129", self.root)
            with lock:
                ids.append(case.case_id)

        threads = [threading.Thread(target=grab) for _ in range(24)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(ids)), 24)
        self.assertEqual(sorted(ids)[-1], "1129_024")

    def test_parse_case_id(self):
        case = Case.parse("0607_003_pub", self.root)
        self.assertEqual((case.day, case.seq, case.case_id), ("0607", 3, "0607_003"))

    def test_release_case_removes_empty_dirs(self):
        case = allocate_case("1129", self.root)
        case.video_dir.mkdir(parents=True)
        job = Job.create(LINK, origin="download", case_id=case.case_id)
        release_case(job, self.root)
        self.assertIsNone(job["case_id"])
        self.assertFalse(case.case_dir.exists())
        self.assertFalse(case.video_dir.exists())

        kept = allocate_case("1129", self.root)
        kept.video_dir.mkdir(parents=True)
        (kept.video_dir / "9.mp4").write_bytes(b"other")
        job = Job.create(LINK, origin="download", case_id=kept.case_id)
        release_case(job, self.root)
        self.assertFalse(kept.case_dir.exists())
        self.assertTrue((kept.video_dir / "9.mp4").exists())


class RulesTest(unittest.TestCase):
    def test_frames_for(self):
        self.assertEqual([frames_for(d) for d in (4, 10, 10.5, 30, 31, 0, None)], [8, 8, 12, 12, 16, 16, 16])

    def test_new_job_requires_link(self):
        with self.assertRaises(ValueError):
            new_job("只是一段没有链接的文字")
        with self.assertRaises(ValueError):
            new_job(LINK, analyzer="unknown")

    def test_new_job_from_share_text(self):
        job = new_job(LINK, "frames", "  ")
        d = job.to_dict()
        self.assertEqual(d["url"], "https://v.douyin.com/AbC123xy/")
        self.assertEqual(d["platform"], pipeline.detect_platform(d["url"]))
        self.assertEqual((d["origin"], d["status"], d["analyzer"], d["style_hint"]), ("download", "queued", "frames", None))

    def test_default_analyzer_is_agent(self):
        self.assertEqual(new_job(LINK)["analyzer"], "agent")
        self.assertEqual(Job.create("clip.mp4", origin="upload")["analyzer"], "agent")

    def test_local_path_only_when_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mov"
            clip.write_bytes(b"x")
            with self.assertRaises(ValueError):
                new_job(str(clip))
            job = new_job(str(clip), allow_local=True)
            self.assertEqual((job["origin"], job["input"], job["url"]), ("upload", str(clip.resolve()), None))

    def test_log_redacts_secrets(self):
        job = Job.create("x", origin="download")
        with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "sk-secret-123456"}):
            job.log_line("calling with sk-secret-123456\n")
        self.assertEqual(job.to_dict()["log"], ["calling with ***"])

    def test_stage_plan_by_analyzer(self):
        keys = lambda analyzer: [s["key"] for s in Job.create("x", analyzer, origin="upload")["stages"]]  # noqa: E731
        self.assertEqual(keys("agent"), ["fetch", "frames", "agent", "report"])
        self.assertEqual(keys("gemini"), ["fetch", "analyze"])
        stage = Job.create("x", origin="upload")["stages"][0]
        self.assertEqual(stage, {"key": "fetch", "label": "获取视频", "status": "pending",
                                 "started_at": None, "ended_at": None, "note": None})

    def test_set_stage_times_and_fail_stage(self):
        job = Job.create("x", origin="upload")
        job.set_stage("fetch", "running", "下载中")
        fetch = job["stages"][0]
        self.assertEqual((fetch["status"], fetch["note"], fetch["ended_at"]), ("running", "下载中", None))
        self.assertIsNotNone(fetch["started_at"])
        job.set_stage("fetch", note="改用无头浏览器")
        self.assertEqual((job["stages"][0]["status"], job["stages"][0]["started_at"]), ("running", fetch["started_at"]))
        job.set_stage("fetch", "done", "yt-dlp 下载")
        self.assertIsNotNone(job["stages"][0]["ended_at"])
        self.assertEqual(fetch["status"], "running", "已经交出去的 stages 快照不应被原地修改")
        job.fail_stage("出错")
        self.assertEqual([s["status"] for s in job["stages"]], ["done", "failed", "pending", "pending"])

    def test_legacy_job_without_stages(self):
        base = {"id": "abcdef123456", "case_id": "1129_001", "input": LINK, "url": None, "platform": "douyin",
                "analyzer": "agent", "style_hint": None, "origin": "download", "step": "", "error": None,
                "created_at": "2026-11-29T10:00:00+08:00", "updated_at": "2026-11-29T10:05:00+08:00",
                "video": None, "report": None, "next": None, "log": ["a"]}
        cases = [
            ("done", None, ["done", "done", "done", "done"]),
            ("ready_for_agent", {"reason": "自动分析未成功"}, ["done", "done", "failed", "pending"]),
            ("ready_for_agent", None, ["done", "done", "skipped", "pending"]),
            ("needs_upload", {"reason": "抖音需要 cookies"}, ["failed", "pending", "pending", "pending"]),
            ("failed", {"reason": "任务出错"}, ["pending", "pending", "pending", "pending"]),
        ]
        for status, error, expected in cases:
            d = Job.from_dict({**base, "status": status, "error": error}).to_dict()
            self.assertEqual([s["status"] for s in d["stages"]], expected, status)
            self.assertEqual((d["progress"], d["agent_cli"], d["log"]), (None, None, ["a"]))
            self.assertEqual((d["kind"], d["revision_id"]), ("analyze", None))
        kept = Job.from_dict({**base, "status": "done", "progress": 30.0,
                              "stages": [{"key": "fetch", "status": "done"}]})
        self.assertEqual((kept["progress"], kept["stages"]), (30.0, [{"key": "fetch", "status": "done"}]))


class CliTest(unittest.TestCase):
    def test_cli_defaults_to_agent(self):
        jobs = []

        def fake_run(job, cookies_browser=None):
            jobs.append(job)
            job.update(case_id="1129_001", status="ready_for_agent", next="按 SKILL.md 路径 C 分析 output/1129_001")

        out = io.StringIO()
        with (mock.patch.object(sys, "argv", ["pipeline.py", LINK]),
              mock.patch.object(pipeline, "load_env"),
              mock.patch.object(pipeline, "run_job", side_effect=fake_run),
              contextlib.redirect_stdout(out)):
            self.assertEqual(pipeline.main(), 0)
        self.assertEqual(jobs[0]["analyzer"], "agent")
        self.assertIn("按 SKILL.md 路径 C 分析 output/1129_001", out.getvalue())


class RunJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.scripts = []
        self.exit_code = 0
        self.duration = 12.5
        self.download_log = ["[download] 100%"]
        patches = [
            mock.patch.object(pipeline, "download_video", side_effect=self.fake_download),
            mock.patch.object(pipeline, "probe_video", side_effect=lambda path: self.duration),
            mock.patch.object(pipeline, "run_script", side_effect=self.fake_script),
            mock.patch.object(pipeline, "build_index"),
            mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "none"}),
        ]
        self.mocks = [p.start() for p in patches]
        self.download = self.mocks[0]
        self.addCleanup(mock.patch.stopall)

    def tearDown(self):
        self.tmp.cleanup()

    def fake_download(self, text, out_dir, name, **kwargs):
        path = Path(out_dir) / f"{name}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")
        for line in self.download_log:
            kwargs["log"](line)
        return SimpleNamespace(path=str(path), url="https://www.douyin.com/video/7300000000000000000",
                               platform="douyin", title="作品标题", uploader="某某", duration=12.0,
                               strategy="yt-dlp")

    def fake_script(self, job, args, timeout=None):
        self.scripts.append(args)
        if self.exit_code == 0:
            if args[0] == "frame_analyzer.py":
                frames = Path(args[args.index("--out-dir") + 1])
                frames.mkdir(parents=True)
                (frames / "frame_0001.jpg").write_bytes(b"jpg")
            elif args[0] == "report_builder.py":
                (Path(args[1]) / "report.html").write_text("<html></html>", encoding="utf-8")
            else:
                out = Path(args[args.index("--output-dir") + 1])
                (out / "analysis.json").write_text("{}", encoding="utf-8")
                (out / "report.html").write_text("<html></html>", encoding="utf-8")
        return self.exit_code

    def job_for(self, text=LINK, analyzer="gemini", style_hint=None):
        job = new_job(text, analyzer, style_hint, allow_local=True)
        job.update(case_id=allocate_case("1129", self.root).case_id)
        return job

    @staticmethod
    def stage_map(job):
        return {s["key"]: s for s in job["stages"]}

    def test_download_analyze_done(self):
        job = self.job_for()
        run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual(d["status"], "done", d)
        self.assertEqual(d["report"], "/output/1129_001/report.html")
        self.assertEqual(d["video"], "downloads/1129/1.mp4")
        self.assertEqual(d["url"], "https://www.douyin.com/video/7300000000000000000")
        self.assertIn("[download] 100%", d["log"])
        source = json.loads((self.root / "output" / "1129_001" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual(set(source), {"schema", "workspace_id", "input", "url", "platform", "title", "uploader",
                                       "duration", "strategy", "origin", "video", "created_at"})
        self.assertEqual((source["schema"], source["workspace_id"], source["origin"], source["video"],
                          source["strategy"], source["duration"]),
                         (1, "local", "download", "downloads/1129/1.mp4", "yt-dlp", 12.5))
        args = self.scripts[0]
        self.assertEqual(args[:4], ["gemini_video_case_analyzer.py", str(self.root / "downloads/1129/1.mp4"),
                                    "--analyzer", "gemini"])
        pipeline.build_index.assert_called_once_with(self.root / "output")
        stages = self.stage_map(job)
        self.assertEqual([(k, s["status"]) for k, s in stages.items()], [("fetch", "done"), ("analyze", "done")])
        self.assertEqual((stages["fetch"]["note"], stages["analyze"]["note"]), ("yt-dlp 下载", "已出报告"))
        self.assertTrue(all(s["started_at"] and s["ended_at"] for s in stages.values()))

    def test_download_progress_is_parsed(self):
        self.download_log = ["[video_downloader] 下载进度 40%", "[video_downloader] 尝试 douyin-browser：无头浏览器渲染作品页",
                             "[video_downloader] 下载进度 70%"]
        seen = []
        job = self.job_for()
        job.on_change = lambda j: seen.append((j["progress"], self.stage_map(j)["fetch"]["note"]))
        run_job(job, self.root)
        progress = [p for p, _ in seen]
        self.assertEqual([p for i, p in enumerate(progress) if i == 0 or p != progress[i - 1]],
                         [None, 40.0, None, 70.0, None])
        self.assertIn((None, "yt-dlp 失败，改用无头浏览器"), seen)
        self.assertIsNone(job["progress"])
        self.assertIn("[video_downloader] 下载进度 40%", job.to_dict()["log"])

    def test_download_failure_needs_upload_then_upload_resumes(self):
        self.download.side_effect = pipeline.DownloadError(
            "douyin", "抖音需要浏览器 cookies", "在抖音 App 里保存视频后上传", "ERROR: [Douyin] Fresh cookies are needed")
        job = self.job_for()
        run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual(d["status"], "needs_upload")
        self.assertEqual(d["error"]["reason"], "抖音需要浏览器 cookies")
        self.assertEqual(d["error"]["hint"], "在抖音 App 里保存视频后上传")
        self.assertEqual([(s["status"], s["note"]) for s in d["stages"][:2]],
                         [("failed", "抖音需要浏览器 cookies"), ("pending", None)])
        self.assertTrue((self.root / "output" / "1129_001").is_dir())
        self.assertEqual(self.scripts, [])

        (self.root / "downloads" / "1129").mkdir(parents=True, exist_ok=True)
        (self.root / "downloads" / "1129" / "1.mp4").write_bytes(b"manual")
        job.update(origin="upload", status="queued")
        run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["case_id"], d["error"]), ("done", "1129_001", None))
        self.assertEqual([(s["status"], s["note"]) for s in d["stages"]],
                         [("done", "上传的视频"), ("done", "已出报告")])
        self.assertEqual(self.download.call_count, 1)
        source = json.loads((self.root / "output" / "1129_001" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual((source["origin"], source["platform"], source["url"]),
                         ("upload", "douyin", "https://v.douyin.com/AbC123xy/"))

    def test_unreadable_upload_goes_back_to_needs_upload(self):
        case = allocate_case("1129", self.root)
        bad = case.video_path(".mov")
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"not a video")
        job = Job.create("clip.mov", origin="upload", case_id=case.case_id)
        self.duration = None
        run_job(job, self.root)
        self.assertEqual(job["status"], "needs_upload")
        self.assertEqual(job["error"]["reason"], "文件无法识别为视频")
        self.assertFalse(bad.exists())
        self.assertTrue(case.case_dir.is_dir())

    def test_analysis_failure_keeps_case_and_retry_skips_download(self):
        self.exit_code = 1
        job = self.job_for()
        run_job(job, self.root)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["reason"], "分析失败（退出码 1）")
        self.assertEqual(job["case_id"], "1129_001")
        self.assertEqual([s["status"] for s in job["stages"]], ["done", "failed"])
        self.assertEqual(self.stage_map(job)["analyze"]["note"], "分析失败（退出码 1）")
        self.assertTrue((self.root / "output" / "1129_001" / "source.json").exists())

        self.exit_code = 0
        job.update(status="queued", error=None)
        run_job(job, self.root)
        self.assertEqual(job["status"], "done")
        self.assertEqual([(s["status"], s["note"]) for s in job["stages"]],
                         [("skipped", "沿用已取得的视频"), ("done", "已出报告")])
        self.assertEqual(self.download.call_count, 1)

    def test_unexpected_error_releases_empty_case(self):
        self.download.side_effect = ValueError("链接指向内网地址，已拒绝")
        job = self.job_for()
        run_job(job, self.root)
        self.assertEqual(job["status"], "failed")
        self.assertIn("链接指向内网地址", job["error"]["detail"])
        self.assertIsNone(job["case_id"])
        self.assertEqual((job["stages"][0]["status"], job["stages"][0]["note"]), ("failed", "任务出错"))
        self.assertFalse((self.root / "output" / "1129_001").exists())

    def test_agent_path_extracts_frames_only(self):
        self.duration = 6.0
        job = self.job_for(analyzer="agent")
        run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["error"], d["agent_cli"]), ("ready_for_agent", None, None))
        self.assertEqual(self.scripts[0][0], "frame_analyzer.py")
        self.assertEqual(self.scripts[0][-2:], ["--max-frames", "8"])
        self.assertEqual(d["next"], "按 SKILL.md 路径 C 分析 output/1129_001：原视频 downloads/1129/1.mp4，"
                                    "帧在 output/1129_001/frames/")
        self.assertIsNone(d["report"])
        stages = self.stage_map(job)
        self.assertEqual([s["status"] for s in stages.values()], ["done", "done", "skipped", "pending"])
        self.assertEqual((stages["frames"]["note"], stages["agent"]["note"]), ("1 帧", "未开启自动分析，转对话分析"))

    def test_agent_next_carries_style_hint(self):
        job = self.job_for(analyzer="agent", style_hint="主体是男生，固定支架自拍")
        run_job(job, self.root)
        self.assertEqual(job["status"], "ready_for_agent")
        self.assertTrue(job["next"].endswith("帧在 output/1129_001/frames/；风格提示：主体是男生，固定支架自拍"))
        self.assertNotIn("--style-hint", self.scripts[0])

    def fake_agents(self, cli="codex", attempts=()):
        """attempts：先依次走完的 (cli, status, reason)；cli 为 None 时全部失败。"""
        def run(root, case_dir, video, style_hint, log, on_start, on_attempt):
            result = AgentResult()
            for name, status, reason in attempts:
                if status != "skipped":
                    on_start(name)
                attempt = {"cli": name, "status": status, "seconds": None if status == "skipped" else 2.5,
                           "reason": reason}
                result.attempts.append(attempt)
                result.failures.append(f"{CLI_LABELS[name]}：{reason}")
                on_attempt(attempt)
            if cli is None:
                return result
            on_start(cli)
            (case_dir / "analysis.json").write_text(json.dumps(VALID), encoding="utf-8")
            (case_dir / "prompts.md").write_text(PROMPTS, encoding="utf-8")
            on_attempt({"cli": cli, "status": "ok", "seconds": 3.0, "reason": "产物校验通过"})
            result.cli = cli
            return result
        return mock.patch.object(pipeline.agent_runner, "run_agents", side_effect=run)

    def test_agent_auto_analysis_builds_report(self):
        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex,claude"}),
              self.fake_agents("claude", [("codex", "failed", "退出码 1")]) as agents):
            job = self.job_for(analyzer="agent", style_hint="固定支架")
            statuses = []
            notes = []
            job.on_change = lambda j: (statuses.append((j["status"], j["step"])),
                                       notes.append(self.stage_map(j)["agent"]["note"]))
            run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["agent_cli"], d["step"]), ("done", "claude", "完成（Claude 分析）"))
        self.assertEqual(d["report"], "/output/1129_001/report.html")
        self.assertIn(("agent_running", "Claude 分析中"), statuses)
        self.assertIn("Codex 分析中", notes)
        self.assertEqual(agents.call_args.args[3], "固定支架")
        stages = self.stage_map(job)
        self.assertEqual([s["status"] for s in stages.values()], ["done"] * 4)
        self.assertEqual((stages["agent"]["note"], stages["report"]["note"]), ("Claude 完成", "report.html"))
        attempts = stages["agent"]["attempts"]
        self.assertEqual([(a["cli"], a["status"], a["reason"], a["seconds"]) for a in attempts],
                         [("codex", "failed", "退出码 1", 2.5), ("claude", "ok", "产物校验通过", 3.0)])
        self.assertTrue(all(a["started_at"] for a in attempts))
        case_dir = self.root / "output" / "1129_001"
        self.assertEqual(self.scripts[-1], ["report_builder.py", str(case_dir),
                                            "--video", str(self.root / "downloads/1129/1.mp4")])

    def test_agent_failures_fall_back_to_manual_then_retry_resumes(self):
        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex,claude"}),
              self.fake_agents(None, [("codex", "failed", "退出码 1"), ("claude", "skipped", "未找到 claude 命令，跳过")])):
            job = self.job_for(analyzer="agent")
            run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["error"]["reason"]), ("ready_for_agent", "自动分析未成功"))
        self.assertEqual(d["error"]["detail"], "Codex：退出码 1\nClaude：未找到 claude 命令，跳过")
        self.assertTrue(d["next"].startswith("按 SKILL.md 路径 C 分析 output/1129_001"))
        self.assertIsNone(d["report"])
        agent = self.stage_map(job)["agent"]
        self.assertEqual((agent["status"], agent["note"]), ("failed", "Codex、Claude 均未成功"))
        self.assertEqual([(a["cli"], a["status"]) for a in agent["attempts"]], [("codex", "failed"), ("claude", "skipped")])
        self.assertEqual(self.stage_map(job)["report"]["status"], "pending")

        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex"}), self.fake_agents("codex")):
            job.update(status="queued", error=None)
            run_job(job, self.root)
        self.assertEqual((job["status"], job["agent_cli"], job["error"]), ("done", "codex", None))
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual([s[0] for s in self.scripts], ["frame_analyzer.py", "report_builder.py"])
        self.assertEqual([(s["status"], s["note"]) for s in job["stages"]],
                         [("skipped", "沿用已取得的视频"), ("skipped", "关键帧已存在"), ("done", "Codex 完成"),
                          ("done", "report.html")])
        self.assertEqual(len(self.stage_map(job)["agent"]["attempts"]), 1)

    def test_existing_outputs_skip_agent(self):
        job = self.job_for(analyzer="agent")
        case_dir = self.root / "output" / job["case_id"]
        (case_dir / "analysis.json").write_text(json.dumps(VALID), encoding="utf-8")
        (case_dir / "prompts.md").write_text(PROMPTS, encoding="utf-8")
        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex"}), self.fake_agents("codex") as agents):
            run_job(job, self.root)
        agents.assert_not_called()
        self.assertEqual((job["status"], job["step"]), ("done", "完成"))
        self.assertEqual(self.stage_map(job)["agent"]["status"], "skipped")

    def test_report_failure_after_agent_marks_failed(self):
        def script(job, args, timeout=None):
            return 2 if args[0] == "report_builder.py" else self.fake_script(job, args)

        pipeline.run_script.side_effect = script
        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex"}), self.fake_agents("codex")):
            job = self.job_for(analyzer="agent")
            run_job(job, self.root)
        self.assertEqual((job["status"], job["error"]["reason"]), ("failed", "报告生成失败（退出码 2）"))
        self.assertEqual(job["case_id"], "1129_001")
        self.assertEqual([s["status"] for s in job["stages"]], ["done", "done", "done", "failed"])

    def test_local_file_is_copied_not_moved(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "mine.mp4"
            clip.write_bytes(b"local")
            job = self.job_for(str(clip))
            run_job(job, self.root)
            self.assertEqual(job["status"], "done")
            self.assertTrue(clip.exists())
            self.assertEqual((self.root / "downloads/1129/1.mp4").read_bytes(), b"local")
            source = json.loads((self.root / "output/1129_001/source.json").read_text(encoding="utf-8"))
            self.assertEqual((source["origin"], source["strategy"], source["title"]), ("upload", "local", "mine"))

    def test_error_info_codes_and_redaction(self):
        default_err = pipeline.error_info("失败", "重试", "detail")
        self.assertEqual(default_err["code"], ErrorCode.INTERNAL_ERROR)
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "sk-secret-9999"}):
            custom = pipeline.error_info("禁用", "上传", "key=sk-secret-9999", code=ErrorCode.DOWNLOAD_DISABLED)
        self.assertEqual(custom["code"], "download_disabled")
        self.assertEqual(custom["detail"], "key=***")

        self.download.side_effect = pipeline.DownloadError(
            "douyin", "抖音需要浏览器 cookies", "手动上传", "detail", code=ErrorCode.DOWNLOAD_COOKIES_REQUIRED)
        job = self.job_for()
        run_job(job, self.root)
        self.assertEqual(job["error"]["code"], ErrorCode.DOWNLOAD_COOKIES_REQUIRED)

        self.download.side_effect = self.fake_download
        self.exit_code = None
        timeout_job = self.job_for(analyzer="gemini")
        run_job(timeout_job, self.root)
        self.assertEqual(timeout_job["error"]["code"], ErrorCode.ANALYZE_TIMEOUT)

    def test_disable_download_blocks_links_only(self):
        with mock.patch.dict("os.environ", {"VCA_ENABLE_DOWNLOAD": "false"}):
            job = self.job_for()
            run_job(job, self.root)
            self.assertEqual(job["status"], "needs_upload")
            self.assertEqual(job["error"]["code"], ErrorCode.DOWNLOAD_DISABLED)
            self.assertEqual(job["error"]["reason"], "已禁用自动下载")
            self.assertEqual(self.download.call_count, 0)

            with tempfile.TemporaryDirectory() as tmp:
                clip = Path(tmp) / "clip.mp4"
                clip.write_bytes(b"local")
                local_job = self.job_for(str(clip))
                run_job(local_job, self.root)
                self.assertEqual(local_job["status"], "done")

    def test_analyzer_registry_drives_analyzers_and_availability(self):
        self.assertEqual(pipeline.ANALYZERS, tuple(pipeline.ANALYZER_REGISTRY))
        self.assertEqual(set(pipeline.ANALYZER_REGISTRY), {"agent", "gemini", "frames"})
        for name, spec in pipeline.ANALYZER_REGISTRY.items():
            self.assertEqual(spec.name, name)
            self.assertEqual(
                [(s["key"], s["label"]) for s in pipeline.plan_stages(name)],
                list(spec.stages),
            )
        cfg_empty = load_config(env={}, root=self.root)
        self.assertTrue(pipeline.ANALYZER_REGISTRY["agent"].is_available(cfg_empty))
        self.assertFalse(pipeline.ANALYZER_REGISTRY["gemini"].is_available(cfg_empty))
        self.assertFalse(pipeline.ANALYZER_REGISTRY["frames"].is_available(cfg_empty))
        cfg_keys = load_config(env={"GEMINI_API_KEY": "g-key", "ZENMUX_API_KEY": "z-key"}, root=self.root)
        self.assertTrue(pipeline.ANALYZER_REGISTRY["gemini"].is_available(cfg_keys))
        self.assertTrue(pipeline.ANALYZER_REGISTRY["frames"].is_available(cfg_keys))

    def test_source_json_uses_workspace_id(self):
        with mock.patch.dict("os.environ", {"VCA_WORKSPACE_ID": "team-alpha"}):
            job = self.job_for()
            run_job(job, self.root)
        source = json.loads((self.root / "output" / "1129_001" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual((source["schema"], source["workspace_id"]), (1, "team-alpha"))

    def test_usage_events_written_to_temp_usage_jsonl(self):
        with mock.patch.dict("os.environ", {"VCA_WORKSPACE_ID": "ws-1"}):
            job = self.job_for(analyzer="gemini")
            run_job(job, self.root)
        usage_path = self.root / "output" / ".usage.jsonl"
        self.assertTrue(usage_path.is_file())
        events = [json.loads(line) for line in usage_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(events), 1)
        self.assertEqual(
            (events[0]["workspace_id"], events[0]["job_id"], events[0]["case_id"],
             events[0]["kind"], events[0]["analyzer"], events[0]["provider"], events[0]["status"], events[0]["error_code"]),
            ("ws-1", job["id"], "1129_001", "analyze", "gemini", "gemini", "ok", None),
        )

        def run_with_usage(root, case_dir, video, style_hint, log, on_start, on_attempt):
            on_start("agy")
            (case_dir / "analysis.json").write_text(json.dumps(VALID), encoding="utf-8")
            (case_dir / "prompts.md").write_text(PROMPTS, encoding="utf-8")
            on_attempt({"cli": "agy", "status": "ok", "seconds": 1.2, "reason": "产物校验通过",
                        "usage": {"input_tokens": 100, "output_tokens": 50}})
            return AgentResult(cli="agy")

        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "agy", "VCA_WORKSPACE_ID": "ws-2"}),
              mock.patch.object(pipeline.agent_runner, "run_agents", side_effect=run_with_usage)):
            agent_job = self.job_for(analyzer="agent")
            run_job(agent_job, self.root)
        events = [json.loads(line) for line in usage_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(events), 2)
        self.assertEqual(
            (events[1]["workspace_id"], events[1]["provider"], events[1]["status"], events[1]["tokens"]),
            ("ws-2", "agy", "ok", {"input_tokens": 100, "output_tokens": 50}),
        )
        self.assertEqual(events[1]["duration_ms"], 1200)

    def test_cancel_token_cancels_download_and_agent(self):
        cancel = CancelToken()

        def slow_download(text, out_dir, name, **kwargs):
            self.assertIs(kwargs.get("cancel"), cancel)
            cancel.cancel()
            raise pipeline.DownloadError("douyin", "任务已取消", "", "", code=ErrorCode.JOB_CANCELLED)

        self.download.side_effect = slow_download
        job = self.job_for()
        run_job(job, self.root, cancel=cancel)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["error"]["code"], ErrorCode.JOB_CANCELLED)
        self.assertEqual(self.stage_map(job)["fetch"]["status"], "cancelled")
        self.assertIsNone(job["case_id"])

        self.download.side_effect = self.fake_download
        cancel2 = CancelToken()

        def cancelled_agent(root, case_dir, video, style_hint, log, on_start, on_attempt, cancel=None):
            self.assertIs(cancel, cancel2)
            on_start("codex")
            cancel.cancel()
            on_attempt({"cli": "codex", "status": "cancelled", "seconds": 0.5, "reason": "任务已取消", "usage": None})
            return AgentResult(cancelled=True, failures=["任务已取消"])

        def script_with_cancel(job_obj, args, timeout=None, cancel=None):
            return self.fake_script(job_obj, args, timeout)

        with (mock.patch.dict("os.environ", {"VCA_AGENT_CLIS": "codex"}),
              mock.patch.object(pipeline, "run_script", side_effect=script_with_cancel),
              mock.patch.object(pipeline.agent_runner, "run_agents", side_effect=cancelled_agent)):
            job2 = self.job_for(analyzer="agent")
            run_job(job2, self.root, cancel=cancel2)
        self.assertEqual(job2["status"], "cancelled")
        self.assertEqual(job2["error"]["code"], ErrorCode.JOB_CANCELLED)
        self.assertEqual(self.stage_map(job2)["agent"]["status"], "cancelled")


class RevisionTest(unittest.TestCase):
    ORIGINAL = {"analysis.json": json.dumps(VALID, ensure_ascii=False), "prompts.md": PROMPTS,
                "report.html": "<html>v0</html>", "prompt_history.json": "{}"}
    CHECKS = "10 pass · 0 warn · 0 fail · 0 skipped"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.case = self.root / "output" / "1129_001_pub"
        self.case.mkdir(parents=True)
        for name, text in self.ORIGINAL.items():
            (self.case / name).write_text(text, encoding="utf-8")
        (self.root / "downloads" / "1129").mkdir(parents=True)
        (self.root / "downloads" / "1129" / "1.mp4").write_bytes(b"video")
        self.reports = []
        self.report_code = 0
        self.scripts = []
        patches = [mock.patch.object(pipeline, "build_index"),
                   mock.patch.object(pipeline, "build_case_report", side_effect=self.fake_report),
                   mock.patch.object(pipeline, "run_script", side_effect=self.fake_script)]
        for patch in patches:
            patch.start()
        self.addCleanup(mock.patch.stopall)

    def fake_report(self, case_dir, video, log):
        self.reports.append((case_dir, video, revisions.load(case_dir)[-1]["status"]))
        if self.report_code == 0:
            (case_dir / "report.html").write_text("<html>rebuilt</html>", encoding="utf-8")
        return self.report_code, self.CHECKS if self.report_code == 0 else None

    def fake_script(self, job, args, timeout=None):
        self.scripts.append(args)
        folder = Path(args[args.index("--out-dir") + 1])
        folder.mkdir(parents=True)
        (folder / "frame_0001.jpg").write_bytes(b"jpg")
        return 0

    def read(self, name, folder=None):
        return ((folder or self.case) / name).read_text(encoding="utf-8")

    def fake_agents(self, cli="agy", edit=True, notes="B 版改成齐肩短发"):
        """cli 为 None 时模拟全部失败（先改坏文件再失败，验证回滚）。"""
        seen = []

        def run(root, case_dir, video, style_hint, log, on_start, on_attempt, revision):
            seen.append(revision)
            result = AgentResult()
            name = cli or "agy"
            on_start(name)
            if edit:
                (case_dir / "prompts.md").write_text(PROMPTS + "\n齐肩短发\n", encoding="utf-8")
                (case_dir / "report.html").write_text("<html>half</html>", encoding="utf-8")
                revision.notes.write_text(notes, encoding="utf-8")
            if cli is None:
                revision.reset()
                on_attempt({"cli": name, "status": "failed", "seconds": 1.0, "reason": "未产生修改", "usage": None})
                result.failures.append("Gemini：未产生修改")
                (case_dir / "prompts.md").write_text("半成品", encoding="utf-8")
                return result
            on_attempt({"cli": name, "status": "ok", "seconds": 2.0, "reason": "产物校验通过", "usage": None})
            result.cli = name
            return result

        return mock.patch.object(pipeline.agent_runner, "run_agents", side_effect=run), seen

    def submit(self, text="B 版高马尾换成齐肩短发", targets=("B.image", "B.video"), files=None):
        return pipeline.new_revision("1129_001_pub", text, list(targets), files, self.root)

    def test_new_revision_validation(self):
        bad = [("1129_001_pub", "", None, None, "请填写修改意见"),
               ("1129_001_pub", "x" * 4001, None, None, "4000"),
               ("1129_001_pub", "改", ["D"], None, "targets"),
               ("1129_001_pub", "改", None, ["../../.env"], "附件路径不合法"),
               ("1129_001_pub", "改", None, ["revisions/files/none.png"], "附件不存在"),
               ("1129_001_pub", "改", None, "revisions/files/a.png", "列表"),
               ("../1129_001_pub", "改", None, None, "不合法"),
               ("1129_009", "改", None, None, "不存在")]
        for case_id, text, targets, files, message in bad:
            with self.assertRaises(ValueError) as ctx:
                pipeline.new_revision(case_id, text, targets, files, self.root)
            self.assertIn(message, str(ctx.exception), (case_id, text, targets, files))
        (self.case / "prompts.md").unlink()
        with self.assertRaises(ValueError) as ctx:
            self.submit()
        self.assertIn("没有 prompts.md", str(ctx.exception))
        self.assertFalse((self.case / "revisions.json").exists())

    def test_new_revision_records_queued_round(self):
        folder = self.case / "revisions" / "files"
        folder.mkdir(parents=True)
        (folder / "x_shot.png").write_bytes(b"png")
        job, record = self.submit(targets=(), files=["revisions/files/x_shot.png", "revisions/files/x_shot.png"])
        self.assertEqual((job["kind"], job["revision_id"], job["case_id"], job["input"], job["status"]),
                         ("revise", "r1", "1129_001_pub", "1129_001_pub · 修改意见 r1", "queued"))
        self.assertEqual([s["key"] for s in job["stages"]], ["prepare", "revise", "report"])
        self.assertEqual((record["targets"], record["files"], record["status"], record["job_id"], record["snapshot"]),
                         (["all"], ["revisions/files/x_shot.png"], "queued", job["id"], "revisions/v1/"))
        saved = json.loads(self.read("revisions.json"))
        self.assertEqual((saved["schema"], [r["id"] for r in saved["revisions"]]), (1, ["r1"]))
        _, second = self.submit(targets=["A", "all"])
        self.assertEqual((second["id"], second["n"], second["targets"]), ("r2", 2, ["all"]))

    def test_revision_success(self):
        folder = self.case / "revisions" / "files"
        folder.mkdir(parents=True)
        (folder / "x_clip.mp4").write_bytes(b"mp4")
        job, _ = self.submit(files=["revisions/files/x_clip.mp4"])
        agents, seen = self.fake_agents()
        with agents:
            run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["step"], d["agent_cli"], d["report"], d["video"]),
                         ("done", "完成（Gemini 修改）", "agy", "/output/1129_001_pub/report.html", "downloads/1129/1.mp4"))
        self.assertEqual([(s["key"], s["status"], s["note"]) for s in d["stages"]],
                         [("prepare", "done", "快照 revisions/v1/"), ("revise", "done", "Gemini 完成"),
                          ("report", "done", self.CHECKS)])
        self.assertEqual([a["status"] for a in d["stages"][1]["attempts"]], ["ok"])
        record = revisions.get(self.case, "r1")
        self.assertEqual((record["status"], record["cli"], record["summary"], record["checks"], record["error"]),
                         ("done", "agy", "B 版改成齐肩短发", self.CHECKS, None))
        snapshot = self.case / "revisions" / "v1"
        self.assertEqual(sorted(p.name for p in snapshot.iterdir()), ["analysis.json", "prompts.md"])
        self.assertEqual(self.read("prompts.md", snapshot), PROMPTS)
        self.assertIn("齐肩短发", self.read("prompts.md"))
        self.assertEqual(self.reports, [(self.case, self.root / "downloads/1129/1.mp4", "running")],
                         "出报告时该轮记录与快照已经写好")
        self.assertEqual(self.scripts[0][:2], ["frame_analyzer.py", str(folder / "x_clip.mp4")])
        self.assertEqual(self.scripts[0][-2:], ["--max-frames", "4"])
        revision = seen[0]
        self.assertEqual(revision.attachments[0]["frames"], [folder / "x_clip_frames" / "frame_0001.jpg"])

    def test_revision_failure_restores_and_retry_reuses_round(self):
        job, _ = self.submit()
        agents, _ = self.fake_agents(cli=None)
        with agents:
            run_job(job, self.root)
        d = job.to_dict()
        self.assertEqual((d["status"], d["error"]["reason"]), ("failed", "按意见修改未成功"))
        self.assertEqual(d["error"]["detail"], "Gemini：未产生修改")
        self.assertEqual([(s["status"], s["note"]) for s in d["stages"]],
                         [("done", "快照 revisions/v1/"), ("failed", "Gemini 均未成功"), ("pending", None)])
        for name, text in self.ORIGINAL.items():
            self.assertEqual(self.read(name), text, name)
        self.assertFalse((self.case / "revisions" / "r1_notes.md").exists())
        record = revisions.get(self.case, "r1")
        self.assertEqual((record["status"], record["error"]), ("failed", "按意见修改未成功"))
        self.assertEqual(job["case_id"], "1129_001_pub")

        job.update(status="queued")
        agents, _ = self.fake_agents()
        with agents:
            run_job(job, self.root)
        self.assertEqual(job["status"], "done")
        self.assertEqual([(r["id"], r["status"], r["error"]) for r in revisions.load(self.case)], [("r1", "done", None)])

    def test_report_failure_restores(self):
        self.report_code = 2
        job, _ = self.submit()
        agents, _ = self.fake_agents()
        with agents:
            run_job(job, self.root)
        self.assertEqual((job["status"], job["error"]["reason"]), ("failed", "报告生成失败（退出码 2）"))
        self.assertEqual([s["status"] for s in job["stages"]], ["done", "done", "failed"])
        for name, text in self.ORIGINAL.items():
            self.assertEqual(self.read(name), text, name)
        self.assertEqual(revisions.get(self.case, "r1")["status"], "failed")

    def test_restore_revision(self):
        job, _ = self.submit()
        agents, _ = self.fake_agents()
        with agents:
            run_job(job, self.root)
        revised = self.read("prompts.md")
        record = pipeline.restore_revision("1129_001_pub", "r1", self.root)
        self.assertEqual((record["id"], record["kind"], record["restored_from"], record["status"], record["checks"]),
                         ("r2", "restore", "r1", "done", self.CHECKS))
        self.assertEqual((record["text"], record["targets"], record["files"]), ("恢复到 r1 修改前", [], []))
        self.assertEqual(self.read("prompts.md"), PROMPTS)
        self.assertEqual(self.read("prompts.md", self.case / "revisions" / "v2"), revised)
        self.assertEqual(self.reports[-1][2], "running", "restore 记录在出报告前已写入")

        with self.assertRaises(LookupError):
            pipeline.restore_revision("1129_001_pub", "r9", self.root)
        with self.assertRaises(LookupError):
            pipeline.restore_revision("1129_001_pub", "../x", self.root)
        self.report_code = 1
        with self.assertRaises(RuntimeError):
            pipeline.restore_revision("1129_001_pub", "r2", self.root)
        self.assertEqual(self.read("prompts.md"), PROMPTS, "报告失败时撤回恢复")
        self.assertEqual(revisions.load(self.case)[-1]["status"], "failed")

    def test_abort_interrupted_revision(self):
        job, record = self.submit()
        revisions.update(self.case, record["id"], status="running")
        revisions.take_snapshot(self.case, record)
        (self.case / "prompts.md").write_text("半成品", encoding="utf-8")
        pipeline.abort_revision(job, self.root)
        self.assertEqual(self.read("prompts.md"), PROMPTS)
        self.assertEqual(revisions.get(self.case, "r1")["error"], "服务重启中断")

    def test_revision_cancel_rolls_back_snapshot(self):
        job, _ = self.submit()
        cancel = CancelToken()

        def cancelled_agents(root, case_dir, video, style_hint, log, on_start, on_attempt, revision, cancel=None):
            on_start("agy")
            (case_dir / "prompts.md").write_text("未完成的修改", encoding="utf-8")
            cancel.cancel()
            on_attempt({"cli": "agy", "status": "cancelled", "seconds": 0.4, "reason": "任务已取消", "usage": None})
            return AgentResult(cancelled=True, failures=["任务已取消"])

        with mock.patch.object(pipeline.agent_runner, "run_agents", side_effect=cancelled_agents):
            run_job(job, self.root, cancel=cancel)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(job["error"]["code"], ErrorCode.JOB_CANCELLED)
        self.assertEqual(self.read("prompts.md"), PROMPTS)
        self.assertEqual(revisions.get(self.case, "r1")["status"], "failed")
        self.assertEqual(revisions.get(self.case, "r1")["error"], "任务已取消")
        revise_stage = {s["key"]: s for s in job["stages"]}["revise"]
        self.assertEqual(revise_stage["status"], "cancelled")
        usage_lines = (self.root / "output" / ".usage.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(usage_lines), 1)
        event = json.loads(usage_lines[0])
        self.assertEqual((event["kind"], event["provider"], event["status"], event["error_code"]),
                         ("revise", "agy", "cancelled", ErrorCode.JOB_CANCELLED))

    def test_revision_error_codes(self):
        job, _ = self.submit()
        job.update(revision_id="r99")
        run_job(job, self.root)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error"]["code"], ErrorCode.REVISION_NOT_FOUND)

        job2, _ = self.submit()
        agents, _ = self.fake_agents(cli=None)
        with agents:
            run_job(job2, self.root)
        self.assertEqual(job2["status"], "failed")
        self.assertEqual(job2["error"]["code"], ErrorCode.REVISION_FAILED)


if __name__ == "__main__":
    unittest.main()
