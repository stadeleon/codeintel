BASE = "/api/groups"


def test_action(api):
    assert api.post(f"{BASE}/actions/repair/apply").status_code == 200


def test_stats_literal(api):
    assert api.get("/api/groups/stats").status_code == 200


def test_delete(api, cid):
    # same path as GET /{group_id} registered earlier: the method picks the later route
    assert api.delete(f"/api/groups/{cid}").status_code == 204
