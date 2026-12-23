"""Tests for Kapowarr (comics) and Kaizoku (manga) helpers and tools."""

import json
import unittest
from unittest.mock import Mock, patch

import httpx

from arrstack_mcp import config, discover, doctor, server


def response(payload, status=200):
    result = Mock()
    result.status_code = status
    result.text = ""
    result.json.return_value = payload
    result.raise_for_status.return_value = None
    return result


def http_error(status, payload, text=""):
    request = httpx.Request("GET", "http://svc/")
    if text:
        response = httpx.Response(status, text=text, request=request)
    else:
        response = httpx.Response(status, json=payload, request=request)
    err = httpx.HTTPStatusError("error", request=request, response=response)
    return err


def kap(result, error=None):
    return {"error": error, "result": result}


def trpc(data):
    return {"result": {"data": {"json": data}}}


class ConfigTests(unittest.TestCase):
    def test_services_registered(self):
        kapowarr = config.SERVICES["kapowarr"]
        kaizoku = config.SERVICES["kaizoku"]
        self.assertEqual(kapowarr.default_port, 5656)
        self.assertEqual(kapowarr.prefix, "kapowarr_")
        envs = {setting.env for setting in config.ALL_SETTINGS}
        self.assertIn("KAPOWARR_URL", envs)
        self.assertIn("KAPOWARR_API_KEY", config.SECRET_ENVS)
        self.assertEqual(kaizoku.default_port, 3000)
        self.assertEqual(kaizoku.prefix, "kaizoku_")
        self.assertIn("KAIZOKU_URL", envs)

    def test_destructive_tools_registered(self):
        for name in ("kapowarr_delete_volume", "kapowarr_delete_queue_item", "kaizoku_remove_manga"):
            self.assertIn(name, server.DESTRUCTIVE_TOOLS)


class KapowarrHelperTests(unittest.TestCase):
    def setUp(self):
        self.saved = (server.KAPOWARR_URL, server.KAPOWARR_API_KEY)
        server.KAPOWARR_URL = "http://kapowarr:5656"
        server.KAPOWARR_API_KEY = "secret-key"

    def tearDown(self):
        server.KAPOWARR_URL, server.KAPOWARR_API_KEY = self.saved

    def test_missing_config(self):
        server.KAPOWARR_URL = ""
        self.assertIn("not configured", server.kapowarr_health())
        server.KAPOWARR_URL = "http://kapowarr:5656"
        server.KAPOWARR_API_KEY = ""
        self.assertIn("KAPOWARR_API_KEY", server.kapowarr_health())

    @patch("arrstack_mcp.server.httpx.request")
    def test_api_key_is_query_param_and_result_unwrapped(self, request):
        request.return_value = response(kap({"version": "1.2.3", "python_version": "3.12", "database_version": 5}))
        with patch.object(server.logger, "info") as log:
            result = server.kapowarr_health()
        self.assertIn("1.2.3", result)
        args, kwargs = request.call_args_list[0]
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], "http://kapowarr:5656/api/system/about")
        self.assertEqual(kwargs["params"]["api_key"], "secret-key")
        self.assertNotIn("headers", kwargs)
        self.assertNotIn("secret-key", str(log.call_args_list))

    @patch("arrstack_mcp.server.httpx.request")
    def test_error_envelope_is_reported(self, request):
        request.return_value = response(kap({}, "VolumeNotFound"))
        self.assertEqual(server.kapowarr_stats(), "Kapowarr error: VolumeNotFound")

    @patch("arrstack_mcp.server.httpx.request")
    def test_401_has_friendly_message(self, request):
        request.side_effect = http_error(401, kap({}, "ApiKeyInvalid"))
        result = server.kapowarr_health()
        self.assertIn("HTTP 401", result)
        self.assertIn("API key rejected", result)
        self.assertNotIn("secret-key", result)

    @patch("arrstack_mcp.server.httpx.request")
    def test_list_volumes_passes_filters(self, request):
        request.return_value = response(kap([{
            "id": 4, "title": "Saga", "year": 2012, "publisher": "Image",
            "issues_downloaded": 3, "issue_count": 5, "total_size": 2_000_000_000,
            "monitored": True,
        }]))
        result = server.kapowarr_list_volumes(query="saga", sort="TITLE", filter="MONITORED")
        self.assertIn("[4] Saga (2012) — Image: 3/5 issues, 2.00 GB", result)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["params"]["query"], "saga")
        self.assertEqual(kwargs["params"]["sort"], "TITLE")
        self.assertEqual(kwargs["params"]["filter"], "MONITORED")
        self.assertEqual(kwargs["params"]["api_key"], "secret-key")

    @patch("arrstack_mcp.server.httpx.request")
    def test_search_volumes_formats_results(self, request):
        request.return_value = response(kap([{
            "comicvine_id": 4050, "title": "Saga", "year": 2012, "publisher": "Image",
            "volume_number": 1, "issue_count": 54, "already_added": 4,
        }]))
        result = server.kapowarr_search_volumes("saga")
        self.assertIn("comicvine_id: 4050", result)
        self.assertIn("already in library: volume_id 4", result)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["params"]["query"], "saga")

    @patch("arrstack_mcp.server.httpx.request")
    def test_add_volume_payload(self, request):
        request.return_value = response(kap({"id": 7, "title": "Saga", "volume_number": 1, "issue_count": 54}))
        result = server.kapowarr_add_volume(4050, 1)
        self.assertIn("[7] Saga", result)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {
            "comicvine_id": 4050,
            "root_folder_id": 1,
            "monitor": True,
            "monitoring_scheme": "all",
            "monitor_new_issues": True,
            "auto_search": True,
        })
        self.assertEqual(kwargs["params"]["api_key"], "secret-key")

    def test_add_volume_rejects_bad_ids(self):
        self.assertIn("Invalid", server.kapowarr_add_volume(0, 1))
        self.assertIn("Invalid", server.kapowarr_add_volume(1, 0))

    @patch("arrstack_mcp.server.httpx.request")
    def test_manual_search_volume_and_issue_paths(self, request):
        request.return_value = response(kap([]))
        self.assertEqual(server.kapowarr_manual_search(4), "No search results found.")
        self.assertTrue(request.call_args[0][1].endswith("/api/volumes/4/manualsearch"))
        server.kapowarr_manual_search(4, issue_id=9)
        self.assertTrue(request.call_args[0][1].endswith("/api/issues/9/manualsearch"))

    @patch("arrstack_mcp.server.httpx.request")
    def test_download_posts_expected_body(self, request):
        request.return_value = response(kap({"id": 1}))
        server.kapowarr_download(4, "https://example.test/cbz", 2, force_match=True, issue_id=9)
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertTrue(args[1].endswith("/api/issues/9/download"))
        self.assertEqual(kwargs["json"], {
            "link": "https://example.test/cbz",
            "indexer_id": 2,
            "force_match": True,
        })

    @patch("arrstack_mcp.server.httpx.request")
    def test_delete_volume_sends_delete_folder_flag(self, request):
        request.return_value = response(kap({}))
        server.kapowarr_delete_volume(4)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["params"]["delete_folder"], "false")
        server.kapowarr_delete_volume(4, delete_folder=True)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["params"]["delete_folder"], "true")

    @patch("arrstack_mcp.server.httpx.request")
    def test_delete_queue_item_sends_blocklist_body(self, request):
        request.return_value = response(kap({}))
        result = server.kapowarr_delete_queue_item(12, blocklist=True)
        self.assertIn("blocklisted", result)
        args, kwargs = request.call_args
        self.assertEqual(args[0], "DELETE")
        self.assertTrue(args[1].endswith("/api/activity/queue/12"))
        self.assertEqual(kwargs["json"], {"blocklist": True})

    @patch("arrstack_mcp.server.httpx.request")
    def test_run_task_payload(self, request):
        request.return_value = response(kap({"id": 3}))
        result = server.kapowarr_run_task("auto_search_issue", volume_id=4, issue_id=9)
        self.assertIn("task_id: 3", result)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {"cmd": "auto_search_issue", "volume_id": 4, "issue_id": 9})

    @patch("arrstack_mcp.server.httpx.request")
    def test_tasks_lists_queue_and_schedule(self, request):
        request.side_effect = [
            response(kap([{"id": 1, "action": "auto_search", "display_title": "Auto Search",
                           "running": True, "message": "Searching", "volume_id": 4}])),
            response(kap([{"task_name": "update_all", "display_name": "Update All",
                           "schedule": "0 0 * * *", "next_run": "2026-01-01T00:00:00"}])),
        ]
        result = server.kapowarr_tasks()
        self.assertIn("[task_id: 1] Auto Search (running) — Searching", result)
        self.assertIn("Update All — schedule 0 0 * * *, next 2026-01-01", result)


class KaizokuHelperTests(unittest.TestCase):
    def setUp(self):
        self.saved = server.KAIZOKU_URL
        server.KAIZOKU_URL = "http://kaizoku:3000"

    def tearDown(self):
        server.KAIZOKU_URL = self.saved

    def test_missing_config(self):
        server.KAIZOKU_URL = ""
        self.assertIn("not configured", server.kaizoku_activity())

    @patch("arrstack_mcp.server.httpx.request")
    def test_query_unwraps_superjson_and_encodes_input(self, request):
        request.return_value = response(trpc([{"id": 1, "title": "Berserk", "source": "mangasee", "interval": "0 0 * * *", "chapters": []}]))
        result = server.kaizoku_list_manga()
        self.assertIn("[1] Berserk", result)
        args, kwargs = request.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], "http://kaizoku:3000/api/trpc/manga.query")
        self.assertIsNone(kwargs["params"])

        request.return_value = response(trpc([{"title": "Berserk", "status": "RELEASING"}]))
        server.kaizoku_search_manga("berserk", "mangasee")
        _, kwargs = request.call_args
        self.assertEqual(json.loads(kwargs["params"]["input"]), {"json": {"keyword": "berserk", "source": "mangasee"}})

    @patch("arrstack_mcp.server.httpx.request")
    def test_mutation_posts_superjson_body(self, request):
        request.return_value = response(trpc({"id": 5, "title": "Berserk"}))
        result = server.kaizoku_add_manga("mangasee", "Berserk")
        self.assertIn("manga_id: 5", result)
        self.assertIn("0 0 * * *", result)
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "http://kaizoku:3000/api/trpc/manga.add")
        self.assertEqual(kwargs["json"], {
            "json": {"source": "mangasee", "title": "Berserk", "interval": "0 0 * * *"}
        })

    @patch("arrstack_mcp.server.httpx.request")
    def test_remove_and_out_of_sync_inputs(self, request):
        request.return_value = response(trpc({}))
        server.kaizoku_remove_manga(5, remove_files=True)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {"json": {"id": 5, "shouldRemoveFiles": True}})

        server.kaizoku_check_out_of_sync()
        args, kwargs = request.call_args
        self.assertTrue(args[1].endswith("/api/trpc/manga.checkOutOfSyncChapters"))
        self.assertEqual(kwargs["json"], {"json": {"id": None}})

        server.kaizoku_fix_out_of_sync(5)
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {"json": {"id": 5}})

    @patch("arrstack_mcp.server.httpx.request")
    def test_update_omits_anilist_id_unless_given(self, request):
        request.return_value = response(trpc({"id": 5}))
        server.kaizoku_update_manga(5, "never")
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {"json": {"id": 5, "interval": "never"}})
        server.kaizoku_update_manga(5, "0 0 * * *", anilist_id="123")
        _, kwargs = request.call_args
        self.assertEqual(kwargs["json"], {"json": {"id": 5, "interval": "0 0 * * *", "anilistId": "123"}})

    @patch("arrstack_mcp.server.httpx.request")
    def test_error_envelope_is_reported(self, request):
        request.return_value = response({"error": {"json": {"message": "Berserk already exists", "code": "CONFLICT"}}})
        self.assertEqual(server.kaizoku_add_manga("s", "Berserk"), "Kaizoku error: Berserk already exists")

    @patch("arrstack_mcp.server.httpx.request")
    def test_http_error_message_is_extracted(self, request):
        request.side_effect = http_error(400, {"error": {"json": {"message": "Invalid interval", "code": "BAD_REQUEST"}}})
        result = server.kaizoku_add_manga("s", "Berserk", "nope")
        self.assertEqual(result, "kaizoku request failed: Invalid interval")


class DoctorAndDiscoverTests(unittest.TestCase):
    @staticmethod
    def _settings(**overrides):
        values = config.load({}).values
        values.update(overrides)
        return values

    def test_kapowarr_probe_ok_and_sends_key(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=kap({"version": "1.3.0"}))

        result = doctor.check_service(
            config.SERVICES["kapowarr"],
            self._settings(KAPOWARR_URL="http://kapowarr:5656", KAPOWARR_API_KEY="k"),
            {"kapowarr"},
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(result.status, doctor.OK, result.detail)
        self.assertEqual(result.version, "1.3.0")
        self.assertEqual(seen[0].url.params["api_key"], "k")

    def test_kapowarr_probe_rejects_bad_key(self):
        def handler(request):
            return httpx.Response(200, json=kap({}, "ApiKeyInvalid"))

        result = doctor.check_service(
            config.SERVICES["kapowarr"],
            self._settings(KAPOWARR_URL="http://kapowarr:5656", KAPOWARR_API_KEY="k"),
            {"kapowarr"},
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(result.status, doctor.ERROR)
        self.assertIn("KAPOWARR_API_KEY", result.detail)

    def test_kaizoku_probe_ok(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=trpc({"active": 0, "queued": 0}))

        result = doctor.check_service(
            config.SERVICES["kaizoku"],
            self._settings(KAIZOKU_URL="http://kaizoku:3000"),
            {"kaizoku"},
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(result.status, doctor.OK, result.detail)
        self.assertEqual(seen[0].url.path, "/api/trpc/manga.activity")
        self.assertIn("no authentication", result.detail)

    def test_kaizoku_probe_rejects_non_trpc(self):
        result = doctor.check_service(
            config.SERVICES["kaizoku"],
            self._settings(KAIZOKU_URL="http://kaizoku:3000"),
            {"kaizoku"},
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"hello": "world"})),
        )
        self.assertEqual(result.status, doctor.ERROR)
        self.assertIn("does not look like Kaizoku", result.detail)

    def test_discover_fingerprints(self):
        def handler(request):
            if request.url.path == "/api/public":
                return httpx.Response(200, json=kap({"authentication_method": 0}))
            if request.url.path == "/api/trpc/manga.activity":
                return httpx.Response(200, json=trpc({"active": 0}))
            return httpx.Response(404)

        found = discover.discover(transport=httpx.MockTransport(handler), network=True)
        self.assertEqual(found["kapowarr"].url, "http://kapowarr:5656")
        self.assertEqual(found["kaizoku"].url, "http://kaizoku:3000")


if __name__ == "__main__":
    unittest.main()
