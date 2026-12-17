def test_document(api):
    assert api.get("/openapi.json").json()["paths"]
