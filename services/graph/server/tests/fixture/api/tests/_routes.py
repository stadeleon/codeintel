from fastapi.routing import iter_route_contexts


def all_routes(source):
    return list(iter_route_contexts(source.routes))
