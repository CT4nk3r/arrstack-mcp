"""Per-episode monitoring: listing, toggling, and surfacing unmonitored gaps."""

import unittest
from unittest.mock import patch

from arrstack_mcp import server

PAST = "2020-01-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"


def ep(eid, season, num, monitored, has_file, aired=PAST):
    return {"id": eid, "seriesId": 7, "seasonNumber": season, "episodeNumber": num, "title": f"Ep{num}",
            "monitored": monitored, "hasFile": has_file, "airDateUtc": aired, "airDate": aired[:10]}


EPISODES = [
    ep(100, 0, 1, False, False),             # special: ignored by warnings
    ep(101, 1, 1, True, True),
    ep(102, 1, 2, False, False),             # the accidental unmonitor
    ep(103, 1, 3, True, False),              # missing but monitored
    ep(104, 2, 1, False, False, FUTURE),     # not aired yet
    ep(105, 1, 4, False, False),             # watched, deleted by cleanup, auto-unmonitored
]
HISTORY = [{"episodeId": 105, "eventType": "downloadFolderImported"},
           {"episodeId": 105, "eventType": "episodeFileDeleted"}]
SERIES = {"id": 7, "title": "Show", "monitored": True, "qualityProfileId": 6, "tags": [],
          "statistics": {}, "seasons": [{"seasonNumber": 0, "monitored": False},
                                        {"seasonNumber": 1, "monitored": True},
                                        {"seasonNumber": 2, "monitored": True}]}


def fake(series=SERIES, episodes=EPISODES):
    calls = []

    def call(path, method="GET", json=None, params=None):
        calls.append((method, path, json))
        if path == "/episode":
            return [dict(e) for e in episodes]
        if path == "/series/7" and method == "GET":
            return {**series, "seasons": [dict(s) for s in series["seasons"]]}
        if path == "/series/7" and method == "PUT":
            return json
        if path == "/episode/monitor":
            return [{"id": i, "seriesId": 7} for i in json["episodeIds"]]
        if path == "/history/series":
            return HISTORY
        if path == "/qualityprofile":
            return []
        if path == "/tag":
            return []
        if path == "/command":
            return {"id": 1}
        return {}

    return call, calls


class ListEpisodesTests(unittest.TestCase):
    def test_lists_state_and_warns_about_unmonitored_missing(self):
        call, _ = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_list_episodes(7)
        self.assertIn("[episodeId: 102] S01E02 Ep2 (2020-01-01) — ⏸️ UNMONITORED, ❌ missing (never downloaded)", out)
        self.assertIn("S01E04 Ep4 (2020-01-01) — ⏸️ UNMONITORED, ❌ missing (file deleted earlier)", out)
        self.assertIn("📅 not aired", out)
        self.assertIn("⚠ 1 aired episode(s) are UNMONITORED inside otherwise monitored seasons", out)
        self.assertIn("ℹ 1 unmonitored episode(s) had their files deleted earlier (S01E04)", out)

    def test_only_cleanup_gaps_give_no_warning(self):
        call, _ = fake(episodes=[ep(105, 1, 4, False, False), ep(101, 1, 1, True, True)])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_search_missing(7)
        self.assertNotIn("⚠", out)
        self.assertIn("usually intentional cleanup", out)

    def test_filters(self):
        call, _ = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            unmon = server.sonarr_list_episodes(7, only="unmonitored")
            missing = server.sonarr_list_episodes(7, season=1, only="missing")
            bad = server.sonarr_list_episodes(7, only="bogus")
        self.assertNotIn("episodeId: 101", unmon)
        self.assertIn("⚠ 1 aired episode(s)", unmon)  # classified against the whole season, not the filter
        self.assertIn("episodeId: 104", unmon)
        self.assertIn("episodeId: 102", missing)
        self.assertIn("episodeId: 103", missing)
        self.assertNotIn("episodeId: 101", missing)
        self.assertIn("Invalid only", bad)


class SetEpisodeMonitoringTests(unittest.TestCase):
    def test_individual_episodes(self):
        call, calls = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_set_episode_monitoring(True, episode_ids="102, 103")
        self.assertIn(("PUT", "/episode/monitor", {"episodeIds": [102, 103], "monitored": True}), calls)
        self.assertFalse(any(m == "PUT" and p == "/series/7" for m, p, _ in calls))
        self.assertIn("✅ 2 episode(s) now monitored", out)
        self.assertIn("sonarr_search_missing", out)

    def test_whole_season_sets_season_flag_and_episodes(self):
        call, calls = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_set_episode_monitoring(False, series_id=7, season=1)
        put = next(j for m, p, j in calls if m == "PUT" and p == "/series/7")
        flags = {s["seasonNumber"]: s["monitored"] for s in put["seasons"]}
        self.assertEqual(flags, {0: False, 1: False, 2: True})
        self.assertIn(("PUT", "/episode/monitor", {"episodeIds": [101, 102, 103, 105], "monitored": False}), calls)
        self.assertIn("season 1", out)

    def test_all_seasons_skips_specials(self):
        call, calls = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            server.sonarr_set_episode_monitoring(True, series_id=7)
        body = next(j for m, p, j in calls if p == "/episode/monitor")
        self.assertNotIn(100, body["episodeIds"])
        self.assertEqual(body["episodeIds"], [101, 102, 103, 104, 105])

    def test_warns_when_series_unmonitored(self):
        call, _ = fake(series={**SERIES, "monitored": False})
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_set_episode_monitoring(True, episode_ids="102")
        self.assertIn("itself is unmonitored", out)

    def test_validation(self):
        self.assertIn("Give episode_ids", server.sonarr_set_episode_monitoring(True))
        self.assertIn("Invalid episode_ids", server.sonarr_set_episode_monitoring(True, episode_ids="abc"))
        self.assertIn("Invalid episode_ids", server.sonarr_set_episode_monitoring(True, episode_ids="0"))


class VisibilityTests(unittest.TestCase):
    def test_get_series_shows_seasons_and_warning(self):
        call, _ = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_get_series(7)
        self.assertIn("👁 S01: 2/4 monitored, 1 files", out)
        self.assertIn("never downloaded", out)
        self.assertIn("S01E02", out)
        self.assertNotIn("S00E01", out)

    def test_search_missing_warns(self):
        call, _ = fake()
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_search_missing(7)
        self.assertIn("monitored episodes only", out)
        self.assertIn("S01E02", out)

    def test_no_warning_when_all_monitored(self):
        call, _ = fake(episodes=[ep(101, 1, 1, True, False)])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_search_missing(7)
        self.assertNotIn("⚠", out)

    def test_whole_unmonitored_season_is_info_not_warning(self):
        call, _ = fake(episodes=[ep(201, 1, 1, False, False), ep(202, 1, 2, False, False),
                                 ep(203, 2, 1, True, True)])
        with patch("arrstack_mcp.server._sonarr", side_effect=call):
            out = server.sonarr_get_series(7)
        self.assertNotIn("⚠", out)
        self.assertIn("ℹ Season(s) 1 are entirely unmonitored", out)

    def test_list_series_flags_unmonitored_seasons(self):
        series = {**SERIES, "seasons": [{"seasonNumber": 0, "monitored": False},
                                        {"seasonNumber": 1, "monitored": False}]}
        call, _ = fake()

        def wrapped(path, method="GET", json=None, params=None):
            return [series] if path == "/series" else call(path, method, json, params)

        with patch("arrstack_mcp.server._sonarr", side_effect=wrapped):
            out = server.sonarr_list_series()
        self.assertIn("[unmonitored seasons: 1]", out)


if __name__ == "__main__":
    unittest.main()
