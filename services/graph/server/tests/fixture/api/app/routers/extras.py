from fastapi import APIRouter

router = APIRouter(prefix="/v2")
inner = APIRouter()
ws_router = APIRouter()


@inner.get("/deep/{item_id}")
def deep(item_id: str):
    return {}


@router.api_route("/any", methods=["GET", "POST"])
def any_method():
    return {}


def closed():
    return {}


router.add_api_route("/closed", closed, methods=["DELETE"])
router.include_router(inner, prefix="/inner")


@ws_router.websocket("/stream")
async def stream(ws):
    await ws.accept()
