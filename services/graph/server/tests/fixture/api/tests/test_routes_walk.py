"""Walks every route; docstring mentions /openapi.json and get_openapi() and must not matter."""
from _routes import all_routes
from app.main import app


def test_every_route_has_a_name():
    for route in all_routes(app):
        assert route.name
