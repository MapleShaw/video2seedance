"""
test_video_downloader.py

Unit tests for video_downloader without network: link extraction, platform
detection, SSRF guard, Douyin URL normalisation, yt-dlp error classification
(fixtures are real yt-dlp 2026.10.26 output), command construction, the
cookie-retry strategy with a stubbed yt-dlp runner, and the douyin-browser
fallback (DOM parsing, browser lookup, direct-link fetch against a loopback server).
"""

import http.server
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from domain import CancelToken, ErrorCode  # noqa: E402
import video_downloader as vd  # noqa: E402
from video_downloader import (  # noqa: E402
    PLATFORMS,
    DownloadError,
    build_command,
    classify_error,
    classify_error_code,
    detect_platform,
    download_video,
    extract_url,
    find_chrome,
    is_safe_url,
    normalize_url,
    parse_douyin_dom,
)

REPORT = ("; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the "
          "appropriate issue template. Confirm you are on the latest version using  yt-dlp -U")
ERR_DOUYIN = "ERROR: [Douyin] 7516480886684568891: Fresh cookies (not necessarily logged in) are needed" + REPORT
ERR_XHS = "ERROR: [XiaoHongShu] 6854320b0000000012014d80: No video formats found!" + REPORT
ERR_X_NO_VIDEO = "ERROR: [twitter] 1744841706885849319: No video could be found in this tweet"
ERR_YT_FORMATS = "ERROR: [youtube] jNQXAC9IVRw: No video formats found!" + REPORT
ERR_UNSUPPORTED = "ERROR: Unsupported URL: https://www.iesdouyin.com/share/video/7298145681699622182/"
ERR_SIGN_IN = ("ERROR: [youtube] abc: Sign in to confirm you're not a bot. "
               "Use --cookies-from-browser or --cookies for the authentication.")
ERR_403 = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
ERR_404 = "ERROR: [generic] Unable to download webpage: HTTP Error 404: Not Found"
ERR_TIMEOUT = "ERROR: [twitter] 1: Unable to download JSON metadata: <urlopen error timed out>"

AWEME = "7710603700096536491"
CDN = "https://v11-weba.douyinvod.com/ff5a/video/tos/cn/?a=6383&br=1300&l=2026"


def douyin_page(canonical=f"https://www.douyin.com/video/{AWEME}",
                sources=(CDN.replace("&", "&amp;"), "https://www.douyin.com/aweme/v1/play/?aid=6383&amp;file_id=c6")):
    tags = "".join(f'<source class="" src="{src}">' for src in sources)
    return (
        f'<html><head><title>猝不及防浇了个透心凉！ #留学生活vlog - 抖音</title>'
        f'<link rel="canonical" href="{canonical}" data-rh="true">'
        '<script type="application/ld+json">{"@type": "BreadcrumbList", "itemListElement": ['
        '{"position": 1, "name": "抖音", "item": "https://www.douyin.com"},'
        '{"position": 2, "name": "Alita～", "item": "https://www.douyin.com/user/MS4wLjABAAAA"}]}</script>'
        f'</head><body><video crossorigin="anonymous"></video>'
        f'<video class="" autoplay="" data-index="-1">{tags}</video>'
        '<video><source src="https://v3-web.douyinvod.com/related.mp4"></video></body></html>'
    )


class TestExtractUrl(unittest.TestCase):
    def test_douyin_share_text(self):
        text = "7.68 复制打开抖音，看看【某某的作品】春天来了 # 风景 https://v.douyin.com/iRNBho6u/ Mwg:/ 09/21 F@u.Fh"
        self.assertEqual(extract_url(text), "https://v.douyin.com/iRNBho6u/")

    def test_xiaohongshu_share_text(self):
        text = ("【春日穿搭 - 小红薯 | 小红书 - 你的生活指南】 😆 Xk3vYbZmPq9 😆 "
                "http://xhslink.com/a/AbCdEf123，复制本条信息，打开【小红书】App查看精彩内容！")
        self.assertEqual(extract_url(text), "http://xhslink.com/a/AbCdEf123")

    def test_chinese_punctuation_tail(self):
        self.assertEqual(extract_url("看这个https://x.com/a/status/1。"), "https://x.com/a/status/1")
        self.assertEqual(extract_url("（https://b23.tv/AbC）"), "https://b23.tv/AbC")
        self.assertEqual(extract_url("链接：https://www.youtube.com/watch?v=jNQXAC9IVRw】"),
                         "https://www.youtube.com/watch?v=jNQXAC9IVRw")

    def test_keeps_query(self):
        url = "https://www.xiaohongshu.com/explore/6854320b0000000012014d80?xsec_token=CBG8Y-pZ=&xsec_source=app_share"
        self.assertEqual(extract_url(f"  {url}  "), url)

    def test_no_link(self):
        self.assertIsNone(extract_url("复制打开抖音，看看作品"))
        self.assertIsNone(extract_url(""))


class TestDetectPlatform(unittest.TestCase):
    def test_hosts(self):
        cases = {
            "https://v.douyin.com/iRNBho6u/": "douyin",
            "https://www.douyin.com/video/7516480886684568891": "douyin",
            "https://www.iesdouyin.com/share/video/7298145681699622182/": "douyin",
            "http://xhslink.com/a/AbCdEf123": "xiaohongshu",
            "https://www.xiaohongshu.com/explore/6854320b0000000012014d80": "xiaohongshu",
            "https://x.com/vercel/status/1744841706885849319": "x",
            "https://twitter.com/vercel/status/1744841706885849319": "x",
            "https://mobile.twitter.com/a/status/1": "x",
            "https://t.co/AbC": "x",
            "https://www.tiktok.com/@scout2015/video/6718335390845095173": "tiktok",
            "https://v.kuaishou.com/AbC": "kuaishou",
            "https://www.bilibili.com/video/BV1GJ411x7h7": "bilibili",
            "https://b23.tv/AbC": "bilibili",
            "https://youtu.be/jNQXAC9IVRw": "youtube",
            "https://m.youtube.com/watch?v=jNQXAC9IVRw": "youtube",
            "https://weibo.com/tv/show/1034:1": "weibo",
            "https://vimeo.com/1": "other",
            "https://notx.com/a": "other",
        }
        for url, platform in cases.items():
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), platform)
                self.assertIn(platform, PLATFORMS)


class TestSafeUrl(unittest.TestCase):
    def test_rejects_local_and_private(self):
        for url in (
            "http://localhost:8765/api", "http://foo.localhost/", "http://printer.local/",
            "http://127.0.0.1/", "http://10.0.0.1/", "http://172.16.5.4/", "http://192.168.1.1/",
            "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://100.64.0.1/",
            "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://[fd00::1]/",
            "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/", "http://0x7f.1/",
            "file:///etc/passwd", "ftp://example.com/a.mp4", "javascript:alert(1)", "http:///nohost", "",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_safe_url(url))

    def test_allows_public(self):
        for url in ("https://www.douyin.com/video/1", "https://x.com/a/status/1", "https://8.8.8.8/",
                    "https://cafe.be/", "https://[2606:4700:4700::1111]/"):
            with self.subTest(url=url):
                self.assertTrue(is_safe_url(url))

    def test_download_rejects_unsafe_before_running(self):
        with mock.patch.object(vd, "_run") as run, tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                download_video("看看 http://127.0.0.1:8765/output/x.mp4", out_dir=tmp)
            run.assert_not_called()


class TestNormalizeUrl(unittest.TestCase):
    def test_douyin_forms(self):
        target = "https://www.douyin.com/video/7298145681699622182"
        for url in (
            "https://www.iesdouyin.com/share/video/7298145681699622182/?region=CN&mid=1&u_code=x",
            "https://www.douyin.com/jingxuan?modal_id=7298145681699622182",
            "https://www.douyin.com/video/7298145681699622182?previous_page=app_code_link",
        ):
            with self.subTest(url=url):
                self.assertEqual(normalize_url(url), target)

    def test_leaves_others(self):
        for url in ("https://www.douyin.com/user/MS4wLjABAAAA", "https://x.com/a/status/1",
                    "https://www.xiaohongshu.com/explore/6854320b0000000012014d80?xsec_token=a"):
            with self.subTest(url=url):
                self.assertEqual(normalize_url(url), url)


class TestClassifyError(unittest.TestCase):
    def test_real_outputs(self):
        cases = [
            (ERR_DOUYIN, "douyin", vd.REASON_DOUYIN_COOKIES),
            (ERR_XHS, "xiaohongshu", vd.REASON_XHS_EXPIRED),
            (ERR_X_NO_VIDEO, "x", vd.REASON_NO_VIDEO),
            (ERR_YT_FORMATS, "youtube", vd.REASON_NO_FORMATS),
            (ERR_UNSUPPORTED, "douyin", vd.REASON_UNSUPPORTED),
            (ERR_SIGN_IN, "youtube", vd.REASON_LOGIN),
            (ERR_403, "other", vd.REASON_FORBIDDEN),
            (ERR_404, "other", vd.REASON_GONE),
            (ERR_TIMEOUT, "x", vd.REASON_NETWORK),
            ("下载超时（超过 300s），已终止", "x", vd.REASON_NETWORK),
            ("something odd", "other", vd.REASON_UNKNOWN),
        ]
        for output, platform, reason in cases:
            with self.subTest(reason=reason):
                got, hint = classify_error(output, platform)
                self.assertEqual(got, reason)
                self.assertTrue(hint)

    def test_platform_hints(self):
        self.assertIn("保存本地", classify_error(ERR_DOUYIN, "douyin")[1])
        self.assertIn("复制链接", classify_error(ERR_XHS, "xiaohongshu")[1])
        self.assertIn("网络", classify_error(ERR_TIMEOUT, "douyin")[1])

    def test_error_fields(self):
        err = DownloadError("douyin", "抖音需要浏览器 cookies", "hint", "x" * 5000)
        self.assertEqual(str(err), "抖音需要浏览器 cookies")
        self.assertEqual(len(err.detail), 2000)
        self.assertEqual((err.platform, err.hint), ("douyin", "hint"))


class TestBuildCommand(unittest.TestCase):
    def test_named_output_is_mp4_in_out_dir(self):
        cmd = build_command(["yt-dlp"], "https://x.com/a/status/1", "/out/1129", "3", None, "/tmp/vca")
        self.assertEqual(cmd[cmd.index("-o") + 1], "3.%(ext)s")
        self.assertEqual(cmd[cmd.index("--merge-output-format") + 1], "mp4")
        self.assertEqual(cmd[cmd.index("--remux-video") + 1], "mp4")
        paths = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-P"]
        self.assertEqual(paths, ["/out/1129", "temp:/tmp/vca"])
        self.assertNotIn("--cookies-from-browser", cmd)
        self.assertEqual(cmd[-1], "https://x.com/a/status/1")

    def test_default_name_and_cookies(self):
        cmd = build_command(["yt-dlp"], "https://youtu.be/a", "out", None, "chrome", "/tmp/vca")
        self.assertEqual(cmd[cmd.index("-o") + 1], "%(title).80s [%(id)s].%(ext)s")
        self.assertEqual(cmd[cmd.index("--cookies-from-browser") + 1], "chrome")

    def test_percent_in_name_is_literal(self):
        cmd = build_command(["yt-dlp"], "https://youtu.be/a", "out", "50%off", None, "/tmp/vca")
        self.assertEqual(cmd[cmd.index("-o") + 1], "50%%off.%(ext)s")


class TestParseDouyinDom(unittest.TestCase):
    def test_normal_page(self):
        info = parse_douyin_dom(douyin_page(), AWEME)
        self.assertEqual(info["url"], f"https://www.douyin.com/video/{AWEME}")
        self.assertEqual(info["title"], "猝不及防浇了个透心凉！ #留学生活vlog")
        self.assertEqual(info["uploader"], "Alita～")
        self.assertEqual(info["sources"], [CDN, "https://www.douyin.com/aweme/v1/play/?aid=6383&file_id=c6"])

    def test_canonical_mismatch(self):
        for canonical in (f"https://www.douyin.com/video/{AWEME[:-1]}0", "https://www.douyin.com/",
                          f"https://evil.example/video/{AWEME}", f"https://www.douyin.com/video/{AWEME}9"):
            with self.subTest(canonical=canonical):
                self.assertIsNone(parse_douyin_dom(douyin_page(canonical=canonical), AWEME))
        self.assertIsNone(parse_douyin_dom("<html><title>验证码中间页</title></html>", AWEME))

    def test_no_source(self):
        page = f'<link rel="canonical" href="https://www.douyin.com/video/{AWEME}"><video crossorigin="anonymous"></video>'
        self.assertIsNone(parse_douyin_dom(page, AWEME))

    def test_unsafe_sources_filtered(self):
        self.assertIsNone(parse_douyin_dom(douyin_page(sources=("blob:https://www.douyin.com/1",
                                                                "http://127.0.0.1/a.mp4")), AWEME))
        info = parse_douyin_dom(douyin_page(sources=("http://169.254.169.254/x", CDN)), AWEME)
        self.assertEqual(info["sources"], [CDN])

    def test_uploader_optional(self):
        page = douyin_page().replace('"/user/', '"/other/').replace("douyin.com/user/", "douyin.com/other/")
        self.assertEqual(parse_douyin_dom(page, AWEME)["uploader"], "")


class TestFindChrome(unittest.TestCase):
    def test_env_path_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "chrome"
            exe.write_text("")
            exe.chmod(0o755)
            with mock.patch.dict(os.environ, {"VCA_CHROME_PATH": str(exe)}):
                self.assertEqual(find_chrome(), str(exe))

    def test_none_found(self):
        with mock.patch.dict(os.environ, {"VCA_CHROME_PATH": "/nonexistent/chrome"}), \
                mock.patch.object(vd, "_CHROME_PATHS", ()), mock.patch.object(vd.shutil, "which", return_value=None):
            self.assertIsNone(find_chrome())


class _CdnHandler(http.server.BaseHTTPRequestHandler):
    referers: list = []

    def do_GET(self):
        self.referers.append(self.headers.get("Referer"))
        if self.path == "/video":
            self.reply("video/mp4", b"\x00" * 300_000)
        elif self.path == "/html":
            self.reply("text/html", b"<html>captcha</html>")
        else:
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()

    def reply(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestFetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CdnHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = os.path.join(self.tmp.name, "1.mp4")

    def fetch(self, path, logs=None):
        vd._fetch(self.base + path, self.dest, (logs if logs is not None else []).append, vd.time.monotonic() + 30)

    def test_streams_to_dest_with_referer_and_progress(self):
        logs = []
        self.fetch("/video", logs)
        self.assertEqual(os.listdir(self.tmp.name), ["1.mp4"])
        self.assertEqual(os.path.getsize(self.dest), 300_000)
        self.assertEqual(_CdnHandler.referers[-1], "https://www.douyin.com/")
        self.assertTrue(logs and logs[-1].endswith("100%"))

    def test_rejects_non_video_and_leaves_nothing(self):
        with self.assertRaises(vd._BrowserFailed):
            self.fetch("/html")
        self.assertEqual(os.listdir(self.tmp.name), [])

    def test_rejects_unsafe_redirect(self):
        with self.assertRaises(vd._BrowserFailed):
            self.fetch("/redirect")
        self.assertEqual(os.listdir(self.tmp.name), [])


class TestRun(unittest.TestCase):
    def fake(self, script: str) -> list[str]:
        return [sys.executable, "-I", "-c", script]

    def test_parses_markers_and_throttles_progress(self):
        jitter = [11, 12, 21, 19, 22, 31, 28, 55, 54, 100, 10, 14, 52, 100]
        script = "\n".join([
            "print('[info] start')",
            "print('VCA_META ' + '{\"webpage_url\": \"https://x.com/a/status/1\", \"duration\": 3.5}')",
            *[f"print('VCA_PROGRESS {p}.0%')" for p in jitter],
            "print('VCA_FILE /out/1.mp4')",
        ])
        logs = []
        code, meta, path, tail = vd._run(self.fake(script), 30, logs.append)
        self.assertEqual((code, path, tail), (0, "/out/1.mp4", "[info] start"))
        self.assertEqual(meta, {"webpage_url": "https://x.com/a/status/1", "duration": 3.5})
        self.assertEqual([line.split()[-1] for line in logs], ["11%", "21%", "31%", "55%", "100%", "10%", "52%", "100%"])

    def test_timeout_kills_process(self):
        code, _, path, tail = vd._run(self.fake("import time; print('started', flush=True); time.sleep(30)"),
                                      0.5, lambda _: None)
        self.assertEqual((code, path), (-1, ""))
        self.assertIn("下载超时", tail)
        self.assertEqual(classify_error(tail, "x")[0], vd.REASON_NETWORK)


class TestDownloadStrategy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.video = Path(self.tmp.name) / "1.mp4"
        self.video.write_bytes(b"\x00")
        patcher = mock.patch.object(vd, "_yt_dlp_command", return_value=["yt-dlp"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retries_with_cookies_on_auth_error(self):
        meta = {"webpage_url": "https://www.douyin.com/video/7298145681699622182", "duration": 12.5,
                "uploader": "u", "title": "t"}
        logs = []
        with mock.patch.object(vd, "_run", side_effect=[(1, {}, "", ERR_DOUYIN),
                                                        (0, meta, str(self.video), "")]) as run:
            result = download_video("https://www.iesdouyin.com/share/video/7298145681699622182/?region=CN",
                                    out_dir=self.tmp.name, name="1", cookies_browser="chrome", log=logs.append)
        self.assertEqual(run.call_count, 2)
        self.assertNotIn("--cookies-from-browser", run.call_args_list[0].args[0])
        self.assertIn("--cookies-from-browser", run.call_args_list[1].args[0])
        self.assertEqual(run.call_args_list[0].args[0][-1], "https://www.douyin.com/video/7298145681699622182")
        self.assertEqual(result.strategy, "yt-dlp+cookies:chrome")
        self.assertEqual((result.platform, result.title, result.uploader, result.duration),
                         ("douyin", "t", "u", 12.5))
        self.assertEqual(result.url, meta["webpage_url"])
        self.assertEqual(result.path, os.path.abspath(self.video))
        self.assertTrue(any("cookies" in line for line in logs))

    def test_no_retry_when_unrecoverable(self):
        with mock.patch.object(vd, "_run", return_value=(1, {}, "", ERR_X_NO_VIDEO)) as run:
            with self.assertRaises(DownloadError) as ctx:
                download_video("https://x.com/vercel/status/1744841706885849319", out_dir=self.tmp.name,
                               cookies_browser="chrome", log=lambda _: None)
        run.assert_called_once()
        self.assertEqual(ctx.exception.reason, vd.REASON_NO_VIDEO)
        self.assertEqual(ctx.exception.platform, "x")
        self.assertIn("No video could be found", ctx.exception.detail)

    def test_env_empty_means_no_cookies(self):
        with mock.patch.dict(os.environ, {"VCA_COOKIES_BROWSER": ""}), \
                mock.patch.object(vd, "find_chrome", return_value=None), \
                mock.patch.object(vd, "_run", return_value=(1, {}, "", ERR_DOUYIN)) as run:
            with self.assertRaises(DownloadError) as ctx:
                download_video("https://www.douyin.com/video/1234567890123456789", out_dir=self.tmp.name,
                               log=lambda _: None)
        run.assert_called_once()
        self.assertEqual(ctx.exception.reason, vd.REASON_DOUYIN_COOKIES)
        self.assertIn("VCA_CHROME_PATH", ctx.exception.hint)

    def test_env_browser_used_for_retry(self):
        with mock.patch.dict(os.environ, {"VCA_COOKIES_BROWSER": "firefox"}), \
                mock.patch.object(vd, "_run", return_value=(1, {}, "", ERR_SIGN_IN)) as run:
            with self.assertRaises(DownloadError):
                download_video("https://youtu.be/abc", out_dir=self.tmp.name, log=lambda _: None)
        self.assertEqual(run.call_count, 2)
        last = run.call_args_list[1].args[0]
        self.assertEqual(last[last.index("--cookies-from-browser") + 1], "firefox")


class TestDouyinBrowserFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mocks = {}
        for target, kwargs in (("_yt_dlp_command", {"return_value": ["yt-dlp"]}),
                               ("_run", {"return_value": (1, {}, "", ERR_DOUYIN)}),
                               ("find_chrome", {"return_value": "/chrome"}),
                               ("_probe_duration", {"return_value": 5.97})):
            patcher = mock.patch.object(vd, target, **kwargs)
            self.mocks[target] = patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {"VCA_COOKIES_BROWSER": ""})
        env.start()
        self.addCleanup(env.stop)

    def download(self, name="1"):
        return download_video(f"复制打开抖音 https://www.douyin.com/video/{AWEME}?previous_page=app_code_link",
                              out_dir=self.tmp.name, name=name, log=lambda _: None)

    def test_success(self):
        fetched = []

        def fake_fetch(src, dest, emit, deadline):
            fetched.append(src)
            if len(fetched) == 1:
                raise OSError("HTTP Error 403: Forbidden")
            Path(dest).write_bytes(b"\x00")

        with mock.patch.object(vd, "_render_page", return_value=douyin_page()) as render, \
                mock.patch.object(vd, "_fetch", side_effect=fake_fetch):
            result = self.download()
        render.assert_called_once()
        self.assertEqual(render.call_args.args[:2], ("/chrome", f"https://www.douyin.com/video/{AWEME}"))
        self.assertEqual(len(fetched), 2)
        self.assertEqual(result.path, os.path.abspath(os.path.join(self.tmp.name, "1.mp4")))
        self.assertEqual((result.strategy, result.platform, result.url, result.uploader, result.duration),
                         ("douyin-browser", "douyin", f"https://www.douyin.com/video/{AWEME}", "Alita～", 5.97))
        self.assertEqual(result.title, "猝不及防浇了个透心凉！ #留学生活vlog")

    def test_default_name_from_title(self):
        with mock.patch.object(vd, "_render_page", return_value=douyin_page().replace("透心凉！", "透/心:凉")), \
                mock.patch.object(vd, "_fetch", side_effect=lambda src, dest, *_: Path(dest).write_bytes(b"\x00")):
            result = self.download(name=None)
        self.assertEqual(os.path.basename(result.path), f"猝不及防浇了个透_心_凉 #留学生活vlog [{AWEME}].mp4")

    def test_failure_keeps_ytdlp_reason(self):
        with mock.patch.object(vd, "_render_page", return_value="<html><title>验证码中间页</title></html>"), \
                mock.patch.object(vd, "_fetch") as fetch:
            with self.assertRaises(DownloadError) as ctx:
                self.download()
        fetch.assert_not_called()
        err = ctx.exception
        self.assertEqual((err.platform, err.reason), ("douyin", vd.REASON_DOUYIN_COOKIES))
        self.assertIn("保存本地", err.hint)
        self.assertIn("[yt-dlp]", err.detail)
        self.assertIn("Fresh cookies", err.detail)
        self.assertIn("[douyin-browser] 页面里没有该作品的视频直链", err.detail)

    def test_render_timeout_reported(self):
        with mock.patch.object(vd, "_render_page", side_effect=vd._BrowserFailed("浏览器渲染超时（超过 60s），已终止")):
            with self.assertRaises(DownloadError) as ctx:
                self.download()
        self.assertIn("浏览器渲染超时", ctx.exception.detail)

    def test_broken_browser_binary_reported(self):
        with mock.patch.object(vd, "_render_page", side_effect=PermissionError("Permission denied: '/chrome'")):
            with self.assertRaises(DownloadError) as ctx:
                self.download()
        self.assertEqual(ctx.exception.reason, vd.REASON_DOUYIN_COOKIES)
        self.assertIn("Permission denied", ctx.exception.detail)

    def test_not_used_for_other_platforms(self):
        self.mocks["_run"].return_value = (1, {}, "", ERR_X_NO_VIDEO)
        with mock.patch.object(vd, "_render_page") as render, self.assertRaises(DownloadError):
            download_video("https://x.com/vercel/status/1744841706885849319", out_dir=self.tmp.name,
                           log=lambda _: None)
        render.assert_not_called()
        self.mocks["find_chrome"].assert_not_called()


class TestErrorCodesAndConfig(unittest.TestCase):
    def test_classify_error_codes(self):
        cases = [
            (ERR_DOUYIN, "douyin", ErrorCode.DOWNLOAD_COOKIES_REQUIRED),
            (ERR_XHS, "xiaohongshu", ErrorCode.DOWNLOAD_XHS_EXPIRED),
            (ERR_X_NO_VIDEO, "x", ErrorCode.DOWNLOAD_NO_VIDEO),
            (ERR_YT_FORMATS, "youtube", ErrorCode.DOWNLOAD_NO_FORMATS),
            (ERR_UNSUPPORTED, "douyin", ErrorCode.DOWNLOAD_UNSUPPORTED),
            (ERR_SIGN_IN, "youtube", ErrorCode.DOWNLOAD_LOGIN_REQUIRED),
            (ERR_403, "other", ErrorCode.DOWNLOAD_FORBIDDEN),
            (ERR_404, "other", ErrorCode.DOWNLOAD_GONE),
            (ERR_TIMEOUT, "x", ErrorCode.DOWNLOAD_TIMEOUT),
            ("something odd", "other", ErrorCode.DOWNLOAD_FAILED),
        ]
        for output, platform, expected_code in cases:
            with self.subTest(code=expected_code):
                self.assertEqual(classify_error_code(output, platform), expected_code)

    def test_download_error_code_defaults_and_override(self):
        inferred = DownloadError("douyin", vd.REASON_DOUYIN_COOKIES, "hint", "detail")
        self.assertEqual(inferred.code, ErrorCode.DOWNLOAD_COOKIES_REQUIRED)
        fallback = DownloadError("other", "custom reason", "hint")
        self.assertEqual(fallback.code, ErrorCode.DOWNLOAD_FAILED)
        explicit = DownloadError("other", "custom reason", "hint", code=ErrorCode.JOB_CANCELLED)
        self.assertEqual(explicit.code, ErrorCode.JOB_CANCELLED)

    def test_url_validation_error_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as invalid_ctx:
                download_video("这里根本没有链接", out_dir=tmp, log=lambda _: None)
            self.assertEqual(invalid_ctx.exception.code, ErrorCode.INVALID_URL)

            with self.assertRaises(ValueError) as unsafe_ctx:
                download_video("http://127.0.0.1:8765/video.mp4", out_dir=tmp, log=lambda _: None)
            self.assertEqual(unsafe_ctx.exception.code, ErrorCode.UNSAFE_URL)

    def test_download_video_propagates_error_code_and_timeout_config(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"VCA_DOWNLOAD_TIMEOUT": "123", "VCA_COOKIES_BROWSER": ""}), \
                mock.patch.object(vd, "_yt_dlp_command", return_value=["yt-dlp"]), \
                mock.patch.object(vd, "_run", return_value=(1, {}, "", ERR_403)) as run:
            with self.assertRaises(DownloadError) as ctx:
                download_video("https://x.com/a/status/1", out_dir=tmp, log=lambda _: None)
        self.assertEqual(ctx.exception.code, ErrorCode.DOWNLOAD_FORBIDDEN)
        remaining = run.call_args.args[1]
        self.assertGreater(remaining, 110)
        self.assertLessEqual(remaining, 123)


class TestCancellation(unittest.TestCase):
    def test_pre_cancelled_download_skips_runner(self):
        token = CancelToken()
        token.cancel()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(vd, "_run") as run:
            with self.assertRaises(DownloadError) as ctx:
                download_video("https://x.com/a/status/1", out_dir=tmp, log=lambda _: None, cancel=token)
        run.assert_not_called()
        self.assertEqual(ctx.exception.code, ErrorCode.JOB_CANCELLED)
        self.assertEqual(ctx.exception.platform, "x")

    def test_run_cancel_kills_process_and_distinguishes_from_timeout(self):
        token = CancelToken()
        cmd = [sys.executable, "-I", "-c", "import time; print('started', flush=True); time.sleep(30)"]
        started = time.monotonic()
        timer = threading.Timer(0.15, token.cancel)
        timer.start()
        self.addCleanup(timer.cancel)
        with self.assertRaises(DownloadError) as ctx:
            vd._run(cmd, 30, lambda _: None, cancel=token)
        elapsed = time.monotonic() - started
        self.assertEqual(ctx.exception.code, ErrorCode.JOB_CANCELLED)
        self.assertLess(elapsed, 5.0)

    def test_render_page_cancel_kills_process(self):
        token = CancelToken()
        with tempfile.TemporaryDirectory() as tmp:
            fake_chrome = Path(tmp) / "fake-chrome"
            fake_chrome.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
            fake_chrome.chmod(0o755)
            started = time.monotonic()
            timer = threading.Timer(0.15, token.cancel)
            timer.start()
            self.addCleanup(timer.cancel)
            with self.assertRaises(DownloadError) as ctx:
                vd._render_page(str(fake_chrome), "https://www.douyin.com/video/1", 30, cancel=token)
        self.assertEqual(ctx.exception.code, ErrorCode.JOB_CANCELLED)
        self.assertLess(time.monotonic() - started, 5.0)

    def test_fetch_pre_cancelled_leaves_no_part_file(self):
        token = CancelToken()
        token.cancel()
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "1.mp4")
            with self.assertRaises(DownloadError) as ctx:
                vd._fetch("https://example.com/v.mp4", dest, lambda _: None, time.monotonic() + 30, cancel=token)
            self.assertEqual(ctx.exception.code, ErrorCode.JOB_CANCELLED)
            self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
