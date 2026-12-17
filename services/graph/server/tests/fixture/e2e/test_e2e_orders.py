import os

BASE_URL = os.environ.get("API", "http://localhost:8002")


def test_live_orders(http):
    assert http.get(f"{BASE_URL}/api/orders").status_code == 200
