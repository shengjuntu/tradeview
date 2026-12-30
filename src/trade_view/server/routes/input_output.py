from pathlib import Path
from tempfile import TemporaryFile
from urllib.parse import quote, unquote
from zipfile import BadZipFile

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from trade_view.input_output import (
    advanced,
    comparison,
    environmental_decomposition,
    export_value,
    linkage_analysis,
    nbs,
    processing,
    production,
    pymrio_adapter,
    raw_preview,
    satellite,
    satellite_comparison,
    world,
)
from trade_view.input_output.analysis import import_share, matrix, sector
from trade_view.input_output.catalog import (
    ANNUAL_FILES,
    ANNUAL_WORKBOOKS,
    SOURCES,
    default_year,
)
from trade_view.input_output.linkages import InsufficientData, analyse
from trade_view.input_output.store import Store, download, file_limit
from trade_view.server.jobs import ActiveJobConflict

from .console import templates

router = APIRouter()
API = "/api/v1/input-output"


def source_for(key):
    if key not in SOURCES:
        raise HTTPException(404, "未知数据源")
    return SOURCES[key]


def store(request):
    return Store(request.app.state.cfg.data_dir)


def annual(request, rev, year):
    try:
        return store(request).annual(rev, year)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/input-output/", include_in_schema=False)
def page(request: Request):
    return templates.TemplateResponse(
        request,
        "input-output.html",
        {"root_path": request.scope.get("root_path", "").rstrip("/")},
    )


@router.get(API)
def catalog(request: Request):
    data = store(request).catalog()
    jobs = request.app.state.job_manager
    all_jobs = jobs.list_jobs(limit=1000)
    data["jobs"] = [
        {
            k: r.get(k)
            for k in (
                "job_id",
                "status",
                "progress_current",
                "progress_total",
                "message",
                "job_type",
                "payload",
            )
        }
        for r in all_jobs
        if str(r.get("job_type", "")).startswith("iot_")
    ]
    latest_jobs = {}
    for job in data["jobs"]:
        key = job["job_type"][4:]
        year = (job.get("payload") or {}).get("year")
        latest_jobs[(key, year)] = job
    for key, source in data["sources"].items():
        source["latest_import"] = data.get("latest_imports", {}).get(key)
        source["jobs"] = {
            str(year): latest_jobs[(key, year)]
            for year in source.get("years", [])
            if (key, year) in latest_jobs
        }
        source["pymrio"] = pymrio_adapter.backend_info()
    return data


def _submit_fetch_job(key: str, request: Request, year: int | None = None):
    source = source_for(key)
    if year is None:
        year = default_year(key)
    if key in ANNUAL_FILES and year not in source.years:
        raise HTTPException(422, "来源未登记所选年份")
    if key in ANNUAL_FILES and not ANNUAL_FILES[key][str(year)]["url"]:
        raise HTTPException(422, "此年份请导入官方年度原表")
    if not source.urls:
        raise HTTPException(400, "该来源需要导入授权工作簿")
    data_dir = request.app.state.cfg.data_dir

    def runner(jobs, jid, _payload):
        last = [-1]

        def progress(current, total):
            mb = current // (1024**2)
            if mb != last[0]:
                jobs.check_cancelled(jid)
                jobs.set_progress(jid, current, total, message="下载原表")
                last[0] = mb

        payload, name = (
            download(source, progress, year)
            if key in ANNUAL_FILES
            else download(source, progress)
        )
        jobs.check_cancelled(jid)
        jobs.set_progress(jid, len(payload), len(payload), message="解析并核对行业合计")
        return Store(data_dir).install(
            key, payload, name, year, lambda: jobs.check_cancelled(jid)
        )

    try:
        return request.app.state.job_manager.submit(
            "iot_" + key,
            {"year": year} if key in ANNUAL_FILES else {},
            runner,
            reuse_active=True,
        )
    except ActiveJobConflict as exc:
        raise HTTPException(409, "该来源正在下载另一年份，完成后可继续采集") from exc


@router.post(API + "/sources/batch/fetch", status_code=202)
async def batch_fetch(request: Request):
    """Submit several source/year downloads from one collection action."""
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "批量采集请求必须是 JSON") from exc
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items or len(items) > 50:
        raise HTTPException(422, "items 需要是 1 到 50 项的列表")
    submitted, errors = [], []
    for item in items:
        if not isinstance(item, dict) or not item.get("key"):
            errors.append({"item": item, "message": "缺少数据源 key"})
            continue
        key = str(item["key"])
        try:
            year = int(item["year"]) if item.get("year") is not None else None
            submitted.append({"key": key, "year": year or default_year(key), "job_id": _submit_fetch_job(key, request, year)})
        except (HTTPException, ValueError) as exc:
            errors.append({"key": key, "year": item.get("year"), "message": getattr(exc, "detail", str(exc))})
    return {"submitted": submitted, "errors": errors}


@router.post(API + "/sources/{key}/fetch", status_code=202)
def fetch(key: str, request: Request, year: int | None = None):
    return {"job_id": _submit_fetch_job(key, request, year)}


@router.post(API + "/sources/{key}/import")
async def upload(key: str, request: Request, year: int | None = None):
    source = source_for(key)
    if year is None:
        year = default_year(key)
    if key in ANNUAL_FILES and year not in source.years:
        raise HTTPException(422, "来源未登记所选年份")
    limit = file_limit(key)
    with TemporaryFile() as f:
        async for block in request.stream():
            if f.tell() + len(block) > limit:
                raise HTTPException(413, f"文件超过 {limit // 1024**2} MiB")
            f.write(block)
        f.seek(0)
        name = {
            nbs.SOURCE: "table.zip",
            "yearbook": "table.zip",
            "estat": "table.json",
        }.get(source.kind, "table.xlsx")
        supplied = Path(
            unquote(request.headers.get("X-Filename", "")).replace(chr(92), "/")
        ).name[:180]
        if supplied and all(c.isprintable() for c in supplied):
            name = supplied
        database = store(request)
        try:
            result = await run_in_threadpool(
                database.install, key, f.read(), name, year
            )
        except (ValueError, BadZipFile, TypeError, OSError, KeyError) as exc:
            await run_in_threadpool(
                database.record_import, key, name, "failed", str(exc)[:240]
            )
            raise HTTPException(422, str(exc)) from exc
        await run_in_threadpool(
            database.record_import, key, name, "success", f"版本 #{result['revision']}"
        )
        return result


@router.get(API + "/versions/{rev}/original")
def original(rev: int, request: Request):
    try:
        name, payload = store(request).raw(rev)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(
        payload,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(Path(name).name)
        },
    )


@router.get(API + "/versions/{rev}/original/preview")
def original_preview(
    rev: int,
    request: Request,
    member: str | None = None,
    sheet: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
):
    try:
        name, payload = store(request).raw(rev)
        return raw_preview.preview(
            name,
            payload,
            member=member,
            sheet=sheet,
            offset=offset,
            limit=limit,
        )
    except (KeyError, ValueError, BadZipFile, OSError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _standard_context(rev: int, year: int, request: Request):
    database = store(request)
    table = annual(request, rev, year)
    if table.get("basis") == "china_processing":
        raise HTTPException(409, "中国出口加工分拆表暂不生成通用标准矩阵")
    accounts = None
    if table.get("basis") == "world":
        try:
            _, raw = database.raw(rev)
            accounts = world.read_accounts(table["source"], raw, year)
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
    try:
        system, labels = pymrio_adapter.system_for(
            table, cache_key=(str(database.path), rev, year), accounts=accounts
        )
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    except (ValueError, KeyError, TypeError, np.linalg.LinAlgError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return database, table, system, labels


@router.get(API + "/versions/{rev}/{year}/standard")
def standard_matrix(
    rev: int,
    year: int,
    request: Request,
    kind: str = Query(default="A", pattern="^(Z|Y|A|L|x)$"),
    row_start: int = Query(default=0, ge=0),
    column_start: int = Query(default=0, ge=0),
    row_limit: int = Query(default=32, ge=1, le=128),
    column_limit: int = Query(default=32, ge=1, le=128),
):
    _, table, system, labels = _standard_context(rev, year, request)
    try:
        result = pymrio_adapter.matrix_window(
            system,
            labels,
            kind,
            row_start,
            column_start,
            row_limit,
            column_limit,
        )
        result["summary"] = pymrio_adapter.summary(system, labels, table)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "revision": rev,
        "year": year,
        "source": table.get("source"),
        "classification": table.get("classification"),
        **result,
    }


def _csv_query(value: str | None, label: str, limit: int) -> list[str] | None:
    if value is None or not value.strip():
        return None
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items or len(items) > limit:
        raise HTTPException(422, f"{label}需要选择 1 到 {limit} 项")
    return items


@router.get(API + "/versions/{rev}/comparison")
def comparison_view(
    rev: int,
    request: Request,
    years: str | None = None,
    codes: str | None = None,
    metric: str = Query(default="go"),
):
    try:
        selected_years = _csv_query(years, "年份", 30)
        selected_codes = _csv_query(codes, "行业", 20)
        return comparison.build(
            store(request),
            rev,
            years=[int(year) for year in selected_years] if selected_years else None,
            codes=selected_codes,
            metric=metric,
        )
    except HTTPException:
        raise
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}/linkage-analysis")
def linkage_analysis_view(
    rev: int,
    year: int,
    request: Request,
    basis: str = Query(default="total", pattern="^(total|domestic)$"),
):
    table = annual(request, rev, year)
    try:
        result = linkage_analysis.calculate(table, basis)
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"revision": rev, "year": year, **result}


@router.get(API + "/versions/{rev}/{year}/footprint")
def footprint_view(
    rev: int,
    year: int,
    request: Request,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    table = annual(request, rev, year)
    try:
        return advanced.footprint(
            store(request),
            rev,
            year,
            table,
            country=country,
            sector=sector,
            demand=demand,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}/satellite")
def satellite_catalog(rev: int, year: int, request: Request):
    annual(request, rev, year)
    return {
        "revision": rev,
        "year": year,
        "accounts": store(request).satellite_versions(rev, year),
    }


@router.get(API + "/versions/{rev}/{year}/satellite/audit")
def satellite_audit(rev: int, year: int, request: Request):
    table = annual(request, rev, year)
    database = store(request)
    try:
        account, meta = database.satellite(rev, year)
        return satellite.audit_report(account, table, meta.get("source")) | {
            "revision": rev,
            "year": year,
            "satellite_id": meta["id"],
            "filename": meta["filename"],
            "sha": meta["sha"],
        }
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/satellite/sources")
def satellite_sources(request: Request):
    return {"sources": store(request).satellite_sources()}


@router.post(API + "/satellite/sources")
async def satellite_source_create(request: Request):
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "环境账户来源必须是 JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(422, "环境账户来源必须是对象")
    try:
        return store(request).create_satellite_source(
            body.get("name"),
            body.get("provider", ""),
            body.get("edition", ""),
            body.get("url", ""),
            body.get("notes", ""),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post(API + "/versions/{rev}/{year}/satellite/import")
async def satellite_import(rev: int, year: int, request: Request, source_id: int | None = Query(default=None, ge=1)):
    annual(request, rev, year)
    limit = 64 * 1024**2
    with TemporaryFile() as handle:
        async for block in request.stream():
            if handle.tell() + len(block) > limit:
                raise HTTPException(413, "环境卫星账户文件超过 64 MiB")
            handle.write(block)
        handle.seek(0)
        supplied = Path(
            unquote(request.headers.get("X-Filename", "")).replace(chr(92), "/")
        ).name[:180]
        name = supplied if supplied and all(c.isprintable() for c in supplied) else "satellite.csv"
        try:
            return await run_in_threadpool(
                store(request).install_satellite, rev, year, handle.read(), name, source_id
            )
        except (KeyError, ValueError, OSError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}/satellite/template")
def satellite_template(rev: int, year: int, request: Request):
    table = annual(request, rev, year)
    return Response(
        satellite.template_csv(table),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=tradeview-satellite-template.csv"},
    )


@router.post(API + "/versions/{rev}/{year}/satellite/validate")
async def satellite_validate(rev: int, year: int, request: Request):
    table = annual(request, rev, year)
    limit = 64 * 1024**2
    with TemporaryFile() as handle:
        async for block in request.stream():
            if handle.tell() + len(block) > limit:
                raise HTTPException(413, "环境卫星账户文件超过 64 MiB")
            handle.write(block)
        handle.seek(0)
        name = Path(
            unquote(request.headers.get("X-Filename", "")).replace(chr(92), "/")
        ).name[:180] or "satellite.csv"
        try:
            account = await run_in_threadpool(satellite.parse, name, handle.read(), table)
            return satellite.validation_report(account, table)
        except (KeyError, ValueError, OSError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}/environmental-footprint")
def environmental_footprint_view(
    rev: int,
    year: int,
    request: Request,
    indicator: str,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    table = annual(request, rev, year)
    try:
        account, _ = store(request).satellite(rev, year)
        return satellite.environmental_footprint(
            store(request),
            rev,
            year,
            table,
            account,
            indicator=indicator,
            country=country,
            sector=sector,
            demand=demand,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/environmental-comparison")
def environmental_comparison_view(
    rev: int,
    request: Request,
    indicator: str,
    years: str | None = None,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    try:
        selected_years = _csv_query(years, "年份", 30)
        return satellite_comparison.build(
            store(request),
            rev,
            indicator=indicator,
            years=[int(year) for year in selected_years] if selected_years else None,
            country=country,
            sector=sector,
            demand=demand,
        )
    except HTTPException:
        raise
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/environmental-comparison/export")
def environmental_comparison_export(
    rev: int,
    request: Request,
    indicator: str,
    years: str | None = None,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    try:
        selected_years = _csv_query(years, "年份", 30)
        data = satellite_comparison.build(
            store(request),
            rev,
            indicator=indicator,
            years=[int(year) for year in selected_years] if selected_years else None,
            country=country,
            sector=sector,
            demand=demand,
        )
        filename = f"environmental-footprint-{indicator}.csv"
        return Response(
            satellite_comparison.csv_bytes(data),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except HTTPException:
        raise
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/environmental-decomposition")
def environmental_decomposition_view(
    rev: int,
    request: Request,
    indicator: str,
    year_a: int,
    year_b: int,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    try:
        return environmental_decomposition.build(
            store(request),
            rev,
            year_a=year_a,
            year_b=year_b,
            indicator=indicator,
            country=country,
            sector=sector,
            demand=demand,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _revision_for_year(database, selected: dict, source: str, year: int) -> int:
    if selected.get("source") == source and year in selected.get("years", []):
        return int(selected["id"])
    return int(advanced._find_revision(database.catalog(), source, year))


@router.get(API + "/versions/{rev}/structure-decomposition")
def structure_decomposition_view(
    rev: int,
    request: Request,
    year_a: int | None = None,
    year_b: int | None = None,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
    metric: str = Query(default="output"),
):
    database = store(request)
    catalog = database.catalog()
    selected = next((item for item in catalog["versions"] if item["id"] == rev), None)
    if selected is None:
        raise HTTPException(404, "版本不存在")
    source_years = sorted(
        {
            int(year)
            for item in catalog["versions"]
            if item["source"] == selected["source"]
            for year in item.get("years", [])
        }
    )
    if len(source_years) < 2:
        raise HTTPException(422, "同一来源至少需要两个已入库年份")
    year_a = int(year_a if year_a is not None else source_years[0])
    year_b = int(year_b if year_b is not None else source_years[-1])
    try:
        rev_a = _revision_for_year(database, selected, selected["source"], year_a)
        rev_b = _revision_for_year(database, selected, selected["source"], year_b)
        table_a = database.annual(rev_a, year_a)
        table_b = database.annual(rev_b, year_b)
        return advanced.structural_decomposition(
            database,
            rev_a,
            table_a,
            year_a,
            table_b,
            rev_b,
            year_b,
            country=country,
            sector=sector,
            demand=demand,
            metric=metric,
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/mrio-comparison")
def mrio_comparison_view(
    request: Request,
    entries: str,
    country: str = "CN",
    sector: str = "ALL",
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    pairs = []
    for item in entries.split(","):
        source, separator, year = item.partition(":")
        if not separator or not source or not year:
            raise HTTPException(422, "entries 格式应为 source:year,source:year")
        try:
            pairs.append((source, int(year)))
        except ValueError as exc:
            raise HTTPException(422, "MRIO 年份必须是整数") from exc
    try:
        return advanced.compare_mrio(
            store(request), pairs, country=country, sector=sector, demand=demand
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}")
def view(rev: int, year: int, request: Request):
    t = annual(request, rev, year)
    if t.get("basis") == processing.BASIS:
        return {**{k: v for k, v in t.items() if k != "amounts"}, "revision": rev}
    if t.get("basis") == "world":
        return {**t, "revision": rev}
    return {
        **{
            k: t[k]
            for k in (
                "names",
                "codes",
                "unit",
                "sheet",
                "price",
                "classification",
                "checks",
            )
        },
        **({"verification": t["verification"]} if "verification" in t else {}),
        "basis": t.get("basis", "symmetric"),
        "row_codes": t.get("product_codes", t["codes"]),
        "row_names": t.get("product_names", t["names"]),
        "matrix": matrix(t),
        "has_imports": "Imports" in t["matrix"] or "import_inputs" in t,
        "matrix_scope": "进口商品使用"
        if t.get("basis") == "import_use"
        else "国产中间流量"
        if "import_inputs" in t
        else "中间流量",
        "has_domestic": "Domestic" in t["matrix"],
    }


@router.get(API + "/versions/{rev}/{year}/industry/{code}")
def industry(rev: int, year: int, code: str, request: Request):
    t = annual(request, rev, year)
    if t.get("basis") in ("world", processing.BASIS):
        raise HTTPException(409, "请使用该表的跨国或出口分组分析")
    if code not in t["codes"]:
        raise HTTPException(404, "该年份没有此行业")
    return sector(t, code)


@router.get(API + "/versions/{rev}/trend/{code}")
def trend(rev: int, code: str, request: Request, reference_year: int | None = None):
    database = store(request)
    versions = database.catalog()["versions"]
    version = next((v for v in versions if v["id"] == rev), None)
    if not version:
        raise HTTPException(404, "版本不存在")
    reference = (
        annual(request, rev, reference_year) if reference_year is not None else None
    )
    values = []
    selected = {year: rev for year in version["years"]}
    if version["source"] in ANNUAL_WORKBOOKS and reference is not None:
        # Descending revisions, except that an explicitly selected vintage wins.
        for other in versions:
            if other["source"] == version["source"]:
                for y in other["years"]:
                    selected.setdefault(y, other["id"])
    for year, revision in sorted(selected.items()):
        t = database.annual(revision, year)
        if t.get("basis") in ("world", processing.BASIS):
            raise HTTPException(409, "请使用该表的跨国或出口分组分析")
        if (
            version["source"] == nbs.SOURCE
            and reference is not None
            and (
                t["classification"] != reference["classification"]
                or t["unit"] != reference["unit"]
                or t["names"] != reference["names"]
            )
        ):
            continue
        if code in t["codes"]:
            if t.get("basis") == "import_use":
                detail = sector(t, code)
                values.append(
                    {
                        "year": year,
                        "listed_total": detail["listed_total"],
                        "listed": detail["listed"],
                    }
                )
                continue
            i = t["codes"].index(code)
            row = {"year": year, "go": t["go"][i], "import_share": import_share(t, i)}
            if version["source"] in ANNUAL_WORKBOOKS:
                row["revision"] = revision
            if reference is not None:
                row.update(multiplier=None, export_share=None)
                if any(
                    t[k] != reference[k]
                    for k in ("classification", "price", "unit", "codes", "names")
                ):
                    row["reason"] = "年份间的部门分类或计价口径不同"
                else:
                    try:
                        result = analyse(t, code)
                        row["multiplier"] = result["multiplier"]
                        row["export_share"] = (result["exports"] or {}).get("share")
                        row["reason"] = result.get("export_reason")
                    except InsufficientData as exc:
                        row["reason"] = str(exc)
            values.append(row)
    return values


@router.get(API + "/versions/{rev}/{year}/industry/{code}/linkages")
def linkages(
    rev: int,
    year: int,
    code: str,
    request: Request,
    demand: float = Query(default=1, gt=0, le=1e12, allow_inf_nan=False),
):
    t = annual(request, rev, year)
    if t.get("basis") in ("world", processing.BASIS):
        raise HTTPException(409, "请使用该表的跨国或出口分组分析")
    if code not in t["codes"]:
        raise HTTPException(404, "该年份没有此行业")
    try:
        return {
            "available": True,
            "revision": rev,
            "year": year,
            "code": code,
            **analyse(t, code, demand),
        }
    except InsufficientData as exc:
        return {
            "available": False,
            "revision": rev,
            "year": year,
            "code": code,
            "reason": str(exc),
        }


@router.get(API + "/versions/{rev}/{year}/partners")
def partners(
    rev: int,
    year: int,
    request: Request,
    origin: str = "CN",
    destination: str = "DE",
    sector: str = "ALL",
):
    meta = annual(request, rev, year)
    if meta.get("basis") != "world":
        raise HTTPException(409, "此表未区分双边来源及目的地")
    try:
        return {
            "revision": rev,
            "year": year,
            "source": meta["source"],
            **store(request).partners(rev, year, meta, origin, destination, sector),
        }
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(API + "/versions/{rev}/{year}/processing")
def processing_report(
    rev: int, year: int, request: Request, sector: str = "ALL", partner: str = "ALL"
):
    meta = annual(request, rev, year)
    if meta.get("basis") != processing.BASIS:
        raise HTTPException(
            409, "当前原表不具备中国出口加工分组，请选择 OECD ICIO 中国分拆表"
        )
    try:
        return store(request).processing_report(rev, meta, sector, partner)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def world_table(request, rev, year):
    t = annual(request, rev, year)
    if t.get("basis") != "world":
        raise HTTPException(409, "此分析需要含跨境中间投入的多区域表")
    return t


def length_job(rev, year):
    return f"iot_length_{production.METHOD}_{rev}_{year}"


def pending_status(request, job_type):
    jobs = request.app.state.job_manager.list_jobs(job_type=job_type, limit=1)
    if not jobs:
        return {"state": "unprepared"}
    job = jobs[0]
    return {
        "state": job["status"],
        "job_id": job["job_id"],
        "message": job.get("message"),
    }


@router.get(API + "/versions/{rev}/{year}/production-length")
def production_length(rev: int, year: int, request: Request, country: str, sector: str):
    meta = world_table(request, rev, year)
    try:
        series = store(request).length_series(meta, country, sector)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    for row in series:
        if row["state"] == "unprepared":
            row.update(
                pending_status(request, length_job(row["revision"], row["year"]))
            )
    return {
        "revision": rev,
        "year": year,
        "method": production.METHOD,
        "source": meta["source"],
        "country": country,
        "sector": sector,
        "industry": meta["names"][meta["codes"].index(sector)],
        "series": series,
    }


@router.post(API + "/versions/{rev}/{year}/production-length/build", status_code=202)
def build_production_length(rev: int, year: int, request: Request):
    meta = world_table(request, rev, year)
    database = store(request)
    if database.has_lengths(rev, year):
        return {"state": "ready"}

    def runner(jobs, jid, _payload):
        jobs.set_progress(jid, 0, 1, message="从本地跨国原表核算生产长度")
        database.build_lengths(rev, year, meta, lambda: jobs.check_cancelled(jid))
        jobs.set_progress(jid, 1, 1, message="已保存年度生产长度")
        return {"revision": rev, "year": year}

    jid = request.app.state.job_manager.submit(
        length_job(rev, year), {}, runner, reuse_active=True
    )
    return {"state": "queued", "job_id": jid}


def export_job(rev, year):
    return f"iot_export_{export_value.METHOD}_{rev}_{year}"


@router.get(API + "/versions/{rev}/{year}/export-content")
def export_content(
    rev: int,
    year: int,
    request: Request,
    exporter: str = "CN",
    partner: str = "ALL",
    sector: str = "ALL",
):
    meta = world_table(request, rev, year)
    try:
        export_value.select(meta, exporter, partner, sector)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    block = store(request).export_block(rev, year, exporter)
    if block is not None:
        return {
            "revision": rev,
            "year": year,
            **export_value.result(meta, block, exporter, partner, sector),
        }
    return pending_status(request, export_job(rev, year))


@router.post(API + "/versions/{rev}/{year}/export-content/build", status_code=202)
def build_export_content(rev: int, year: int, request: Request):
    meta = world_table(request, rev, year)
    database = store(request)
    if database.export_block(rev, year, meta["countries"][0]) is not None:
        return {"state": "ready"}

    def runner(jobs, jid, _payload):
        jobs.set_progress(jid, 0, 1, message="从已保存的年度原表计算出口分解")
        database.build_exports(rev, year, meta, lambda: jobs.check_cancelled(jid))
        jobs.set_progress(jid, 1, 1, message="分解已保存")
        return {"revision": rev, "year": year}

    jid = request.app.state.job_manager.submit(
        export_job(rev, year), {}, runner, reuse_active=True
    )
    return {"state": "queued", "job_id": jid}
