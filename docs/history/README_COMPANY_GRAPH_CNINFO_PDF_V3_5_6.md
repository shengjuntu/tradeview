# V3.5.6 company_graph cninfo announcement progress + PDF download

## What changed

This version improves `company-graph-sync-anns`:

1. CNINFO announcement sync updates job messages page by page.
2. PDF download is now supported as an opt-in feature.
3. `company_doc_manifest` adds:
   - `pdf_path`
   - `pdf_status`
   - `pdf_size`
4. Existing `company_graph.duckdb` is migrated by `company-graph-init`.

## Default behavior

By default, announcement sync only stores metadata and PDF URLs:

```bat
trade-view company-graph-sync-anns --symbols 301308 --start-date 20240101 --end-date 20260426
```

PDF status will be:

```text
not_requested
```

## Download PDF files

Explicitly opt in:

```bat
trade-view company-graph-sync-anns --provider cninfo --symbols 301308 --start-date 20240101 --end-date 20260426 --download-pdf
```

Overwrite existing PDFs:

```bat
trade-view company-graph-sync-anns --provider cninfo --symbols 301308 --start-date 20240101 --end-date 20260426 --download-pdf --overwrite-pdf
```

PDFs are saved under:

```text
stock_data/company_graph/docs/cninfo/<symbol>/<doc_id>.pdf
```

## Batch script flags

For the single-stock sync script:

```bat
set ANNS_DOWNLOAD_PDF=1
sync_company_graph_one_sync_only_v3.bat 301308
```

For overwrite:

```bat
set ANNS_DOWNLOAD_PDF=1
set ANNS_OVERWRITE_PDF=1
sync_company_graph_one_sync_only_v3.bat 301308
```

## Recommended workflow

For normal full-market or batch sync, keep PDF downloading off. Download PDFs only for watchlist/candidate stocks or specific announcement categories later.
