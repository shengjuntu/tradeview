from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from trade_view.server.deps import get_job_manager
from trade_view.server.utils import ok_response

router = APIRouter()


def _client_job(request: Request, job: dict) -> dict:
    # Older desktop/CLI versions have no interrupted terminal state. Preserve
    # their ability to stop polling while v1 clients retain the richer state.
    if not request.url.path.startswith('/api/v1/') and job.get('status') == 'interrupted':
        return {**job, 'status': 'failed', 'original_status': 'interrupted'}
    return job


@router.get('/query')
def query_jobs(request: Request, job_type: str | None = None, status: str | None = None,
               limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), jm=Depends(get_job_manager)):
    return ok_response({'items': [_client_job(request, row) for row in jm.list_jobs(job_type=job_type, status=status, limit=limit, offset=offset)],
                        'limit': limit, 'offset': offset})


@router.get('/{job_id}')
def get_job(request: Request, job_id: str, jm=Depends(get_job_manager)):
    job = jm.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail='job not found')
    return ok_response(_client_job(request, job))


@router.get('/{job_id}/items')
def get_job_items(job_id: str, limit: int = Query(1000, ge=1, le=10000), offset: int = Query(0, ge=0), jm=Depends(get_job_manager)):
    if not jm.get_job(job_id):
        raise HTTPException(status_code=404, detail='job not found')
    return ok_response({'items': jm.get_job_items(job_id, limit=limit, offset=offset), 'limit': limit, 'offset': offset})


@router.post('/{job_id}/cancel')
def cancel_job(request: Request, job_id: str, jm=Depends(get_job_manager)):
    job = jm.cancel(job_id)
    if not job:
        raise HTTPException(status_code=404, detail='job not found')
    return ok_response(_client_job(request, job))
