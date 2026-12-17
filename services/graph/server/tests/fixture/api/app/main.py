from fastapi import FastAPI

from app.routers import orders, groups
from app.routers import extras as extras_router
from app.routers.extras import ws_router

OPENAPI_URL = "/openapi.json"

app = FastAPI()


@app.get(OPENAPI_URL, include_in_schema=False)
def openapi_json():
    return {}


app.include_router(orders.router, prefix="/api")
app.include_router(groups.router, prefix="/api/groups")
if True:  # conditional includes count: Starlette sees them whenever the condition holds
    app.include_router(extras_router.router, prefix="/api/extras")
app.include_router(ws_router, prefix="/ws")


@app.get("/health")
def health():
    return {}
