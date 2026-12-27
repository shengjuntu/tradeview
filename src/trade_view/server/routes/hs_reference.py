"""Machine-readable catalogue evidence for a single exact code and edition."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response

from trade_view.hs_catalog.reference_resolution import resolve

PATH = "/api/v1/hs-reference/resolve"
router = APIRouter()


@router.get(PATH)
def resolve_reference(
    request: Request,
    response: Response,
    edition: Annotated[str, Query(pattern=r"^(?:H[0-6]|CNHS[0-9]{4})$")],
    code: Annotated[str, Query(pattern=r"^[0-9]{2,10}$")],
):
    try:
        result = resolve(
            request.app.state.hs_catalog_dir, request.app.state.hs_reference_dir, edition=edition, code=code,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return result
