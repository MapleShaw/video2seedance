"""Unit tests for config, domain, telemetry, logging_setup, and schema extensions."""
from __future__ import annotations

import builtins
import io
import json
import logging
import os
import sys
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

from jsonschema import Draft7Validator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import config
import domain
import logging_setup
import schema
import telemetry


def _minimal_analysis() -> dict:
    return {
        "meta": {"title": "sample"},
        "summary": {"one_liner": "demo"},
        "timeline": [],
        "visual_language": {},
        "rhythm_structure": {},
        "camera_language": {},
        "emotion_and_psychology": {},
        "viral_mechanics": {},
        "transferable_pattern": {},
        "seedance_translation": {},
        "next_step_assets": {},
    }


class TestConfig(unittest.TestCase):
    def test_defaults_and_frozen_dataclasses(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            cfg = config.load_config(env={}, root=root)

            self.assertEqual(cfg.paths.root, root)
            self.assertEqual(cfg.paths.output_dir, root / "output")
            self.assertEqual(cfg.paths.downloads_dir, root / "downloads")
            self.assertEqual(cfg.paths.goodcase_dir, root / "goodcase")
            self.assertEqual(cfg.paths.usage_log_path, root / "output" / ".usage.jsonl")
            self.assertEqual(cfg.paths.agy_brain_dir, Path.home() / ".gemini" / "antigravity-cli" / "brain")

            self.assertEqual(cfg.server.host, "127.0.0.1")
            self.assertEqual(cfg.server.port, 8765)
            self.assertEqual(cfg.server.workers, 1)
            self.assertEqual(cfg.server.max_upload_bytes, 2 * 1024 ** 3)
            self.assertEqual(cfg.server.max_json_bytes, 64 * 1024)
            self.assertEqual(cfg.server.keep_jobs, 50)
            self.assertEqual(cfg.server.chunk_bytes, 256 * 1024)

            self.assertEqual(cfg.agent.clis, ("agy", "codex", "claude"))
            self.assertEqual(cfg.agent.timeout_s, 1800)
            self.assertEqual(cfg.agent.agy_model, "gemini-4-neon-high")

            self.assertTrue(cfg.download.enabled)
            self.assertEqual(cfg.download.cookies_browser, "")
            self.assertEqual(cfg.download.chrome_path, "")
            self.assertEqual(cfg.download.timeout_s, 300)
            self.assertEqual(cfg.download.browser_timeout_s, 60)

            self.assertEqual(cfg.model_api.gemini_api_key, "")
            self.assertEqual(cfg.model_api.zenmux_api_key, "")
            self.assertEqual(cfg.model_api.zenmux_base_url, config.DEFAULT_ZENMUX_BASE_URL)
            self.assertEqual(cfg.model_api.vision_model, "anthropic/claude-sonnet-4.6")
            self.assertEqual(cfg.model_api.seedance_model, "anthropic/claude-sonnet-4.6")
            self.assertIsNone(cfg.model_api.seedance_skill_path)

            self.assertEqual(cfg.runtime.timezone, config.TZ)
            self.assertEqual(cfg.runtime.workspace_id, "local")
            self.assertEqual(cfg.runtime.analyze_timeout_s, 3600)
            self.assertEqual(cfg.runtime.log_level, "INFO")
            self.assertEqual(cfg.runtime.log_format, "text")

            with self.assertRaises(FrozenInstanceError):
                cfg.runtime.workspace_id = "other"  # type: ignore[misc]

    def test_dynamic_os_environ_overrides(self):
        with mock.patch.dict(
            os.environ,
            {
                "VCA_HOST": "0.0.0.0",
                "VCA_PORT": "9001",
                "VCA_WORKERS": "4",
                "VCA_AGENT_CLIS": "codex, agy, invalid, codex",
                "VCA_AGENT_TIMEOUT": "30",
                "VCA_AGY_MODEL": "gemini-4-carbon-high",
                "VCA_ENABLE_DOWNLOAD": "false",
                "VCA_COOKIES_BROWSER": "chrome",
                "VCA_CHROME_PATH": "/tmp/chrome",
                "VCA_DOWNLOAD_TIMEOUT": "120",
                "VCA_BROWSER_TIMEOUT": "45",
                "GOOGLE_API_KEY": "google-secret-key",
                "ZENMUX_API_KEY": "zenmux-secret-key",
                "ZENMUX_BASE_URL": "https://example.invalid/v1",
                "VISION_MODEL": "vision-x",
                "SEEDANCE_MODEL": "seedance-x",
                "SEEDANCE_SKILL_PATH": "/tmp/SKILL.md",
                "VCA_WORKSPACE_ID": "team-alpha",
                "VCA_ANALYZE_TIMEOUT": "1200",
                "VCA_LOG_LEVEL": "debug",
                "VCA_LOG_FORMAT": "JSON",
            },
            clear=True,
        ):
            cfg = config.load_config()
            self.assertEqual(cfg.server.host, "0.0.0.0")
            self.assertEqual(cfg.server.port, 9001)
            self.assertEqual(cfg.server.workers, 4)
            self.assertEqual(cfg.agent.clis, ("codex", "agy"))
            self.assertEqual(cfg.agent.timeout_s, 60)
            self.assertEqual(cfg.agent.agy_model, "gemini-4-carbon-high")
            self.assertFalse(cfg.download.enabled)
            self.assertEqual(cfg.download.cookies_browser, "chrome")
            self.assertEqual(cfg.download.chrome_path, "/tmp/chrome")
            self.assertEqual(cfg.download.timeout_s, 120)
            self.assertEqual(cfg.download.browser_timeout_s, 45)
            self.assertEqual(cfg.model_api.gemini_api_key, "google-secret-key")
            self.assertEqual(cfg.model_api.zenmux_api_key, "zenmux-secret-key")
            self.assertEqual(cfg.model_api.zenmux_base_url, "https://example.invalid/v1")
            self.assertEqual(cfg.model_api.vision_model, "vision-x")
            self.assertEqual(cfg.model_api.seedance_model, "seedance-x")
            self.assertEqual(cfg.model_api.seedance_skill_path, Path("/tmp/SKILL.md"))
            self.assertEqual(cfg.runtime.workspace_id, "team-alpha")
            self.assertEqual(cfg.runtime.analyze_timeout_s, 1200)
            self.assertEqual(cfg.runtime.log_level, "DEBUG")
            self.assertEqual(cfg.runtime.log_format, "json")

        with mock.patch.dict(os.environ, {"VCA_WORKSPACE_ID": "team-beta"}, clear=True):
            cfg_next = config.load_config()
            self.assertEqual(cfg_next.runtime.workspace_id, "team-beta")

    def test_cli_disable_and_download_bool_variants(self):
        for disabled_raw in ("none", "NONE", "off", "0", ""):
            cfg = config.load_config(env={"VCA_AGENT_CLIS": disabled_raw})
            self.assertEqual(cfg.agent.clis, ())

        for false_raw in ("0", "false", "FALSE", "no", "No", "off", "OFF"):
            cfg = config.load_config(env={"VCA_ENABLE_DOWNLOAD": false_raw})
            self.assertFalse(cfg.download.enabled)

        for true_raw in ("1", "true", "yes", "on"):
            cfg = config.load_config(env={"VCA_ENABLE_DOWNLOAD": true_raw})
            self.assertTrue(cfg.download.enabled)

    def test_invalid_numbers_fallback_to_defaults(self):
        cfg = config.load_config(
            env={
                "VCA_PORT": "not-a-port",
                "VCA_WORKERS": "abc",
                "VCA_MAX_UPLOAD_BYTES": "huge",
                "VCA_AGENT_TIMEOUT": "invalid",
                "VCA_DOWNLOAD_TIMEOUT": "bad",
                "VCA_BROWSER_TIMEOUT": "nope",
                "VCA_ANALYZE_TIMEOUT": "nan",
                "VCA_TIMEZONE": "Invalid/Timezone",
            }
        )
        self.assertEqual(cfg.server.port, 8765)
        self.assertEqual(cfg.server.workers, 1)
        self.assertEqual(cfg.server.max_upload_bytes, 2 * 1024 ** 3)
        self.assertEqual(cfg.agent.timeout_s, 1800)
        self.assertEqual(cfg.download.timeout_s, 300)
        self.assertEqual(cfg.download.browser_timeout_s, 60)
        self.assertEqual(cfg.runtime.analyze_timeout_s, 3600)
        self.assertEqual(cfg.runtime.timezone, config.TZ)

    def test_redact_secrets_covers_all_six_keys(self):
        fake_env = {
            "GEMINI_API_KEY": "gem-1111",
            "GOOGLE_API_KEY": "goo-2222",
            "ZENMUX_API_KEY": "zen-3333",
            "OPENAI_API_KEY": "oai-4444",
            "CODEX_API_KEY": "cdx-5555",
            "ANTHROPIC_API_KEY": "ant-6666",
        }
        self.assertEqual(set(fake_env.keys()), set(config.SECRET_ENV_KEYS))
        raw_text = " ".join(f"{name}={secret}" for name, secret in fake_env.items())
        masked = config.redact_secrets(raw_text, env=fake_env)
        for secret in fake_env.values():
            self.assertNotIn(secret, masked)
        self.assertEqual(masked.count("***"), 6)

        short_env = {"GEMINI_API_KEY": "abc"}
        self.assertEqual(config.redact_secrets("token=abc", env=short_env), "token=abc")

    def test_write_json_atomic_and_concurrency(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "nested" / "state.json"
            payload = {"case": "0101_001", "note": "中文内容"}
            config.write_json_atomic(target, payload)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), payload)
            leftovers = [item for item in target.parent.iterdir() if item.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            errors: list[Exception] = []

            def writer(index: int) -> None:
                try:
                    config.write_json_atomic(target, {"writer": index})
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(idx,)) for idx in range(10)]
            for worker in threads:
                worker.start()
            for worker in threads:
                worker.join()

            self.assertEqual(errors, [])
            loaded = json.loads(target.read_text(encoding="utf-8"))
            self.assertIn("writer", loaded)
            leftovers_after = [item for item in target.parent.iterdir() if item.name.endswith(".tmp")]
            self.assertEqual(leftovers_after, [])

    def test_load_env_handles_missing_dotenv(self):
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "dotenv":
                raise ImportError("missing dotenv")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            config.load_env(Path("/nonexistent"))

    def test_now_iso_format(self):
        stamp = config.now_iso()
        self.assertIn("T", stamp)
        self.assertTrue(stamp.endswith("+08:00"))


class TestDomain(unittest.TestCase):
    def test_enums_and_status_groups(self):
        self.assertEqual(domain.JobStatus.QUEUED, "queued")
        self.assertEqual(domain.JobStatus.CANCELLED, "cancelled")
        self.assertEqual(domain.JobKind.ANALYZE, "analyze")
        self.assertEqual(domain.JobKind.REVISE, "revise")
        self.assertEqual(domain.StageStatus.SKIPPED, "skipped")
        self.assertEqual(domain.StageStatus.CANCELLED, "cancelled")
        self.assertEqual(domain.RevisionStatus.DONE, "done")
        self.assertEqual(domain.RevisionKind.FEEDBACK, "feedback")
        self.assertEqual(domain.RevisionKind.RESTORE, "restore")
        self.assertEqual(domain.CaseStatus.WIP, "")
        self.assertEqual(domain.CaseStatus.PUBLISHED, "pub")
        self.assertEqual(domain.CaseStatus.DELETED, "del")

        self.assertEqual(
            domain.ACTIVE_JOB_STATUSES,
            frozenset({"downloading", "analyzing", "agent_running"}),
        )
        self.assertEqual(
            domain.BUSY_JOB_STATUSES,
            frozenset({"queued", "downloading", "analyzing", "agent_running"}),
        )
        self.assertEqual(
            domain.RETRYABLE_JOB_STATUSES,
            frozenset({"failed", "needs_upload", "ready_for_agent"}),
        )
        self.assertEqual(
            domain.TERMINAL_JOB_STATUSES,
            frozenset({"done", "failed", "cancelled"}),
        )

        expected_error_codes = {
            "BAD_REQUEST",
            "FORBIDDEN",
            "NOT_FOUND",
            "CONFLICT",
            "LENGTH_REQUIRED",
            "PAYLOAD_TOO_LARGE",
            "INTERNAL_ERROR",
            "DOWNLOAD_DISABLED",
            "INVALID_URL",
            "UNSAFE_URL",
            "DOWNLOAD_COOKIES_REQUIRED",
            "DOWNLOAD_XHS_EXPIRED",
            "DOWNLOAD_NO_VIDEO",
            "DOWNLOAD_UNSUPPORTED",
            "DOWNLOAD_LOGIN_REQUIRED",
            "DOWNLOAD_FORBIDDEN",
            "DOWNLOAD_NO_FORMATS",
            "DOWNLOAD_GONE",
            "DOWNLOAD_TIMEOUT",
            "DOWNLOAD_FAILED",
            "INVALID_VIDEO",
            "TRANSCODE_FAILED",
            "ANALYZE_TIMEOUT",
            "ANALYZE_FAILED",
            "AGENT_UNAVAILABLE",
            "AGENT_FAILED",
            "REPORT_FAILED",
            "REVISION_NOT_FOUND",
            "REVISION_NO_SNAPSHOT",
            "REVISION_UNCHANGED",
            "REVISION_FAILED",
            "CASE_BUSY",
            "INVALID_ATTACHMENT",
            "SERVER_RESTARTED",
            "JOB_CANCELLED",
        }
        self.assertTrue(expected_error_codes.issubset(set(domain.ErrorCode.__members__.keys())))

    def test_cancel_token_lifecycle(self):
        token = domain.CancelToken()
        self.assertFalse(token.is_cancelled)

        calls: list[str] = []
        token.on_cancel(lambda: calls.append("first"))
        unregister_second = token.on_cancel(lambda: calls.append("second"))
        token.on_cancel(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        token.on_cancel(lambda: calls.append("third"))

        unregister_second()
        unregister_second()

        with self.assertLogs("vca.domain", level="WARNING") as captured:
            self.assertTrue(token.cancel())
        self.assertTrue(any("boom" in msg for msg in captured.output))
        self.assertTrue(token.is_cancelled)
        self.assertEqual(calls, ["first", "third"])

        self.assertFalse(token.cancel())
        self.assertEqual(calls, ["first", "third"])

        late_calls: list[str] = []
        unregister_late = token.on_cancel(lambda: late_calls.append("late"))
        self.assertEqual(late_calls, ["late"])
        unregister_late()

    def test_cancel_token_concurrent_cancel_once(self):
        token = domain.CancelToken()
        results: list[bool] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def racer() -> None:
            barrier.wait()
            won = token.cancel()
            with lock:
                results.append(won)

        threads = [threading.Thread(target=racer) for _ in range(8)]
        for worker in threads:
            worker.start()
        for worker in threads:
            worker.join()

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 7)


class TestTelemetry(unittest.TestCase):
    def test_jsonl_sink_append_and_default_sink(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            sink = telemetry.default_sink(root=root)
            self.assertEqual(sink.path, root / "output" / ".usage.jsonl")

            event_one = telemetry.UsageEvent(
                ts="2026-12-04T22:00:00+08:00",
                workspace_id="local",
                job_id="job-1",
                case_id="1204_001",
                kind="analyze",
                analyzer="agent",
                provider="agy",
                model="gemini-4-neon-high",
                duration_ms=1234,
                tokens={"input": 100, "output": 50},
            )
            event_two = telemetry.UsageEvent(
                ts="2026-12-04T22:01:00+08:00",
                workspace_id="local",
                job_id="job-2",
                case_id=None,
                kind="revise",
                analyzer="agent",
                provider="codex",
                status="error",
                error_code=domain.ErrorCode.AGENT_FAILED,
            )

            telemetry.NullTelemetrySink().emit(event_one)
            sink.emit(event_one)
            sink.emit(event_two)

            lines = sink.path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            parsed_one = json.loads(lines[0])
            parsed_two = json.loads(lines[1])
            self.assertEqual(parsed_one["provider"], "agy")
            self.assertEqual(parsed_one["schema"], 1)
            self.assertEqual(parsed_two["error_code"], "agent_failed")

    def test_jsonl_sink_swallows_os_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = Path(tmpdir)
            sink = telemetry.JsonlTelemetrySink(bad_path)
            event = telemetry.UsageEvent(
                ts="2026-12-04T22:00:00+08:00",
                workspace_id="local",
                job_id="job-err",
                case_id=None,
                kind="analyze",
                analyzer="agent",
                provider="agy",
            )
            with self.assertLogs("vca.telemetry", level="WARNING") as captured:
                sink.emit(event)
            self.assertTrue(any("Failed to append usage telemetry" in msg for msg in captured.output))


class TestLoggingSetup(unittest.TestCase):
    def tearDown(self):
        root_logger = logging.getLogger("vca")
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()

    def test_text_and_json_formats_to_stderr_without_duplicate_handlers(self):
        stdout_buf = io.StringIO()
        stderr_text = io.StringIO()
        with mock.patch("sys.stdout", stdout_buf), mock.patch("sys.stderr", stderr_text):
            logger = logging_setup.configure_logging(level="INFO", fmt="text")
            logging_setup.configure_logging(level="INFO", fmt="text")
            self.assertEqual(len(logger.handlers), 1)

            child = logging_setup.get_logger("pipeline")
            self.assertEqual(child.name, "vca.pipeline")
            self.assertEqual(logging_setup.get_logger("vca.pipeline").name, "vca.pipeline")
            self.assertEqual(logging_setup.get_logger().name, "vca")

            child.info(
                "stage started",
                extra={"job_id": "j1", "case_id": "1204_001", "stage": "frames", "provider": "agy"},
            )

        self.assertEqual(stdout_buf.getvalue(), "")
        text_out = stderr_text.getvalue()
        self.assertIn("[INFO] vca.pipeline: stage started", text_out)
        self.assertIn("job_id=j1", text_out)
        self.assertIn("case_id=1204_001", text_out)
        self.assertIn("stage=frames", text_out)

        stderr_json = io.StringIO()
        with mock.patch("sys.stderr", stderr_json):
            logger = logging_setup.configure_logging(level="DEBUG", fmt="json")
            self.assertEqual(len(logger.handlers), 1)
            logging_setup.get_logger("server").warning(
                "request failed",
                extra={"job_id": "j2", "error_code": "bad_request", "duration_ms": 42},
            )

        payload = json.loads(stderr_json.getvalue().strip())
        self.assertEqual(payload["level"], "WARNING")
        self.assertEqual(payload["logger"], "vca.server")
        self.assertEqual(payload["msg"], "request failed")
        self.assertEqual(payload["job_id"], "j2")
        self.assertEqual(payload["error_code"], "bad_request")
        self.assertEqual(payload["duration_ms"], 42)
        self.assertIn("ts", payload)

    def test_configure_logging_reads_env_defaults(self):
        stderr_env = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"VCA_LOG_LEVEL": "WARNING", "VCA_LOG_FORMAT": "json"}, clear=True),
            mock.patch("sys.stderr", stderr_env),
        ):
            logger = logging_setup.configure_logging()
            self.assertEqual(logger.level, logging.WARNING)
            logging_setup.get_logger("envcheck").info("suppressed")
            logging_setup.get_logger("envcheck").warning("visible", extra={"provider": "agy"})

        lines = stderr_env.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        parsed = json.loads(lines[0])
        self.assertEqual(parsed["msg"], "visible")
        self.assertEqual(parsed["provider"], "agy")


class TestSchemaExtension(unittest.TestCase):
    def test_schema_version_and_meta_backward_compatibility(self):
        self.assertEqual(schema.ANALYSIS_SCHEMA_VERSION, 1)
        validator = Draft7Validator(schema.ANALYSIS_SCHEMA)

        legacy = _minimal_analysis()
        self.assertEqual(list(validator.iter_errors(legacy)), [])

        for status_value in ("", "pub", "del"):
            modern = _minimal_analysis()
            modern["schema_version"] = 1
            modern["meta"] = {
                "title": "modern",
                "status": status_value,
                "workspace_id": "local",
                "case_uuid": "uuid-1234",
                "custom_field": True,
            }
            self.assertEqual(list(validator.iter_errors(modern)), [])

        invalid_version = _minimal_analysis()
        invalid_version["schema_version"] = 0
        self.assertTrue(list(validator.iter_errors(invalid_version)))

        invalid_status = _minimal_analysis()
        invalid_status["meta"] = {"status": "archived"}
        self.assertTrue(list(validator.iter_errors(invalid_status)))


if __name__ == "__main__":
    unittest.main()
