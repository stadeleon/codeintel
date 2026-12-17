from fastapi import APIRouter

from app.routers.paths import ACTION

router = APIRouter()


@router.get("/stats")
def stats():
    return {}


@router.get("/{group_id}")
def get_group(group_id: int):
    return {}


@router.post("/{group_id}/members")
def add_member(group_id: int):
    return {}


@router.post(f"/actions/{ACTION}/apply")
def apply_action():
    return {}


@router.delete("/{group_id}")
def delete_group(group_id: int):
    return {}
