SPEC = "/openapi.json"


def test_spec_is_served(client):
    assert client.get(SPEC).status_code == 200
