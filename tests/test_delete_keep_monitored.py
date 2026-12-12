"""keep_monitored on sonarr_delete_episode_file / radarr_delete_movie_file.

Sonarr/Radarr's "Unmonitor Deleted Episodes/Movies" setting unmonitors on an
API delete, which would stop a replacement from ever being searched for.
"""

import unittest
from unittest.mock import patch

from arrstack_mcp import server


def fake_sonarr(episodes, monitor_result=None):
    calls = []

    def call(path, method="GET", json=None, params=None):
        calls.append((method, path, json))
        if path == "/episode":
            assert params == {"episodeFileId": 10005}
            return episodes
        if path == "/episode/monitor":
            return monitor_result if monitor_result is not None else [{"id": i} for i in json["episodeIds"]]
        return {}

    return call, calls


class SonarrKeepMonitoredTests(unittest.TestCase):
    def test_remonitors_previously_monitored_episodes_after_delete(self):
        call, calls = fake_sonarr([{"id": 1, "monitored": True}, {"id": 2, "monitored": False}])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_delete_episode_file(10005)
        order = [(m, p) for m, p, _ in calls]
        self.assertEqual(order, [("GET", "/episode"), ("DELETE", "/episodefile/10005"), ("PUT", "/episode/monitor")])
        self.assertEqual(calls[-1][2], {"episodeIds": [1], "monitored": True})
        self.assertIn("Kept it monitored", out)

    def test_unmonitored_episode_is_not_turned_on(self):
        call, calls = fake_sonarr([{"id": 2, "monitored": False}])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_delete_episode_file(10005)
        self.assertFalse(any(p == "/episode/monitor" for _, p, _ in calls))
        self.assertNotIn("Kept it monitored", out)

    def test_keep_monitored_false_skips_lookup_and_says_so(self):
        call, calls = fake_sonarr([{"id": 1, "monitored": True}])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_delete_episode_file(10005, keep_monitored=False)
        self.assertEqual([(m, p) for m, p, _ in calls], [("DELETE", "/episodefile/10005")])
        self.assertIn("keep_monitored=False", out)

    def test_remonitor_failure_is_reported_with_fix(self):
        call, _ = fake_sonarr([{"id": 1, "monitored": True}], monitor_result="sonarr HTTP 500")
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_delete_episode_file(10005)
        self.assertIn("✅ Deleted", out)
        self.assertIn('sonarr_set_episode_monitoring(monitored=True, episode_ids="1")', out)


def fake_radarr(monitored=True, editor_result=None):
    calls = []

    def call(path, method="GET", json=None, params=None, timeout=30):
        calls.append((method, path, json))
        if path == "/movie/495":
            return {"id": 495, "title": "Klaus", "monitored": monitored, "movieFile": {"id": 651}}
        if path == "/movie/editor":
            return editor_result if editor_result is not None else [{"id": 495}]
        return {}

    return call, calls


class RadarrKeepMonitoredTests(unittest.TestCase):
    def test_remonitors_after_delete(self):
        call, calls = fake_radarr()
        with patch("arrstack_mcp.server._radarr", side_effect=call):
            out = server.radarr_delete_movie_file(495)
        order = [(m, p) for m, p, _ in calls]
        self.assertEqual(order, [("GET", "/movie/495"), ("DELETE", "/moviefile/651"), ("PUT", "/movie/editor")])
        self.assertEqual(calls[-1][2], {"movieIds": [495], "monitored": True})
        self.assertIn("Kept it monitored", out)

    def test_unmonitored_movie_stays_unmonitored(self):
        call, calls = fake_radarr(monitored=False)
        with patch("arrstack_mcp.server._radarr", side_effect=call):
            server.radarr_delete_movie_file(495)
        self.assertFalse(any(p == "/movie/editor" for _, p, _ in calls))

    def test_keep_monitored_false(self):
        call, calls = fake_radarr()
        with patch("arrstack_mcp.server._radarr", side_effect=call):
            out = server.radarr_delete_movie_file(495, keep_monitored=False)
        self.assertFalse(any(p == "/movie/editor" for _, p, _ in calls))
        self.assertIn("keep_monitored=False", out)

    def test_editor_failure_is_reported(self):
        call, _ = fake_radarr(editor_result="radarr HTTP 500")
        with patch("arrstack_mcp.server._radarr", side_effect=call):
            out = server.radarr_delete_movie_file(495)
        self.assertIn("radarr_update_movie(495, monitored=1)", out)


if __name__ == "__main__":
    unittest.main()
