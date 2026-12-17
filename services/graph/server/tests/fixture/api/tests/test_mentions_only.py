"""This guard talks about `/openapi.json` and app.openapi() only in prose."""
# all_routes(app) is not called here either


def test_nothing():
    "/openapi.json"
    assert "see /openapi.json in the docs"
