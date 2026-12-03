"""Merged building ranking (desktop + Web Lite) and the dashboard page.
Throwaway database (conftest.py)."""
import pytest
from fastapi.testclient import TestClient

import server
from tests.test_server_log_wifi import LITE_PAYLOAD, ON_CAMPUS, V2_PAYLOAD


def stat(location, method, score, contributors, adjusted=None, adjusted_contributors=0, tests=None):
    return {"location": location, "method": method, "avg_score": score,
            "avg_score_adjusted": adjusted, "contributor_count": contributors,
            "adjusted_contributor_count": adjusted_contributors,
            "test_count": tests if tests is not None else contributors}


def test_merge_weights_lite_contributors_by_method_weight():
    w = server.METHOD_WEIGHTS["web_lite"]
    (b,) = server.merge_methods([stat("Main Library", "native", 80.0, 3, tests=7),
                                 stat("Main Library", "web_lite", 60.0, 2, tests=4)])
    assert b["score"] == pytest.approx((3 * 80 + w * 2 * 60) / (3 + w * 2))
    assert (b["test_count"], b["contributor_count"]) == (11, 5)
    assert [m["method"] for m in b["methods"]] == ["native", "web_lite"]


def test_single_method_buildings_keep_their_score():
    board = server.merge_methods([stat("Bartlett", "native", 84.3, 1),
                                  stat("McClelland Park", "web_lite", 59.2, 1)])
    assert [(b["location"], b["score"]) for b in board] == [("Bartlett", 84.3), ("McClelland Park", 59.2)]


def test_adjusted_score_merges_separately_and_only_over_its_own_contributors():
    w = server.METHOD_WEIGHTS["web_lite"]
    (b,) = server.merge_methods([
        stat("ECE", "native", 70.0, 4, adjusted=90.0, adjusted_contributors=1),
        stat("ECE", "web_lite", 50.0, 2, adjusted=40.0, adjusted_contributors=2)])
    assert b["score"] == pytest.approx((4 * 70 + w * 2 * 50) / (4 + w * 2))
    assert b["score_adjusted"] == pytest.approx((1 * 90 + w * 2 * 40) / (1 + w * 2))
    (none_adj,) = server.merge_methods([stat("ECE", "native", 70.0, 4)])
    assert none_adj["score_adjusted"] is None


def test_unlisted_methods_are_not_merged():
    board = server.merge_methods([stat("Math", "native", 60.0, 1), stat("Math", "probe", 99.0, 1),
                                  stat("Sierra", "probe", 99.0, 1)])
    assert [(b["location"], b["score"]) for b in board] == [("Math", 60.0)]


def test_rank_score_shrinks_toward_campus_average():
    k = server.PRIOR_CONTRIBUTORS
    w = server.METHOD_WEIGHTS["web_lite"]
    board = server.merge_methods([stat("Big", "native", 70.0, 8), stat("Lite", "web_lite", 90.0, 1)])
    campus = (8 * 70 + w * 90) / (8 + w)
    by = {b["location"]: b for b in board}
    assert by["Lite"]["rank_score"] == pytest.approx((w * 90 + k * campus) / (w + k))
    assert by["Big"]["rank_score"] == pytest.approx((8 * 70 + k * campus) / (8 + k))
    assert by["Lite"]["score"] == 90.0                         # shown score is untouched


def test_low_data_building_ranks_below_well_sampled_one():
    board = server.merge_methods([stat("One report", "native", 85.5, 1),
                                  stat("Well tested", "native", 80.0, 20),
                                  stat("Weak", "native", 50.0, 20)])
    assert [b["location"] for b in board] == ["Well tested", "One report", "Weak"]
    assert [b["limited_data"] for b in board] == [False, True, False]


def test_lite_contributor_counts_less_toward_confidence():
    board = server.merge_methods([stat("Desktop", "native", 90.0, 1), stat("Lite", "web_lite", 90.0, 1),
                                  stat("Rest", "native", 60.0, 10)])
    assert [b["location"] for b in board] == ["Desktop", "Lite", "Rest"]


def test_ranking_follows_score_when_data_is_equal():
    board = server.merge_methods([stat("A", "native", 70.0, 5), stat("B", "native", 80.0, 5)])
    assert [b["location"] for b in board] == ["B", "A"]


def test_dashboard_shows_one_merged_ranking():
    campus = TestClient(server.app, client=ON_CAMPUS)
    building = "Bear Down Gym"
    for payload, who in ((V2_PAYLOAD, "dash-native"), (LITE_PAYLOAD, "dash-lite")):
        r = campus.post("/log-wifi", json={**payload, "location": building, "contributor_id": who})
        assert r.status_code == 200
    page = campus.get("/")
    assert page.status_code == 200
    html = page.text
    assert html.count(f'data-building="{building}"') >= 3      # ranking entry + 2 recent rows
    assert "Desktop app" in html and "Web Lite" in html          # breakdown rows
    assert "How is this calculated?" in html
    assert 'class="limited-tag"' in html                         # 1 desktop + 1 Lite < 2
