import base64
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from arrstack_mcp import server

# A minimal but structurally valid bencoded .torrent payload.
TORRENT_BYTES = b"d8:announce15:http://x/announce4:infod6:lengthi1e4:name4:teste e"
MAGNET = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Cool.Release.1080p"


def http_response(content=b"", headers=None, status_code=200, is_redirect=False):
    resp = Mock()
    resp.content = content
    resp.headers = headers or {}
    resp.status_code = status_code
    resp.is_redirect = is_redirect
    resp.raise_for_status.return_value = None
    return resp


def redirect_response(location, status_code=302):
    return http_response(
        headers={"location": location}, status_code=status_code, is_redirect=True
    )


class TorrentDetectionTests(unittest.TestCase):
    def test_looks_like_torrent_accepts_bencoded_dict(self):
        self.assertTrue(server._looks_like_torrent(TORRENT_BYTES))

    def test_looks_like_torrent_rejects_html(self):
        self.assertFalse(server._looks_like_torrent(b"<html>nope</html>"))
        self.assertFalse(server._looks_like_torrent(b""))

    def test_decode_b64_roundtrip(self):
        encoded = base64.b64encode(TORRENT_BYTES).decode()
        self.assertEqual(server._decode_b64_torrent(encoded), TORRENT_BYTES)

    def test_decode_b64_handles_data_uri(self):
        encoded = base64.b64encode(TORRENT_BYTES).decode()
        uri = f"data:application/x-bittorrent;base64,{encoded}"
        self.assertEqual(server._decode_b64_torrent(uri), TORRENT_BYTES)

    def test_decode_b64_rejects_non_torrent(self):
        self.assertIsNone(server._decode_b64_torrent(base64.b64encode(b"hello world").decode()))
        self.assertIsNone(server._decode_b64_torrent("definitely not base64 !!!"))

    def test_magnet_display_name_uses_dn(self):
        self.assertEqual(server._magnet_display_name(MAGNET), "Cool.Release.1080p")

    def test_filename_from_url(self):
        self.assertEqual(
            server._filename_from_url("https://host/dl/My%20Movie.torrent?token=1"),
            "My Movie.torrent",
        )
        self.assertEqual(server._filename_from_url("https://host/dl/123"), "123.torrent")


class AddOptionsTests(unittest.TestCase):
    def test_save_path_disables_auto_tmm(self):
        opts = server._qbt_add_options(save_path="/downloads/tv")
        self.assertEqual(opts["savepath"], "/downloads/tv")
        self.assertEqual(opts["autoTMM"], "false")

    def test_paused_sets_both_version_flags(self):
        opts = server._qbt_add_options(paused=True)
        self.assertEqual(opts["paused"], "true")
        self.assertEqual(opts["stopped"], "true")

    def test_defaults_are_empty(self):
        self.assertEqual(server._qbt_add_options(), {})


class AddSourceDispatchTests(unittest.TestCase):
    @patch("arrstack_mcp.server._qbt")
    def test_qbt_add_magnet_uses_urls_field(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_add(MAGNET, category="tv")

        args, kwargs = qbt.call_args
        self.assertEqual(args[0], "/torrents/add")
        self.assertEqual(kwargs["method"], "POST")
        self.assertEqual(kwargs["data"]["urls"], MAGNET)
        self.assertEqual(kwargs["data"]["category"], "tv")
        self.assertNotIn("files", kwargs)
        self.assertIn("✅", out)
        self.assertIn("Cool.Release.1080p", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_add_base64_uploads_file(self, qbt):
        qbt.return_value = "Ok."
        encoded = base64.b64encode(TORRENT_BYTES).decode()

        out = server.qbt_add(encoded, save_path="/downloads")

        _, kwargs = qbt.call_args
        self.assertIn("files", kwargs)
        name, content, content_type = kwargs["files"]["torrents"]
        self.assertEqual(content, TORRENT_BYTES)
        self.assertEqual(content_type, "application/x-bittorrent")
        self.assertEqual(kwargs["data"]["savepath"], "/downloads")
        self.assertEqual(kwargs["data"]["autoTMM"], "false")
        self.assertIn("✅", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_add_torrent_file_from_local_path(self, qbt):
        qbt.return_value = "Ok."
        with tempfile.NamedTemporaryFile(suffix=".torrent", delete=False) as handle:
            handle.write(TORRENT_BYTES)
            path = handle.name
        try:
            out = server.qbt_add_torrent_file(path, category="movies")
        finally:
            os.unlink(path)

        _, kwargs = qbt.call_args
        name, content, _ = kwargs["files"]["torrents"]
        self.assertEqual(content, TORRENT_BYTES)
        self.assertTrue(name.endswith(".torrent"))
        self.assertEqual(kwargs["data"]["category"], "movies")
        self.assertIn("✅", out)

    @patch("arrstack_mcp.server._qbt")
    @patch("arrstack_mcp.server.httpx.get")
    def test_qbt_add_url_downloads_then_uploads(self, get, qbt):
        get.return_value = http_response(content=TORRENT_BYTES)
        qbt.return_value = "Ok."

        out = server.qbt_add("https://tracker.example/file.torrent")

        get.assert_called_once()
        _, kwargs = qbt.call_args
        self.assertEqual(kwargs["files"]["torrents"][1], TORRENT_BYTES)
        self.assertIn("✅", out)

    @patch("arrstack_mcp.server._qbt")
    @patch("arrstack_mcp.server.httpx.get")
    def test_qbt_add_url_resolving_to_magnet(self, get, qbt):
        get.return_value = http_response(content=b"magnet:?xt=urn:btih:DEADBEEF&dn=Redir")
        qbt.return_value = "Ok."

        out = server.qbt_add("https://tracker.example/redirect")

        _, kwargs = qbt.call_args
        self.assertIn("urls", kwargs["data"])
        self.assertNotIn("files", kwargs)
        self.assertIn("✅", out)

    @patch("arrstack_mcp.server._qbt")
    def test_paused_flag_is_forwarded(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_add(MAGNET, paused=True)

        _, kwargs = qbt.call_args
        self.assertEqual(kwargs["data"]["paused"], "true")
        self.assertEqual(kwargs["data"]["stopped"], "true")
        self.assertIn("stopped", out)


class AddErrorHandlingTests(unittest.TestCase):
    def test_qbt_add_magnet_rejects_non_magnet(self):
        out = server.qbt_add_magnet("https://tracker.example/file.torrent")
        self.assertIn("❌", out)

    def test_qbt_add_torrent_file_rejects_magnet(self):
        out = server.qbt_add_torrent_file(MAGNET)
        self.assertIn("❌", out)

    def test_unrecognized_source(self):
        out = server.qbt_add("definitely not valid !!!")
        self.assertIn("❌", out)
        self.assertIn("Unrecognized", out)

    @patch("arrstack_mcp.server._qbt")
    def test_fails_response_surfaces_error(self, qbt):
        qbt.return_value = "Fails."
        out = server.qbt_add(MAGNET)
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server.httpx.get")
    def test_url_download_failure_is_reported(self, get):
        get.side_effect = server.httpx.RequestError("boom")
        out = server.qbt_add("https://tracker.example/file.torrent")
        self.assertIn("❌", out)
        self.assertIn("download", out.lower())


class QbtTransportTests(unittest.TestCase):
    def setUp(self):
        self.qbt_url = server.QBT_URL
        self.qbt_cookies = server._qbt_cookies

    def tearDown(self):
        server.QBT_URL = self.qbt_url
        server._qbt_cookies = self.qbt_cookies

    @patch("arrstack_mcp.server.httpx.request")
    @patch("arrstack_mcp.server.httpx.post")
    def test_qbt_forwards_files_to_request(self, post, request):
        server.QBT_URL = "http://qbittorrent:8080"
        server._qbt_cookies = None
        login = Mock()
        login.cookies.items.return_value = [("SID", "sid")]
        login.raise_for_status.return_value = None
        post.return_value = login
        result = Mock()
        result.status_code = 200
        result.text = "Ok."
        result.json.side_effect = ValueError("not json")
        result.raise_for_status.return_value = None
        request.return_value = result

        files = {"torrents": ("a.torrent", TORRENT_BYTES, "application/x-bittorrent")}
        out = server._qbt("/torrents/add", method="POST", data={"category": "tv"}, files=files)

        _, kwargs = request.call_args
        self.assertEqual(kwargs["files"], files)
        self.assertEqual(out, "Ok.")


    def _login(self, cookies=(), text="Ok."):
        login = Mock()
        login.cookies.items.return_value = list(cookies)
        login.text = text
        login.raise_for_status.return_value = None
        return login

    def _ok(self, data):
        result = Mock()
        result.status_code = 200
        result.json.return_value = data
        result.raise_for_status.return_value = None
        return result

    @patch("arrstack_mcp.server.httpx.request")
    @patch("arrstack_mcp.server.httpx.post")
    def test_qbt_accepts_port_scoped_sid_cookie(self, post, request):
        # qBittorrent 5.0+ names the session cookie QBT_SID_<port>.
        server.QBT_URL = "http://qbittorrent:8181"
        server._qbt_cookies = None
        post.return_value = self._login([("QBT_SID_8181", "abc123")])
        request.return_value = self._ok([])

        out = server._qbt("/torrents/info")

        _, kwargs = request.call_args
        self.assertEqual(kwargs["cookies"], {"QBT_SID_8181": "abc123"})
        self.assertEqual(out, [])

    @patch("arrstack_mcp.server.httpx.request")
    @patch("arrstack_mcp.server.httpx.post")
    def test_qbt_auth_bypass_login_without_cookie(self, post, request):
        # Whitelisted clients get "Ok." and no cookie; requests work without one.
        server.QBT_URL = "http://qbittorrent:8080"
        server._qbt_cookies = None
        post.return_value = self._login([], text="Ok.")
        request.return_value = self._ok([])

        self.assertEqual(server._qbt("/torrents/info"), [])
        _, kwargs = request.call_args
        self.assertIsNone(kwargs["cookies"])
        server._qbt("/torrents/info")
        self.assertEqual(post.call_count, 1)  # no re-login while the session holds

    @patch("arrstack_mcp.server.httpx.request")
    @patch("arrstack_mcp.server.httpx.post")
    def test_qbt_rejected_login_reports_credentials(self, post, request):
        server.QBT_URL = "http://qbittorrent:8080"
        server._qbt_cookies = None
        post.return_value = self._login([("unrelated", "x")], text="Fails.")

        out = server._qbt("/torrents/info")

        self.assertIn("check QBT_USER and QBT_PASS", out)
        request.assert_not_called()
        self.assertIsNone(server._qbt_cookies)


class MagnetDisplayNameTests(unittest.TestCase):
    def test_falls_back_to_btih_hash(self):
        name = server._magnet_display_name("magnet:?xt=urn:btih:DEADBEEFCAFEBABE0000")
        self.assertIn("DEADBEEFCAFEBABE", name)

    def test_falls_back_to_generic_label(self):
        self.assertEqual(server._magnet_display_name("magnet:?tr=udp://x"), "magnet link")


class DecodeBase64EdgeTests(unittest.TestCase):
    def test_whitespace_and_newlines_are_ignored(self):
        encoded = base64.b64encode(TORRENT_BYTES).decode()
        wrapped = "\n".join(encoded[i : i + 8] for i in range(0, len(encoded), 8))
        self.assertEqual(server._decode_b64_torrent(f"  {wrapped}\n"), TORRENT_BYTES)

    def test_too_short_returns_none(self):
        self.assertIsNone(server._decode_b64_torrent("abc="))


class AddResultNormalizationTests(unittest.TestCase):
    def test_json_add_response_success_and_failure(self):
        # Newer WebUI API versions answer /torrents/add with JSON counts.
        self.assertEqual(server._qbt_add_result({"success_count": 1, "failure_count": 0}), (True, ""))
        self.assertEqual(server._qbt_add_result({"added_torrent_ids": ["abc"]}), (True, ""))
        ok, detail = server._qbt_add_result({"success_count": 0, "failure_count": 1})
        self.assertFalse(ok)
        self.assertIn("rejected", detail)

    def test_ok_is_success(self):
        self.assertEqual(server._qbt_add_result("Ok."), (True, ""))

    def test_ok_is_case_insensitive(self):
        ok, _ = server._qbt_add_result("ok.")
        self.assertTrue(ok)

    def test_fails_is_reported(self):
        ok, detail = server._qbt_add_result("Fails.")
        self.assertFalse(ok)
        self.assertIn("rejected", detail.lower())

    def test_plain_error_text_passes_through(self):
        ok, detail = server._qbt_add_result("qBittorrent is not configured.")
        self.assertFalse(ok)
        self.assertEqual(detail, "qBittorrent is not configured.")

    def test_non_string_result_is_failure(self):
        ok, detail = server._qbt_add_result({"unexpected": True})
        self.assertFalse(ok)

    def test_empty_response_is_friendly(self):
        ok, detail = server._qbt_add_result("")
        self.assertFalse(ok)
        self.assertIn("empty", detail.lower())


class FetchTorrentTests(unittest.TestCase):
    @patch("arrstack_mcp.server.httpx.get")
    def test_uses_content_disposition_filename(self, get):
        get.return_value = http_response(
            content=TORRENT_BYTES,
            headers={"content-disposition": 'attachment; filename="Cool.Release.torrent"'},
        )
        kind, value = server._qbt_fetch_torrent("https://host/dl?id=9")
        self.assertEqual(kind, "file")
        self.assertEqual(value[0], "Cool.Release.torrent")
        self.assertEqual(value[1], TORRENT_BYTES)

    @patch("arrstack_mcp.server.httpx.get")
    def test_appends_torrent_extension_to_disposition_name(self, get):
        get.return_value = http_response(
            content=TORRENT_BYTES,
            headers={"content-disposition": "attachment; filename=release"},
        )
        _, value = server._qbt_fetch_torrent("https://host/dl")
        self.assertTrue(value[0].endswith(".torrent"))

    @patch("arrstack_mcp.server.httpx.get")
    def test_html_body_is_rejected(self, get):
        get.return_value = http_response(content=b"<html>login required</html>")
        kind, message = server._qbt_fetch_torrent("https://host/dl")
        self.assertEqual(kind, "error")
        self.assertIn("valid .torrent", message)

    @patch("arrstack_mcp.server.httpx.get")
    def test_http_status_error_is_reported(self, get):
        resp = http_response()
        error_response = Mock()
        error_response.status_code = 403
        resp.raise_for_status.side_effect = server.httpx.HTTPStatusError(
            "403", request=Mock(), response=error_response
        )
        get.return_value = resp
        kind, message = server._qbt_fetch_torrent("https://host/dl")
        self.assertEqual(kind, "error")
        self.assertIn("download", message.lower())
        self.assertIn("403", message)

    @patch("arrstack_mcp.server.httpx.get")
    def test_redirect_to_magnet_is_captured(self, get):
        magnet = "magnet:?xt=urn:btih:DEADBEEF&dn=Redirected"
        get.return_value = redirect_response(magnet)
        kind, value = server._qbt_fetch_torrent("https://host/dl?token=secret")
        self.assertEqual(kind, "magnet")
        self.assertEqual(value, magnet)

    @patch("arrstack_mcp.server.httpx.get")
    def test_redirect_chain_to_torrent_is_followed(self, get):
        get.side_effect = [
            redirect_response("https://cdn.host/real.torrent"),
            http_response(content=TORRENT_BYTES),
        ]
        kind, value = server._qbt_fetch_torrent("https://host/dl")
        self.assertEqual(kind, "file")
        self.assertEqual(value[1], TORRENT_BYTES)
        self.assertTrue(value[0].endswith(".torrent"))

    @patch("arrstack_mcp.server.httpx.get")
    def test_relative_redirect_is_resolved(self, get):
        get.side_effect = [
            redirect_response("/files/x.torrent"),
            http_response(content=TORRENT_BYTES),
        ]
        server._qbt_fetch_torrent("https://host/dl")
        # Second hop must target the absolute, host-resolved URL.
        second_url = get.call_args_list[1].args[0]
        self.assertEqual(second_url, "https://host/files/x.torrent")

    @patch("arrstack_mcp.server.httpx.get")
    def test_redirect_loop_is_bounded(self, get):
        get.return_value = redirect_response("https://host/again")
        kind, message = server._qbt_fetch_torrent("https://host/dl?token=secret")
        self.assertEqual(kind, "error")
        self.assertIn("redirect", message.lower())
        self.assertNotIn("secret", message)
        self.assertLessEqual(get.call_count, server.MAX_TORRENT_REDIRECTS + 1)


class UrlRedactionTests(unittest.TestCase):
    def test_redact_strips_query_and_userinfo(self):
        redacted = server._redact_url("https://user:pass@tracker.example/dl?apikey=SECRET&passkey=PRIV")
        self.assertIn("tracker.example", redacted)
        for leak in ("SECRET", "PRIV", "apikey", "passkey", "user", "pass", "/dl"):
            self.assertNotIn(leak, redacted)

    def test_redact_strips_path_embedded_passkey(self):
        redacted = server._redact_url("https://tracker.example/rss/download/PASSKEY123/9999.torrent")
        self.assertIn("tracker.example", redacted)
        self.assertNotIn("PASSKEY123", redacted)
        self.assertNotIn("9999", redacted)

    def test_redact_bare_host_has_no_marker(self):
        self.assertEqual(server._redact_url("https://tracker.example"), "tracker.example")

    @patch("arrstack_mcp.server.httpx.get")
    def test_fetch_error_does_not_leak_token(self, get):
        get.return_value = http_response(content=b"<html>denied</html>")
        url = "https://tracker.example/download?apikey=TOPSECRET&passkey=PRIVATE"
        kind, message = server._qbt_fetch_torrent(url)
        self.assertEqual(kind, "error")
        self.assertNotIn("TOPSECRET", message)
        self.assertNotIn("PRIVATE", message)
        self.assertIn("tracker.example", message)

    @patch("arrstack_mcp.server.httpx.get")
    def test_oversized_response_is_refused(self, get):
        big = b"d" + b"0" * 64
        get.return_value = http_response(content=big)
        with patch.object(server, "MAX_TORRENT_BYTES", 16):
            kind, message = server._qbt_fetch_torrent("https://host/x?token=zzz")
        self.assertEqual(kind, "error")
        self.assertIn("too large", message)
        self.assertNotIn("zzz", message)


class DispositionParsingTests(unittest.TestCase):
    def test_quoted_filename_with_trailing_params(self):
        self.assertEqual(
            server._filename_from_disposition('attachment; filename="My File.torrent"; size=123'),
            "My File.torrent",
        )

    def test_rfc5987_filename_star_is_decoded(self):
        self.assertEqual(
            server._filename_from_disposition("attachment; filename*=UTF-8''My%20Release.torrent"),
            "My Release.torrent",
        )

    def test_empty_disposition_returns_blank(self):
        self.assertEqual(server._filename_from_disposition(""), "")


class TrackerlessTorrentTests(unittest.TestCase):
    def test_torrent_without_announce_is_accepted(self):
        trackerless = b"d10:created by3:foo4:infod6:lengthi1e4:name4:teste e"
        self.assertNotIn(b"announce", trackerless)
        self.assertTrue(server._looks_like_torrent(trackerless))

    def test_info_key_beyond_old_window_is_accepted(self):
        padded = b"d13:announce-list" + b"l5:x:000e" * 400 + b"4:infod6:lengthi1e e"
        self.assertGreater(len(padded), 2048)
        self.assertTrue(server._looks_like_torrent(padded))


class ResolveSourceTests(unittest.TestCase):
    def test_magnet_is_detected(self):
        self.assertEqual(server._qbt_resolve_source(f"  {MAGNET}  "), ("magnet", MAGNET))

    def test_existing_non_torrent_file_is_rejected(self):
        with tempfile.NamedTemporaryFile(suffix=".torrent", delete=False) as handle:
            handle.write(b"not a torrent at all")
            path = handle.name
        try:
            kind, message = server._qbt_resolve_source(path)
        finally:
            os.unlink(path)
        self.assertEqual(kind, "error")
        self.assertIn("not a valid", message)

    def test_unreadable_garbage_is_rejected(self):
        kind, message = server._qbt_resolve_source("/no/such/path/file.torrent")
        self.assertEqual(kind, "error")
        self.assertIn("Unrecognized", message)


class TorrentFileSourceVariantTests(unittest.TestCase):
    @patch("arrstack_mcp.server._qbt")
    def test_accepts_base64_content(self, qbt):
        qbt.return_value = "Ok."
        encoded = base64.b64encode(TORRENT_BYTES).decode()

        out = server.qbt_add_torrent_file(encoded)

        _, kwargs = qbt.call_args
        self.assertEqual(kwargs["files"]["torrents"][1], TORRENT_BYTES)
        self.assertIn("✅", out)

    @patch("arrstack_mcp.server._qbt")
    @patch("arrstack_mcp.server.httpx.get")
    def test_accepts_http_url(self, get, qbt):
        get.return_value = http_response(content=TORRENT_BYTES)
        qbt.return_value = "Ok."

        out = server.qbt_add_torrent_file("https://tracker.example/file.torrent")

        get.assert_called_once()
        _, kwargs = qbt.call_args
        self.assertEqual(kwargs["files"]["torrents"][1], TORRENT_BYTES)
        self.assertIn("✅", out)


class SuccessMessageTests(unittest.TestCase):
    @patch("arrstack_mcp.server._qbt")
    def test_category_appears_in_message(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_add(MAGNET, category="movies")
        self.assertIn("→ movies", out)

    @patch("arrstack_mcp.server._qbt")
    def test_add_magnet_reports_category_and_stopped(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_add_magnet(MAGNET, category="tv", paused=True)
        self.assertIn("→ tv", out)
        self.assertIn("stopped", out)
        self.assertIn("Cool.Release.1080p", out)

    @patch("arrstack_mcp.server._qbt")
    def test_not_configured_message_surfaces(self, qbt):
        qbt.return_value = "qBittorrent is not configured. Set QBT_URL and QBT_PASS."
        out = server.qbt_add(MAGNET)
        self.assertIn("❌", out)
        self.assertIn("not configured", out)


class ExtendedQBittorrentToolsTests(unittest.TestCase):
    @patch("arrstack_mcp.server._qbt")
    def test_qbt_set_category_success(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_set_category("abc123hash", "movies")
        qbt.assert_called_once_with(
            "/torrents/setCategory",
            method="POST",
            data={"hashes": "abc123hash", "category": "movies"},
        )
        self.assertIn("✅", out)
        self.assertIn("movies", out)
        self.assertIn("abc123hash", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_set_category_clear(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_set_category("abc123hash", "")
        self.assertIn("✅", out)
        self.assertIn("(none)", out)

    def test_qbt_set_category_empty_hash(self):
        out = server.qbt_set_category("", "movies")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_set_category_failure(self, qbt):
        qbt.return_value = "HTTP 404: Not found"
        out = server.qbt_set_category("abc123hash", "movies")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_list_categories(self, qbt):
        qbt.return_value = {
            "tv": {"savePath": "/data/tv"},
            "movies": {"savePath": "/data/movies"},
        }
        out = server.qbt_list_categories()
        self.assertIn("• movies → /data/movies", out)
        self.assertIn("• tv → /data/tv", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_list_categories_empty(self, qbt):
        qbt.return_value = {}
        out = server.qbt_list_categories()
        self.assertEqual(out, "No categories configured in qBittorrent.")

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_list_categories_error(self, qbt):
        qbt.return_value = "Connection error"
        out = server.qbt_list_categories()
        self.assertEqual(out, "Connection error")

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_create_category_with_path(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_create_category("anime", "/data/anime")
        qbt.assert_called_once_with(
            "/torrents/createCategory",
            method="POST",
            data={"category": "anime", "savePath": "/data/anime"},
        )
        self.assertIn("✅", out)
        self.assertIn("anime", out)
        self.assertIn("/data/anime", out)

    def test_qbt_create_category_empty_name(self):
        out = server.qbt_create_category("  ")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_create_category_failure(self, qbt):
        qbt.return_value = "HTTP 409: Conflict"
        out = server.qbt_create_category("anime")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_torrent_files_success(self, qbt):
        qbt.return_value = [
            {"index": 0, "name": "sample.mkv", "size": 104857600, "progress": 1.0, "priority": 1},
            {"index": 1, "name": "movie.mkv", "size": 2147483648, "progress": 0.5, "priority": 7},
        ]
        out = server.qbt_torrent_files("abc123hash")
        qbt.assert_called_once_with("/torrents/files", params={"hash": "abc123hash"})
        self.assertIn("[0] sample.mkv — 100.0 MB (100.0%) [prio: 1]", out)
        self.assertIn("[1] movie.mkv — 2.0 GB (50.0%) [prio: 7]", out)

    def test_qbt_torrent_files_empty_hash(self):
        out = server.qbt_torrent_files("")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_torrent_files_empty_list(self, qbt):
        qbt.return_value = []
        out = server.qbt_torrent_files("abc123hash")
        self.assertIn("No files found", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_torrent_trackers_success(self, qbt):
        qbt.return_value = [
            {"url": "udp://tracker1:1337", "status": 2, "num_seeds": 42, "num_peers": 10, "msg": ""},
            {"url": "https://tracker2:443", "status": 4, "num_seeds": 0, "num_peers": 0, "msg": "Connection timed out"},
        ]
        out = server.qbt_torrent_trackers("abc123hash")
        self.assertIn("✅ udp://tracker1:1337 [Working] — Seeds: 42, Peers: 10", out)
        self.assertIn("❌ https://tracker2:443 [Not working] — Seeds: 0, Peers: 0 — Connection timed out", out)

    def test_qbt_torrent_trackers_empty_hash(self):
        out = server.qbt_torrent_trackers("")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_recheck_success(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_recheck("abc123hash")
        qbt.assert_called_once_with("/torrents/recheck", method="POST", data={"hashes": "abc123hash"})
        self.assertIn("🔄", out)
        self.assertIn("abc123hash", out)

    def test_qbt_recheck_empty_hash(self):
        out = server.qbt_recheck("")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_reannounce_success(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_reannounce("abc123hash")
        qbt.assert_called_once_with("/torrents/reannounce", method="POST", data={"hashes": "abc123hash"})
        self.assertIn("📡", out)
        self.assertIn("abc123hash", out)

    def test_qbt_reannounce_empty_hash(self):
        out = server.qbt_reannounce("")
        self.assertIn("❌", out)

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_list_tags_success(self, qbt):
        qbt.return_value = ["tag1", "tag2"]
        out = server.qbt_list_tags()
        self.assertEqual(out, "Tags: tag1, tag2")

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_list_tags_empty(self, qbt):
        qbt.return_value = []
        out = server.qbt_list_tags()
        self.assertEqual(out, "No tags configured in qBittorrent.")

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_add_tags_success(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_add_tags("hash1|hash2", "hd,remux")
        qbt.assert_called_once_with(
            "/torrents/addTags",
            method="POST",
            data={"hashes": "hash1|hash2", "tags": "hd,remux"},
        )
        self.assertIn("🏷️", out)
        self.assertIn("hd,remux", out)

    def test_qbt_add_tags_validation(self):
        self.assertIn("❌", server.qbt_add_tags("", "tag1"))
        self.assertIn("❌", server.qbt_add_tags("hash1", ""))

    @patch("arrstack_mcp.server._qbt")
    def test_qbt_remove_tags_success(self, qbt):
        qbt.return_value = "Ok."
        out = server.qbt_remove_tags("hash1", "hd")
        qbt.assert_called_once_with(
            "/torrents/removeTags",
            method="POST",
            data={"hashes": "hash1", "tags": "hd"},
        )
        self.assertIn("🏷️", out)
        self.assertIn("hd", out)

    def test_qbt_remove_tags_validation(self):
        self.assertIn("❌", server.qbt_remove_tags("", "tag1"))
        self.assertIn("❌", server.qbt_remove_tags("hash1", ""))


class FmtTsTests(unittest.TestCase):
    def test_valid_epoch_formats_rfc3339_utc(self):
        self.assertEqual(server._fmt_ts(1700000000), "2023-11-14T22:13:20Z")

    def test_zero_and_negative_return_na(self):
        self.assertEqual(server._fmt_ts(0), "N/A")
        self.assertEqual(server._fmt_ts(-1), "N/A")

    def test_none_bool_and_non_numeric_return_na(self):
        self.assertEqual(server._fmt_ts(None), "N/A")
        self.assertEqual(server._fmt_ts(True), "N/A")
        self.assertEqual(server._fmt_ts(False), "N/A")
        self.assertEqual(server._fmt_ts("1700000000"), "N/A")

    def test_overflow_and_nan_return_na(self):
        self.assertEqual(server._fmt_ts(10**20), "N/A")
        self.assertEqual(server._fmt_ts(float("nan")), "N/A")
        self.assertEqual(server._fmt_ts(float("inf")), "N/A")


class QbtListTorrentsTests(unittest.TestCase):
    @staticmethod
    def _sample_torrent(i=1, category="pirn", added_on=1700000000, completion_on=1700003600, progress=1.0, state="stalledUP"):
        return {
            "hash": f"{i:040x}",
            "name": f"Release.{i}",
            "category": category,
            "progress": progress,
            "state": state,
            "size": 2_000_000_000,
            "dlspeed": 0,
            "upspeed": 0,
            "added_on": added_on,
            "completion_on": completion_on,
        }

    @patch("arrstack_mcp.server._qbt")
    def test_forwards_category_tag_sort_reverse(self, qbt):
        qbt.return_value = [self._sample_torrent()]
        server.qbt_list_torrents(
            filter="completed",
            category=" pirn ",
            tag=" hd ",
            sort="completion_on",
            reverse=True,
            limit=10,
        )
        qbt.assert_called_once_with(
            "/torrents/info",
            params={
                "filter": "completed",
                "category": "pirn",
                "tag": "hd",
                "sort": "completion_on",
                "reverse": "true",
            },
        )

    @patch("arrstack_mcp.server._qbt")
    def test_omits_empty_or_whitespace_category_and_tag(self, qbt):
        qbt.return_value = []
        out = server.qbt_list_torrents(category="   ", tag="")
        qbt.assert_called_once_with("/torrents/info", params={"filter": "all"})
        self.assertEqual(out, "No torrents.")

    @patch("arrstack_mcp.server._qbt")
    def test_encodes_special_chars_via_params(self, qbt):
        qbt.return_value = []
        server.qbt_list_torrents(category="Sci-Fi / 4K café")
        _, kwargs = qbt.call_args
        self.assertEqual(kwargs["params"]["category"], "Sci-Fi / 4K café")

    @patch("arrstack_mcp.server._qbt")
    def test_filter_validation_rejects_invalid_and_guides_user(self, qbt):
        out_cat = server.qbt_list_torrents(filter="category:pirn")
        self.assertIn("❌", out_cat)
        self.assertIn('category="pirn"', out_cat)

        out_paused = server.qbt_list_torrents(filter="paused")
        self.assertIn("❌", out_paused)
        self.assertIn("stopped", out_paused)

        out_typo = server.qbt_list_torrents(filter="downloadng")
        self.assertIn("❌", out_typo)
        self.assertIn("downloading", out_typo)

        qbt.assert_not_called()

    @patch("arrstack_mcp.server._qbt")
    def test_filter_stopped_is_accepted(self, qbt):
        qbt.return_value = []
        server.qbt_list_torrents(filter="stopped")
        qbt.assert_called_once_with("/torrents/info", params={"filter": "stopped"})

    @patch("arrstack_mcp.server._qbt")
    def test_sort_aliases_and_invalid_sort(self, qbt):
        qbt.return_value = []
        server.qbt_list_torrents(sort="completion_date")
        self.assertEqual(qbt.call_args.kwargs["params"]["sort"], "completion_on")

        server.qbt_list_torrents(sort="addition_date")
        self.assertEqual(qbt.call_args.kwargs["params"]["sort"], "added_on")

        calls_before = qbt.call_count
        out = server.qbt_list_torrents(sort="not_a_field")
        self.assertIn("❌", out)
        self.assertEqual(qbt.call_count, calls_before)

    @patch("arrstack_mcp.server._qbt")
    def test_limit_default_50_slicing_and_zero_all(self, qbt):
        qbt.return_value = [self._sample_torrent(i) for i in range(55)]
        out_default = server.qbt_list_torrents()
        self.assertEqual(out_default.count("• ["), 50)
        self.assertIn("… showing 50 of 55 torrents", out_default)

        out_two = server.qbt_list_torrents(limit=2)
        self.assertEqual(out_two.count("• ["), 2)
        self.assertIn("… showing 2 of 55 torrents", out_two)

        out_all = server.qbt_list_torrents(limit=0)
        self.assertEqual(out_all.count("• ["), 55)
        self.assertNotIn("showing ", out_all)

    def test_limit_rejects_negative_bool_and_non_int(self):
        self.assertIn("❌", server.qbt_list_torrents(limit=-1))
        self.assertIn("❌", server.qbt_list_torrents(limit=True))
        self.assertIn("❌", server.qbt_list_torrents(limit="10"))

    @patch("arrstack_mcp.server._qbt")
    def test_output_includes_category_added_and_omits_incomplete_completed(self, qbt):
        qbt.return_value = [
            self._sample_torrent(1, category="pirn", added_on=1700000000, completion_on=1700003600),
            self._sample_torrent(2, category="", added_on=1700000000, completion_on=-1, progress=0.4, state="downloading"),
        ]
        out = server.qbt_list_torrents()
        lines = out.splitlines()
        self.assertIn("[pirn]", lines[0])
        self.assertIn("added: 2023-11-14T22:13:20Z, completed: 2023-11-14T23:13:20Z", lines[0])
        self.assertIn("[uncategorized]", lines[1])
        self.assertIn("added: 2023-11-14T22:13:20Z)", lines[1])
        self.assertNotIn("completed:", lines[1])

    @patch("arrstack_mcp.server._qbt")
    def test_returns_error_string_from_qbt(self, qbt):
        qbt.return_value = "qBittorrent request error: boom"
        self.assertEqual(server.qbt_list_torrents(), "qBittorrent request error: boom")

    @patch("arrstack_mcp.server._qbt")
    def test_handles_non_list_response(self, qbt):
        qbt.return_value = {"unexpected": True}
        self.assertIn("❌", server.qbt_list_torrents())


class QbtTorrentDetailsTests(unittest.TestCase):
    def test_empty_hash_rejected(self):
        self.assertIn("❌", server.qbt_torrent_details("   "))

    @patch("arrstack_mcp.server._qbt")
    def test_strips_hash_and_fetches_category_when_missing_from_properties(self, qbt):
        qbt.side_effect = [
            {
                "save_path": "/data/pirn",
                "total_size": 1_000_000_000,
                "total_downloaded": 500_000_000,
                "total_uploaded": 0,
                "share_ratio": 0.0,
                "seeds": 3,
                "peers": 5,
                "addition_date": 1700000000,
                "completion_date": -1,
                "comment": "test",
            },
            [{"hash": "abc123", "category": "pirn"}],
        ]
        out = server.qbt_torrent_details("  abc123  ")
        self.assertEqual(qbt.call_args_list[0].kwargs["params"], {"hash": "abc123"})
        self.assertEqual(qbt.call_args_list[1].args[0], "/torrents/info")
        self.assertEqual(qbt.call_args_list[1].kwargs["params"], {"hashes": "abc123"})
        self.assertIn("Category: pirn", out)
        self.assertIn("Added on: 2023-11-14T22:13:20Z", out)
        self.assertIn("Completed on: N/A", out)

    @patch("arrstack_mcp.server._qbt")
    def test_uses_category_from_properties_without_extra_call(self, qbt):
        qbt.return_value = {
            "category": "radarr",
            "save_path": "/data/movies",
            "total_size": 1_000_000_000,
            "total_downloaded": 1_000_000_000,
            "total_uploaded": 1_000_000_000,
            "share_ratio": 1.0,
            "seeds": 10,
            "peers": 1,
            "addition_date": 1700000000,
            "completion_date": 1700003600,
        }
        out = server.qbt_torrent_details("abc123")
        qbt.assert_called_once()
        self.assertIn("Category: radarr", out)
        self.assertIn("Completed on: 2023-11-14T23:13:20Z", out)

    @patch("arrstack_mcp.server._qbt")
    def test_degrades_gracefully_when_info_empty_or_error(self, qbt):
        props = {
            "save_path": "/data",
            "total_size": 0,
            "total_downloaded": 0,
            "total_uploaded": 0,
            "share_ratio": 0.0,
            "seeds": 0,
            "peers": 0,
            "addition_date": 0,
            "completion_date": -1,
        }
        for info_result in ([], "qBittorrent request error: timeout", [None]):
            qbt.side_effect = [props, info_result]
            out = server.qbt_torrent_details("abc123")
            self.assertIn("Category: N/A", out)
            self.assertIn("Added on: N/A", out)
            self.assertIn("Completed on: N/A", out)

    @patch("arrstack_mcp.server._qbt")
    def test_returns_error_string_from_properties(self, qbt):
        qbt.return_value = "qBittorrent request failed: HTTP 404 — Not found"
        out = server.qbt_torrent_details("deadbeef")
        self.assertIn("HTTP 404", out)


if __name__ == "__main__":
    unittest.main()
