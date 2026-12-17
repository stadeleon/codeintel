"""Calls GET /api/orders in prose only: "/api/groups/stats" in a docstring is not a call."""


def test_orders(api):
    assert api.get("/api/orders?page=2").status_code == 200


def test_member(api, cid):
    assert api.post(f"/api/groups/{cid}/members").status_code == 201


def test_one_group(api, cid):
    # a placeholder matches a route parameter only, never the literal "stats" route
    assert api.get(f"/api/groups/{cid}").status_code == 200


def test_no_prefix_match(api):
    "/api/groups/stats"
    assert api.get("/api/group").status_code == 404
    assert api.get("/api/groups/1/members/extra").status_code == 404


def test_extras(api):
    assert api.delete("/api/extras/v2/closed").status_code == 410
    assert api.get("/api/extras/v2/inner/deep/abc").status_code == 200
    with api.websocket_connect("/ws/stream"):
        pass
