"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const api = document.body.dataset.root + "/api/v1/input-output";
  const number = (v) =>
    v == null
      ? "缺值"
      : v.toLocaleString("zh-CN", { maximumFractionDigits: 3 });
  const pct = (v) => (v == null ? "—" : (100 * v).toFixed(2) + "%");
  const titles = {
    Domestic: "国产",
    Imports: "进口",
    Total: "合计",
    CONS_h: "居民消费",
    CONS_np: "非营利机构消费",
    CONS_g: "政府消费",
    GFCF: "固定资本形成",
    INVEN: "存货变动",
    EXP: "出口",
  };
  const stateNames = {
    queued: "排队中",
    running: "处理中",
    success: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  let catalog,
    table,
    selectedUpload,
    selectedUploadYear,
    interval,
    viewMode = "standard",
    loadNumber = 0,
    detailNumber = 0;
  const yearsBySource = new Map();
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    return node;
  };
  function button(text, action) {
    const b = el("button", text);
    b.onclick = () => run(action);
    return b;
  }
  function run(fn) {
    return Promise.resolve()
      .then(fn)
      .catch((e) => {
        $("message").textContent = e.message;
      });
  }
  function link(text, href) {
    const a = el("a", text);
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener";
    return a;
  }
  async function request(path = "", options = {}) {
    const headers = {
      "X-API-Key": sessionStorage.getItem("tradeview_api_key") || "",
      ...options.headers,
    };
    const response = await fetch(api + path, {
      ...options,
      headers,
      cache: "no-store",
    });
    if (!response.ok) {
      if (response.status === 401) $("auth").open = true;
      const detail = await response.json().catch(() => ({}));
      throw new Error(
        detail.error?.message || detail.detail || "请求失败 " + response.status,
      );
    }
    return response;
  }
  const json = async (path) => (await request(path)).json();
  const setChoices = (control, entries, preferred) => {
    control.replaceChildren(
      ...entries.map(([key, label]) => new Option(label, key)),
    );
    if (entries.some(([key]) => String(key) === String(preferred)))
      control.value = preferred;
  };
  function tab(analyse) {
    $("analysis").hidden = !analyse;
    $("collection").hidden = analyse;
    $("dataTab").setAttribute("aria-pressed", String(!analyse));
    $("analysisTab").setAttribute("aria-pressed", String(analyse));
    if (analyse && catalog) run(showVersions);
  }
  function setViewMode(mode) {
    viewMode = mode;
    for (const [id, active] of [
      ["standardMode", mode === "standard"],
      ["rawMode", mode === "raw"],
      ["detailMode", mode === "detail"],
      ["comparisonMode", mode === "comparison"],
      ["linkageAnalysisMode", mode === "linkage"],
      ["footprintMode", mode === "footprint"],
      ["environmentalMode", mode === "environmental"],
      ["sdaMode", mode === "sda"],
      ["mrioComparisonMode", mode === "mrio"],
    ])
      $(id).setAttribute("aria-pressed", String(active));
    $("standardPanel").hidden = mode !== "standard";
    $("rawPanel").hidden = mode !== "raw";
    $("comparisonPanel").hidden = mode !== "comparison";
    $("linkageAnalysisPanel").hidden = mode !== "linkage";
    $("footprintPanel").hidden = mode !== "footprint";
    $("environmentalPanel").hidden = mode !== "environmental";
    $("sdaPanel").hidden = mode !== "sda";
    $("mrioComparisonPanel").hidden = mode !== "mrio";
    const showDetail = mode === "detail";
    for (const id of ["processView", "worldView", "domesticView"])
      $(id).hidden = showDetail ? $(id).dataset.hidden === "true" : true;
    if (mode === "standard" && table && $("standardMatrix").children.length === 0)
      $("standardHint").textContent = "点击“加载矩阵”查看标准化结果。";
    if (mode === "raw" && table) run(loadRawPreview);
    if (mode === "comparison" && table) run(showComparison);
    if (mode === "linkage" && table) run(showLinkageAnalysis);
    if (mode === "footprint" && table) run(showFootprint);
    if (mode === "environmental" && table) {
      run(showEnvironmental);
      run(showEnvironmentalTrend);
    }
    if (mode === "sda" && table) run(showSda);
    if (mode === "mrio") run(showMrioComparison);
  }
  async function getOriginal(v) {
    const url = URL.createObjectURL(
      await (await request("/versions/" + v.id + "/original")).blob(),
    );
    const a = el("a");
    a.href = url;
    a.download = v.filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }
  function list(target, records, empty) {
    target.replaceChildren(...records);
    if (!records.length) target.append(el("p", empty));
  }
  const questions = {
    total: "这个行业向谁采购、向谁供货？",
    split: "新增需求能带动多少国内产出？出口依赖多少进口投入？",
    imports: "美国各行业使用了哪些进口商品？",
    world: "谁向谁供货？出口增加值来自哪里？生产经过多少环节？",
    processing: "中国加工出口和其他出口的进口依赖有何不同？",
  };
  function category(s, year) {
    if (s.year_info) return s.year_info[year].split ? "split" : "total";
    if (s.kind.startsWith("icio-cn-")) return "processing";
    if (["icio", "figaro", "adb"].includes(s.kind)) return "world";
    if (s.kind === "bea_import") return "imports";
    return ["wiod", "dosm-malaysia", "abs", "ons", "estat"].includes(s.kind)
      ? "split"
      : "total";
  }
  function filterSources() {
    const want = $("question").value;
    for (const row of $("coverage").rows) {
      row.hidden =
        (want && !row.dataset.types.split(" ").includes(want)) ||
        (row.dataset.manual === "yes" && !$("manualTables").checked);
    }
  }
  function selectedCollectionItems() {
    return [...document.querySelectorAll('#coverage input[data-collect="true"]:checked')].map((input) => ({
      key: input.dataset.key,
      year: Number(input.dataset.year),
    }));
  }
  function updateSelectionSummary() {
    const count = selectedCollectionItems().length;
    $("selectionSummary").textContent = count ? `已选择 ${count} 个采集任务` : "未选择采集任务";
    $("batchFetch").disabled = count === 0;
    const all = [...document.querySelectorAll('#coverage input[data-collect="true"]')];
    $("selectAll").checked = all.length > 0 && all.every((input) => input.checked);
    $("selectAllHeader").checked = $("selectAll").checked;
  }
  function refreshCollectionSummary() {
    const sources = Object.values(catalog?.sources || {});
    const versions = catalog?.versions || [];
    const active = (catalog?.jobs || []).filter((job) => ["queued", "running"].includes(job.status)).length;
    $("collectionSummary").replaceChildren(
      metricCard("数据源", sources.length, "已登记"),
      metricCard("已入库版本", versions.length, "保留原件"),
      metricCard("运行中任务", active, active ? "正在采集或解析" : "当前空闲"),
    );
  }
  function metricCard(label, value, note) {
    const div = el("div");
    div.className = "metric";
    div.append(el("small", label), el("strong", String(value)), el("small", note));
    return div;
  }
  async function batchFetch() {
    const items = selectedCollectionItems();
    if (!items.length) return;
    const response = await (
      await request("/sources/batch/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items }),
      })
    ).json();
    const ok = response.submitted?.length || 0;
    const failed = response.errors?.length || 0;
    $("message").textContent = `已提交 ${ok} 个采集任务${failed ? `，${failed} 个未提交` : ""}`;
    await refresh();
  }
  function guide(t) {
    const type =
      t.basis === "china_processing"
        ? "processing"
        : t.basis === "world"
          ? "world"
          : t.basis === "import_use"
            ? "imports"
            : t.has_domestic
              ? "split"
              : "total";
    const note = $("guide");
    note.replaceChildren(el("strong", questions[type]));
    if (type === "total")
      note.append(el("small", "此表合列国产与进口，不能单独估算国内带动。"));
    if (type === "split")
      note.append(
        el(
          "small",
          "在下方展开国内产业带动。乘数衡量各环节总产出，出口含量需有国产品出口额。",
        ),
      );
    const v = t.verification;
    if (!v) return;
    const proof = el("details");
    const count = (v.direct?.compared || 0) + (v.complete?.compared || 0);
    const label = [v.urls.length + " 份年鉴原件"];
    if (v.split_cells) label.push(v.split_cells + " 格流量核对");
    if (count) label.push(count + " 个系数核对");
    proof.append(el("summary", label.join(" · ")));
    if (v.split_cells)
      proof.append(
        el(
          "p",
          "将国产和进口逐格相加，与基本流量表核对。最大差额 " +
            v.split_gap +
            " " +
            t.unit +
            "。",
        ),
      );
    if (v.output_gap != null)
      proof.append(
        el(
          "p",
          "用国产最终使用和国内投入系数还原各部门总产出，最大差额 " +
            v.output_gap.toFixed(3) +
            " " +
            t.unit +
            "。",
        ),
      );
    if (v.flow_blanks)
      proof.append(
        el(
          "p",
          "中间矩阵有 " +
            v.flow_blanks +
            " 个空白格。按零参与计算后已核对行列合计，空白不代表实测值为零。",
        ),
      );
    for (const [key, name] of [
      ["direct", "直接消耗系数"],
      ["complete", "完全消耗系数"],
    ]) {
      const check = v[key];
      if (!check) continue;
      proof.append(
        el(
          "p",
          name +
            "通过 " +
            check.passed +
            " / " +
            check.compared +
            "，原表空白 " +
            check.missing +
            " 格未比较。",
        ),
      );
    }
    if (v.final_gap > 0.5)
      proof.append(
        el(
          "p",
          "最终使用分项加总与原表合计最大差额 " +
            v.final_gap +
            " " +
            t.unit +
            "，保留原表数值。",
        ),
      );
    for (const warning of v.warnings) {
      const warningNode = el(
        "p",
        "待复核 · " +
          warning.kind +
          " · " +
          warning.row +
          " → " +
          warning.column +
          "。公布值 " +
          warning.published +
          "，按流量复算 " +
          warning.computed +
          "。分析采用原始流量。",
      );
      warningNode.className = "audit-warning";
      note.append(warningNode);
    }
    const names = ["中间使用", "最终使用"];
    if (v.direct) names.push("直接消耗系数", "完全消耗系数");
    if (v.split_cells) names.push("国产与进口");
    v.urls.forEach((url, i) => {
      const year = url.split("/ndsj/")[1].split("/")[0];
      const a = link(year + " 年鉴 · " + names[i], url);
      a.title = "SHA-256 " + v.sha256[i];
      proof.append(a, "　");
    });
    note.append(proof);
  }

  setChoices($("question"), [["", "全部问题"], ...Object.entries(questions)]);
  $("question").onchange = () => {
    if ($("question").value === "split" || $("question").value === "total") {
      const year = $("question").value === "split" ? 2023 : 2015;
      const select = $("coverage").querySelector(
        'tr[data-key="nbs-history"] select',
      );
      if (
        select &&
        category(catalog.sources["nbs-history"], select.value) !==
          $("question").value
      ) {
        select.value = String(year);
        select.onchange();
      }
    }
    filterSources();
  };
  $("manualTables").onchange = filterSources;
  async function refresh() {
    catalog = await json("");
    const rows = [];
    for (const [key, s] of Object.entries(catalog.sources)) {
      const v = catalog.versions.find((x) => x.source === key);
      const tr = el("tr"),
        name = el("td");
      const purpose = el("small"),
        materials = el("small");
      tr.dataset.key = key;
      tr.dataset.types = [...new Set(s.years.map((y) => category(s, y)))].join(
        " ",
      );
      tr.dataset.manual = s.kind === "national" ? "yes" : "no";
      name.append(
        link(s.label, s.homepage),
        el("small", s.region),
        purpose,
        materials,
      );
      const dates =
        s.years.length === 1 ? s.years[0] : s.years[0] + "–" + s.years.at(-1);
      const state = el(
        "td",
        v
          ? "已入库 · " + v.years.length + " 个年份"
          : s.urls.length
            ? "可下载"
            : "待导入工作簿",
      );
      const act = el("td"),
        selectCell = el("td"),
        collect = el("input");
      collect.type = "checkbox";
      collect.dataset.collect = "true";
      collect.dataset.key = key;
      collect.setAttribute("aria-label", s.label + " 采集");
      collect.onchange = updateSelectionSummary;
      selectCell.className = "check-col";
      selectCell.append(collect);
      const byYear = Array.isArray(s.download_years);
      if (key === "icio-cn-2026")
        name.append(
          el(
            "small",
            "按官方格式开发，尚待实表验证。支持年度 CSV 或完整 EXT 压缩包。",
          ),
        );
      const selectedYear = () =>
        yearsBySource.get(key) ||
        (s.years.includes(2020) && !s.bundles && !s.year_pages
          ? 2020
          : s.years.at(-1));
      if (byYear) {
        const year = el("select");
        year.setAttribute("aria-label", s.label + " 采集年份");
        setChoices(
          year,
          [...s.years]
            .reverse()
            .map((y) => [
              y,
              s.year_info
                ? y + (s.year_info[y].split ? " · 分列" : " · 合列")
                : y,
            ]),
          selectedYear(),
        );
        year.onchange = () => {
          yearsBySource.set(key, Number(year.value));
          setLocalVersion();
        };
        act.append(year);
      }
      const suffix = () => (byYear ? "?year=" + selectedYear() : "");
      let fetchButton;
      if (s.urls.length)
        act.append(
          (fetchButton = button("下载", async () => {
            await request("/sources/" + key + "/fetch" + suffix(), {
              method: "POST",
            });
            $("message").textContent = s.label + "已提交采集";
            await refresh();
          })),
        );
      act.append(
        button("导入", () => {
          selectedUpload = key;
          selectedUploadYear = suffix();
          $("upload").value = "";
          $("upload").click();
        }),
      );
      const local = button("查看表", () =>
        openVersion(
          Number(local.dataset.rev),
          byYear ? selectedYear() : undefined,
        ),
      );
      function setLocalVersion() {
        purpose.textContent = questions[category(s, selectedYear())];
        const info = s.year_info?.[selectedYear()];
        if (info) {
          materials.replaceChildren(
            el(
              "span",
              info.industries +
                " 部门 · " +
                (info.split ? "区分国产和进口" : "未分国产和进口") +
                " · ",
            ),
          );
          const list = el("details");
          list.append(
            el("summary", "导入 ZIP 所需的 " + info.urls.length + " 份原件"),
          );
          for (const url of info.urls)
            list.append(link(url.split("/").at(-1), url), " ");
          materials.append(list);
        }
        const match = byYear
          ? catalog.versions.find(
              (x) => x.source === key && x.years.includes(selectedYear()),
            )
          : v;
        local.hidden = !match;
        local.dataset.rev = match?.id || "";
        collect.dataset.year = String(selectedYear());
        collect.disabled = !s.urls.length || Boolean(match);
        collect.title = collect.disabled
          ? match
            ? "该年份已经入库"
            : "该来源需要手工导入原始工作簿"
          : "选择后批量采集此年份";
        if (byYear) {
          if (s.year_pages)
            name.querySelector("a").href = s.year_pages[selectedYear()];
          const available = s.download_years.includes(selectedYear());
          fetchButton.hidden = !available;
          if (s.bundles) {
            const name = s.bundles[selectedYear()];
            const bundleYears = s.years.filter((y) => s.bundles[y] === name);
            const installed = new Set(
              catalog.versions
                .filter((x) => x.source === key)
                .flatMap((x) => x.years),
            );
            fetchButton.hidden =
              !available || bundleYears.every((y) => installed.has(y));
            fetchButton.textContent =
              "下载 " + bundleYears[0] + "-" + bundleYears.at(-1);
            fetchButton.title = "一次导入整包年份 · " + name;
          }
          state.textContent =
            selectedYear() +
            (match ? " 已入库" : available ? " 可下载" : " 可导入原表");
        }
        const latest = catalog.sources[key].latest_import;
        if (latest && !match)
          state.textContent += " · 最近导入" + (latest.status === "success" ? "成功" : "失败");
      }
      setLocalVersion();
      act.append(local);
      if (s.year_info) {
        const years = new Set(
          catalog.versions
            .filter((x) => x.source === key)
            .flatMap((x) => x.years),
        );
        const cell = el("td", dates);
        cell.append(
          el("small", "已入库 " + years.size + " / " + s.years.length + " 期"),
        );
        tr.append(selectCell, name, cell, state, act);
      } else tr.append(selectCell, name, el("td", dates), state, act);
      rows.push(tr);
    }
    $("coverage").replaceChildren(...rows);
    filterSources();
    refreshCollectionSummary();
    updateSelectionSummary();
    list(
      $("jobs"),
      catalog.jobs
        .map((j) => {
          const div = el("div");
          div.className = "record";
          div.append(
            el(
              "strong",
              catalog.sources[j.job_type.slice(4)]?.label +
                (j.payload?.year ? " · " + j.payload.year : ""),
            ),
            el("span", stateNames[j.status] || j.status),
            el("small", j.message || ""),
          );
          if (j.status === "running" && j.progress_total > 0) {
            const p = el("progress");
            p.max = j.progress_total;
            p.value = j.progress_current;
            div.append(p);
          }
          if (["failed", "interrupted", "cancelled"].includes(j.status))
            div.append(
              button("重试", async () => {
                await request(
                  "/sources/" +
                    j.job_type.slice(4) +
                    "/fetch" +
                    (j.payload?.year ? "?year=" + j.payload.year : ""),
                  {
                    method: "POST",
                  },
                );
                await refresh();
              }),
            );
          return div;
        })
        .concat(
          catalog.imports.map((r) => {
            const d = el("div");
            d.className = "record";
            d.append(
              el("strong", catalog.sources[r.source].label),
              el("span", "文件导入 · " + (stateNames[r.status] || r.status)),
              el(
                "small",
                r.filename + " · " + r.message + " · " + r.finished + " UTC",
              ),
            );
            return d;
          }),
        ),
      "尚无采集记录",
    );
    list(
      $("versions"),
      catalog.versions.map((v) => {
        const d = el("div");
        d.className = "record";
        const sha = el("details"),
          summary = el("summary", "原件校验值");
        sha.append(summary, el("small", v.sha));
        d.append(
          el(
            "strong",
            catalog.sources[v.source].label +
              " · " +
              v.years[0] +
              (v.years.length === 1 ? "" : "–" + v.years.at(-1)) +
              " · #" +
              v.id,
          ),
          el("small", v.acquired + " UTC"),
          sha,
          button("查看表", () => openVersion(v.id)),
          button("取回原件", () => getOriginal(v)),
        );
        return d;
      }),
      "尚无已入库版本",
    );
    clearTimeout(interval);
    if (catalog.jobs.some((j) => ["running", "queued"].includes(j.status)))
      interval = setTimeout(() => run(refresh), 2500);
    if (!$("analysis").hidden && $("viewer").hidden) await showVersions();
  }
  function openVersion(id, chosen) {
    $("collection").hidden = true;
    $("analysis").hidden = false;
    $("dataTab").setAttribute("aria-pressed", "false");
    $("analysisTab").setAttribute("aria-pressed", "true");
    return showVersions(id, chosen);
  }
  async function showVersions(id, chosen) {
    const vs = catalog.versions,
      empty = vs.length === 0;
    $("empty").hidden = !empty;
    $("viewer").hidden = empty;
    if (empty) return;
    setChoices(
      $("version"),
      vs.map((v) => [
        v.id,
        catalog.sources[v.source].label +
          (v.years.length === 1
            ? " · " + v.years[0]
            : " · " + v.years[0] + "–" + v.years.at(-1)) +
          " · #" +
          v.id,
      ]),
      id || $("version").value,
    );
    await showYears(chosen);
  }
  async function showYears(chosen) {
    const v = catalog.versions.find((v) => v.id === Number($("version").value));
    const annual = catalog.sources[v.source].year_pages;
    const years = annual
      ? Array.from(
          new Set(
            catalog.versions
              .filter((row) => row.source === v.source)
              .flatMap((row) => row.years),
          ),
        ).sort((a, b) => b - a)
      : [...v.years].reverse();
    setChoices(
      $("year"),
      years.map((y) => [y, y]),
      chosen ?? (annual ? v.years.at(-1) : $("year").value),
    );
    await load();
  }
  const path = () => "/versions/" + $("version").value + "/" + $("year").value;
  async function load() {
    const token = ++loadNumber;
    ++lengthNumber;
    clearTimeout(lengthPoll);
    $("lengthResult").replaceChildren();
    ++exportNumber;
    clearTimeout(exportPoll);
    ++detailNumber;
    const t = await json(path());
    if (token !== loadNumber) return;
    const previous = table;
    table = t;
    guide(t);
    const processing = t.basis === "china_processing";
    $("processView").hidden = !processing;
    $("processView").dataset.hidden = String(!processing);
    const world = t.basis === "world";
    $("domesticView").hidden = world || processing;
    $("domesticView").dataset.hidden = String(world || processing);
    $("domesticIndustry").hidden = world || processing;
    $("worldView").hidden = !world;
    $("worldView").dataset.hidden = String(!world);
    $("standardMode").disabled = processing;
    $("comparisonMode").disabled = processing || world;
    $("linkageAnalysisMode").disabled = processing || world;
    $("footprintMode").disabled = processing;
    $("environmentalMode").disabled = processing;
    $("sdaMode").disabled = processing;
    $("mrioComparisonMode").disabled = processing;
    if (processing) {
      viewMode = "detail";
      return openProcessing(t);
    }
    if (world) {
      if (viewMode === "comparison" || viewMode === "linkage") viewMode = "detail";
      const v = catalog.versions.find((row) => row.id === t.revision);
      $("references").replaceChildren(
        button("取回此版原表", () => getOriginal(v)),
        "　",
        link("查看发布来源", catalog.sources[v.source].homepage),
      );
      $("metadata").textContent = [
        catalog.sources[v.source].label,
        "国际协调表",
        t.year + " 年现价",
        t.unit,
        t.countries.length + " 个地区（含其余世界）",
        t.codes.length + " 个行业",
      ].join(" · ");
      const choices = t.countries
        .map((c) => [c, region(c)])
        .sort((a, b) => a[1].localeCompare(b[1], "zh"));
      if (t.eu.length) choices.unshift(["EU", "欧盟（当年末成员）"]);
      setChoices(
        $("origin"),
        choices,
        choices.some((x) => x[0] === $("origin").value)
          ? $("origin").value
          : "CN",
      );
      setChoices(
        $("destination"),
        choices,
        choices.some((x) => x[0] === $("destination").value)
          ? $("destination").value
          : "DE",
      );
      const sectorChoices = [
        ["ALL", "全部行业"],
        ...t.codes.map((c, i) => [c, c + " " + t.names[i]]),
      ];
      const prev = $("useSector").value;
      setChoices(
        $("useSector"),
        sectorChoices,
        sectorChoices.some((x) => x[0] === prev)
          ? prev
          : t.source === "adb"
            ? "c15"
            : "C29",
      );
      const economies = choices.filter(([code]) => code !== "EU");
      const keep = (id, items, fallback) => {
        const old = $(id).value;
        setChoices(
          $(id),
          items,
          items.some(([code]) => code === old) ? old : fallback,
        );
      };
      keep(
        "exporter",
        economies,
        economies.some(([code]) => code === "CN") ? "CN" : economies[0][0],
      );
      keep("exportSector", sectorChoices, t.source === "adb" ? "c15" : "C29");
      keep("lengthCountry", economies, $("exporter").value);
      keep(
        "lengthSector",
        sectorChoices.slice(1),
        t.source === "adb" ? "c15" : "C29",
      );
      configureAdvancedControls(t);
      await configureEnvironmentalControls(t);
      if ($("lengthPanel").open) run(showLengths);
      setExportPartners();
      if ($("exportPanel").open) run(showExports);
      await showPartners();
      setViewMode(viewMode);
      return;
    }
    $("metadata").textContent = [
      t.sheet,
      t.classification,
      t.price,
      "单位 " + t.unit,
      t.basis === "import_use"
        ? "已与 BEA 年度进口调节表核对"
        : "已核对 " + t.checks.columns + " 个行业投入合计",
    ].join(" · ");
    setChoices(
      $("industry"),
      t.codes.map((c, i) => [c, c + " " + t.names[i]]),
      previous?.classification === t.classification
        ? $("industry").value
        : null,
    );
    $("trendPanel").hidden = !t.has_imports && !t.verification;
    $("trendPanel").open = false;
    $("matrixHeading").textContent = t.matrix_scope + "矩阵";
    $("demand").value = "1";
    const v = catalog.versions.find(
        (row) => row.id === Number($("version").value),
      ),
      s = catalog.sources[v.source];
    const refs = $("references");
    refs.replaceChildren(button("取回此版原表", () => getOriginal(v)));
    if (s.kind === "yearbook") {
      refs.append(
        "　",
        link("表 3-21 · 中间使用", s.urls[0]),
        "　",
        link("表 3-22 · 最终使用", s.urls[1]),
      );
    } else
      refs.append(
        "　",
        link("查看发布来源", s.year_pages?.[$("year").value] || s.homepage),
      );
    const importsOnly = t.basis === "import_use";
    configureComparison(t);
    configureAdvancedControls(t);
    await configureEnvironmentalControls(t);
    $("linkageAnalysisMode").disabled = importsOnly;
    $("footprintMode").disabled = importsOnly;
    $("environmentalMode").disabled = importsOnly;
    $("sdaMode").disabled = importsOnly;
    if (importsOnly && viewMode === "linkage") viewMode = "detail";
    if (importsOnly && t.checks.partial_subtotals)
      $("metadata").textContent +=
        " · " + t.checks.partial_subtotals + " 个商品的已列金额未覆盖公布小计";
    $("flowRanks").hidden = importsOnly;
    $("finalPanel").hidden = importsOnly;
    $("linkagePanel").hidden = importsOnly || !t.has_domestic;
    if (!t.has_domestic) $("linkagePanel").open = false;
    $("importUse").hidden = !importsOnly;
    $("matrixNote").textContent = importsOnly
      ? "行是进口商品，列是使用行业。选择格子可核对金额。"
      : "行是供应行业，列是使用行业。颜色越深，金额绝对值越大。选择格子可查看金额。";
    const paged = Math.max(t.codes.length, t.row_codes.length) > 100;
    $("matrixRanges").hidden = !paged;
    if (paged) {
      for (const [id, codes] of [
        ["rowRange", t.row_codes],
        ["columnRange", t.codes],
      ]) {
        const choices = [];
        for (let index = 0; index < codes.length; index += 32)
          choices.push([
            index,
            codes[index] +
              " – " +
              codes[Math.min(index + 31, codes.length - 1)],
          ]);
        setChoices($(id), choices, 0);
      }
    }
    drawMatrix(t);
    await details();
    setViewMode(viewMode);
  }
  function drawMatrix(t) {
    const head = el("thead"),
      hr = el("tr");
    hr.append(el("th", "行 / 列"));
    const paged = !$("matrixRanges").hidden;
    const firstRow = paged ? Number($("rowRange").value) : 0;
    const firstCol = paged ? Number($("columnRange").value) : 0;
    const endCol = paged ? firstCol + 32 : t.codes.length;
    const endRow = paged ? firstRow + 32 : t.row_codes.length;
    for (const c of t.codes.slice(firstCol, endCol)) hr.append(el("th", c));
    head.append(hr);
    const body = el("tbody"),
      max = Math.log1p(
        t.matrix.reduce(
          (max, row) =>
            row.reduce((m, v) => Math.max(m, Math.abs(v || 0)), max),
          0,
        ),
      );
    for (let i = firstRow; i < Math.min(t.matrix.length, endRow); i++) {
      const row = t.matrix[i];
      const tr = el("tr"),
        label = el("th", t.row_codes[i]);
      label.title = t.row_names[i];
      tr.append(label);
      row.slice(firstCol, endCol).forEach((v, offset) => {
        const j = firstCol + offset;
        let desc =
          t.row_names[i] +
          " → " +
          t.names[j] +
          " · " +
          number(v) +
          " " +
          t.unit;
        const original = t.verification?.reported;
        if (original) {
          const reading = (origin) =>
            original[origin][i][j] == null
              ? "原表空白"
              : number(original[origin][i][j]);
          if (original.Domestic) {
            desc +=
              " · 国产 " +
              reading("Domestic") +
              " · 进口 " +
              reading("Imports") +
              " · 基本表 " +
              reading("Total");
          } else if (original.Total[i][j] == null)
            desc += " · 原表空白，按零参与合计";
        }
        const b = button("", () => {
          $("cell").textContent = desc;
          $("matrix").querySelector(".chosen")?.classList.remove("chosen");
          b.classList.add("chosen");
        });
        b.title = desc;
        b.setAttribute("aria-label", desc);
        const strength = max === 0 ? 0 : Math.log1p(Math.abs(v || 0)) / max;
        b.style.backgroundColor =
          v == null
            ? "#d4d6d7"
            : v < 0
              ? "rgba(164,71,32," + (0.08 + 0.85 * strength) + ")"
              : "rgba(0,107,96," + (0.04 + 0.91 * strength) + ")";
        const td = el("td");
        td.append(b);
        tr.append(td);
      });
      body.append(tr);
    }
    $("cell").textContent = "";
    $("matrix").replaceChildren(head, body);
  }
  function simpleTable(head, rows) {
    const t = el("table"),
      thead = el("thead"),
      hr = el("tr"),
      body = el("tbody");
    hr.append(...head.map((s) => el("th", s)));
    thead.append(hr);
    for (const r of rows) {
      const tr = el("tr");
      tr.append(...r.map((v) => el("td", v)));
      body.append(tr);
    }
    t.append(thead, body);
    return t;
  }
  const regionNames = new Intl.DisplayNames(["zh-CN"], { type: "region" });
  const region = (code) =>
    ({
      A2_X: "北美未列明地区",
      A7_X: "南美未列明地区",
      A9_X: "拉美及加勒比未列明地区",
      E_O: "其他欧洲",
      F4_X: "北非未列明地区",
      F6_X: "撒哈拉以南非洲未列明地区",
      O_O: "其他大洋洲",
      S2_X: "东亚未列明地区",
      S3_X: "西亚未列明地区",
      S4_X: "中亚未列明地区",
      S7_X: "南亚未列明地区",
      S8_X: "东南亚未列明地区",
    })[code] ||
    (code === "ROW"
      ? "其余世界"
      : code === "EU"
        ? "欧盟"
        : code.length === 2
          ? regionNames.of(code)
          : code);
  const finalLabels = {
    HFCE: "居民消费",
    F1: "居民消费",
    P3_S14: "居民消费",
    NPISH: "非营利机构消费",
    F2: "非营利机构消费",
    P3_S15: "非营利机构消费",
    GGFC: "政府消费",
    F3: "政府消费",
    P3_S13: "政府消费",
    GFCF: "固定资本形成",
    F4: "固定资本形成",
    P51G: "固定资本形成",
    INVNT: "存货变动",
    F5: "存货和贵重物品变动",
    P5M: "存货和贵重物品变动",
    DPABR: "居民在境外直接购买",
  };
  function openProcessing(t) {
    const v = catalog.versions.find((r) => r.id === t.revision);
    $("metadata").textContent = [
      catalog.sources[v.source].label,
      t.year + " 年现价",
      t.unit,
      t.codes.length + " 个行业",
    ].join(" · ");
    $("references").replaceChildren(
      button("取回此版原表", () => getOriginal(v)),
      "　",
      link("查看发布来源", catalog.sources[v.source].homepage),
    );
    const choices = [
      ["ALL", "全部境外伙伴"],
      ["EU", "欧盟（当年末成员）"],
      ...t.countries
        .map((c) => [c, region(c)])
        .sort((a, b) => a[1].localeCompare(b[1], "zh")),
    ];
    setChoices($("processPartner"), choices, $("processPartner").value);
    setChoices(
      $("processSector"),
      [
        ["ALL", "全部行业"],
        ...t.codes.map((code, i) => [code, code + " " + t.names[i]]),
      ],
      $("processSector").value,
    );
    return showProcessing();
  }
  function processSeries(series, t) {
    const box = el("section");
    const rows = simpleTable(
      ["年份", "出口额", "出口加工占比", "进口含量"],
      [],
    );
    rows.className = "process-years";
    for (const row of series) {
      const tr = el("tr"),
        name = el("td"),
        share = el("td");
      if (row.year === t.year) {
        tr.className = "active";
        name.append(el("strong", row.year));
      } else {
        name.append(
          button(row.year, () => showVersions(row.revision, row.year)),
        );
      }
      name.title = "版本 #" + row.revision;
      const bar = el("div");
      bar.className = "share-meter";
      if (row.processing_share != null) {
        const color = el("span");
        color.style.width =
          Math.max(0, Math.min(1, row.processing_share)) * 100 + "%";
        bar.append(color);
      }
      share.append(bar, el("span", pct(row.processing_share)));
      tr.append(
        name,
        el("td", number(row.exports)),
        share,
        el("td", pct(row.import_share)),
      );
      rows.tBodies[0].append(tr);
    }
    const wrap = el("div");
    wrap.className = "scroll";
    wrap.append(rows);
    box.append(
      el("h3", "历年对照"),
      wrap,
      el("small", "按当年现价计算。欧盟按各年年末成员汇总。"),
    );
    return box;
  }
  function processRanking(data) {
    const box = el("section"),
      wrap = el("div");
    wrap.className = "scroll process-rank";
    const grid = simpleTable(["出口行业", "出口加工额", "占该行业出口"], []);
    for (const r of data.sectors) {
      const tr = el("tr"),
        cell = el("td");
      if (r.code === data.sector) tr.className = "active";
      cell.append(
        button(r.code + " " + r.name, () => {
          $("processSector").value = r.code;
          $("processView").scrollIntoView({ block: "start" });
          return showProcessing();
        }),
      );
      tr.append(cell, el("td", number(r.processing)), el("td", pct(r.share)));
      grid.tBodies[0].append(tr);
    }
    wrap.append(grid);
    box.append(el("h3", "按出口加工额选行业"), wrap);
    return box;
  }
  let processingNumber = 0;
  async function showProcessing() {
    const t = table,
      serial = ++processingNumber,
      base = path();
    const sector = $("processSector").value,
      partner = $("processPartner").value;
    const target = $("processResult");
    const active = () =>
      serial === processingNumber &&
      t === table &&
      base === path() &&
      base === "/versions/" + t.revision + "/" + t.year;
    if (!active() || t.basis !== "china_processing") return;
    target.replaceChildren(el("p", "正在核对分组与年份…"));
    let data;
    try {
      data = await json(
        base + "/processing?" + new URLSearchParams({ sector, partner }),
      );
    } catch (error) {
      if (active()) target.textContent = error.message;
      return;
    }
    if (!active()) return;
    const { cn1, cn2, total, processing_share: share } = data;
    const intro = el("div");
    intro.className = "process-top";
    intro.append(
      el(
        "h3",
        t.year +
          " 年 · " +
          $("processSector").selectedOptions[0].textContent +
          " · " +
          $("processPartner").selectedOptions[0].textContent,
      ),
      el(
        "strong",
        share == null ? "无正出口额，未计算占比" : "出口加工占比 " + pct(share),
      ),
    );
    const main = el("section");
    const groups = [cn1, cn2, total];
    const fields = [
      ["出口额", "exports"],
      ["中间品出口", "intermediate"],
      ["最终品出口", "final"],
      ["进口含量", "import_share"],
      ["直接进口投入", "direct"],
      ["间接进口投入", "indirect"],
      ["国内增加值", "value_added"],
      ["产品净税", "taxes"],
      ["核对差额", "residual"],
    ];
    const grid = simpleTable(
      ["百万美元", "非出口加工", "出口加工", "合计"],
      fields.map(([name, key]) => [
        name,
        ...groups.map((g) =>
          key === "import_share"
            ? pct(g[key])
            : key === "residual"
              ? g[key].toFixed(6)
              : number(g[key]),
        ),
      ]),
    );
    grid.className = "process-figures";
    const wrap = el("div");
    wrap.className = "scroll";
    wrap.append(grid);
    main.append(
      intro,
      wrap,
      el(
        "p",
        "CN1 涵盖除出口加工以外的生产活动，口径宽于海关一般贸易。CN2 为出口加工活动。",
      ),
    );
    const split = el("div");
    split.className = "process-layout";
    split.append(main, processRanking(data));
    const note = el("details");
    const coord = sector === "ALL" ? "全部行业" : sector;
    const idx =
      partner === "ALL"
        ? "所有境外地区"
        : partner === "EU"
          ? "欧盟 " + data.members.length + " 个成员"
          : t.source_codes[t.countries.indexOf(partner)];
    note.append(
      el("summary", "计算口径与原表核对"),
      el(
        "p",
        "原表 " +
          t.member +
          "。供应行 CN1、CN2 的" +
          coord +
          "，使用列取" +
          idx +
          "的生产投入和最终用途。墨西哥的 MX1、MX2 合并计算，境内两组间供货不算出口。",
      ),
      el(
        "p",
        "出口加工占比为 CN2 出口额占两组出口额的比例。进口含量为直接及间接进口投入占出口额的比例。两组分别按本行业的平均投入结构估计，各伙伴使用相同系数。",
      ),
      el(
        "p",
        "核对差额为出口额减去直接和间接进口投入、国内增加值及产品净税。原表使用侧独立核对的最大出口差额为 " +
          t.checks.export_max.toFixed(6) +
          " 百万美元。",
      ),
      el("small", "年度 CSV · SHA-256 " + t.member_sha),
      link(
        t.source === "icio-cn-2026"
          ? "OECD ICIO 2026 · 扩展表格式说明"
          : "OECD ICIO 2021 · 数据说明和地区定义",
        t.source === "icio-cn-2026"
          ? "https://webfs-sti.oecd.org/files/STI-PIE/ICIO/2026/ReadMe_ICIO_extended.xlsx"
          : "https://doi.org/10.1787/71ada7d2-en",
      ),
    );
    target.replaceChildren(split, note);
    if (t.source === "icio-cn-2026")
      target.prepend(
        el(
          "p",
          "本表按文件名识别年份，已核对表内合计。尚未比对官方文件指纹。历年对照仅用 2026 版。",
        ),
      );
    if (data.series.length > 1) target.append(processSeries(data.series, t));
  }
  for (const id of ["processSector", "processPartner"])
    $(id).onchange = () => run(showProcessing);
  let lengthPoll,
    lengthNumber = 0;
  const lengthValue = (v) => (v == null ? "—" : v.toFixed(3));
  const positionName = (value) => {
    if (value == null) return "缺少双向数据";
    if (Math.abs(value - 1) < 0.0005) return "接近 1";
    return value > 1 ? "相对偏上游" : "相对偏下游";
  };
  function lengthOverview(d, row) {
    const f = row.forward,
      b = row.backward;
    const box = el("section");
    const header = el("div");
    header.className = "length-head";
    header.append(
      el("h3", region(d.country) + " · " + d.industry + " · " + row.year),
      el(
        "strong",
        "跨境上游度 " +
          lengthValue(row.position) +
          "　" +
          positionName(row.position),
      ),
    );
    const legend = el("div");
    legend.className = "length-key";
    legend.append(el("span", "本地环节"), el("span", "境外环节"));
    box.append(header, legend);
    const maxLength = Math.max(f.gvc || 0, b.gvc || 0, 1);
    for (const [name, metrics] of [
      ["前向 · 从本行业到最终使用", f],
      ["后向 · 从初始投入到本行业最终产品", b],
    ]) {
      const line = el("div");
      line.className = "length-row";
      line.append(el("span", name));
      if (metrics.gvc == null) {
        line.append(el("small", metrics.reason));
      } else {
        const track = el("div");
        track.className = "length-track";
        track.setAttribute("aria-hidden", "true");
        for (const value of [metrics.home, metrics.abroad]) {
          const part = el("span");
          part.style.width = (100 * value) / maxLength + "%";
          track.append(part);
        }
        line.append(track, el("strong", lengthValue(metrics.gvc) + " 个环节"));
      }
      box.append(line);
    }
    const detail = el("details");
    const rows = [
      ["全部生产 · 平均环节数", "total"],
      ["其中发生在境外的环节", "total_abroad"],
      ["跨境生产 · 平均环节数", "gvc"],
      ["其中发生在本地的环节", "home"],
      ["其中发生在境外的环节", "abroad"],
      ["中间品平均跨境次数", "crossings"],
      ["跨境前的生产环节", "before"],
      ["跨境后的生产环节", "after"],
    ];
    detail.append(
      el("summary", "全部生产、跨境次数与计算口径"),
      simpleTable(
        ["范围", "前向", "后向"],
        rows.map(([name, key]) => [
          name,
          lengthValue(f[key]),
          lengthValue(b[key]),
        ]),
      ),
      el(
        "p",
        "环节数包含本行业。跨境生产只统计有中间品跨境的路径。前向以首次出境为界，后向以最后一次入境为界。回国加工计为本地环节。",
      ),
      el(
        "p",
        "跨境上游度等于跨境前向长度除以后向长度。大于 1 表示相对偏上游，小于 1 表示相对偏下游。增加值权重不含原表单列的净税和估价调整。",
      ),
      link(
        "查看 Wang 等人的生产长度与位置方法",
        "https://www.nber.org/papers/w23261",
      ),
    );
    const footer = el("div");
    footer.className = "length-values";
    for (const [title, key] of [
      ["本地", "home"],
      ["境外", "abroad"],
    ]) {
      footer.append(
        el(
          "span",
          title +
            "　前向 " +
            lengthValue(f[key]) +
            "　后向 " +
            lengthValue(b[key]),
        ),
      );
    }
    if (f.gvc != null || b.gvc != null) box.append(footer);
    box.append(detail);
    return box;
  }
  async function showLengths() {
    clearTimeout(lengthPoll);
    const serial = ++lengthNumber,
      base = path();
    const target = $("lengthResult");
    const current = () =>
      serial === lengthNumber &&
      table?.basis === "world" &&
      base === path() &&
      base === "/versions/" + table.revision + "/" + table.year &&
      $("lengthPanel").open &&
      !$("analysis").hidden;
    if (!current()) return;
    const params = new URLSearchParams({
      country: $("lengthCountry").value,
      sector: $("lengthSector").value,
    });
    let d;
    try {
      d = await json(base + "/production-length?" + params);
    } catch (e) {
      if (current()) target.textContent = e.message;
      return;
    }
    if (!current()) return;
    const active = d.series.find(
      (r) => r.revision === d.revision && r.year === d.year,
    );
    const pending = (r) => ["queued", "running"].includes(r.state);
    const action = (r) => {
      if (pending(r)) return el("span", stateNames[r.state] + "…");
      if (r.state === "incompatible") return el("span", r.message);
      const start = button(
        (r.state === "unprepared" ? "计算" : "重新计算") + " " + r.year + " 年",
        async () => {
          start.disabled = true;
          try {
            await request(
              "/versions/" +
                r.revision +
                "/" +
                r.year +
                "/production-length/build",
              { method: "POST" },
            );
          } finally {
            start.disabled = false;
          }
          if (current()) await showLengths();
        },
      );
      const node = el("span");
      node.append(start);
      if (r.message) node.append(el("small", " " + r.message));
      return node;
    };
    if (active.state === "ready")
      target.replaceChildren(lengthOverview(d, active));
    else
      target.replaceChildren(
        el("p", "按已保存的年度原表计算全部经济体和行业，可离开页面后再查看。"),
        action(active),
      );
    if (d.series.length > 1) {
      const wrap = el("div");
      wrap.className = "scroll";
      const grid = simpleTable(
        ["年份与版本", "前向长度", "后向长度", "上游度"],
        [],
      );
      grid.className = "length-series";
      for (const row of d.series) {
        const tr = el("tr");
        const label = el("td", row.year + " · #" + row.revision);
        if (row === active) tr.className = "this-year";
        label.title = row.filename + " · SHA-256 " + row.sha;
        if (d.source === "adb")
          label.append(
            el("small", row.filename.split("_").pop().replace(".xlsx", "")),
          );
        tr.append(label);
        if (row.state === "ready") {
          tr.append(
            el("td", lengthValue(row.forward.gvc)),
            el("td", lengthValue(row.backward.gvc)),
            el("td", lengthValue(row.position)),
          );
          if (row.position == null)
            label.append(
              el("small", row.forward.reason || row.backward.reason),
            );
        } else {
          const cell = el("td");
          cell.colSpan = 3;
          cell.append(
            row === active
              ? el("span", stateNames[row.state] || "待计算")
              : action(row),
          );
          tr.append(cell);
        }
        grid.tBodies[0].append(tr);
      }
      wrap.append(grid);
      target.append(
        el("h3", "同源年度对照 · 跨境生产"),
        wrap,
        el("small", "按当年现价计算。价格变化和原表修订都会影响比较。"),
      );
    } else {
      target.append(el("p", "再导入同一来源的其他年度表，即可在此对照。"));
    }
    if (d.series.some(pending))
      lengthPoll = setTimeout(() => run(showLengths), 1600);
  }
  function changeLength() {
    $("lengthResult").textContent = "";
    run(showLengths);
  }
  $("lengthPanel").ontoggle = changeLength;
  $("lengthCountry").onchange = changeLength;
  $("lengthSector").onchange = changeLength;
  let exportNumber = 0,
    exportPoll;
  function setExportPartners() {
    const choices = [["ALL", "全部境外伙伴"]];
    if (table.eu.length) choices.push(["EU", "欧盟（境外成员）"]);
    choices.push(
      ...table.countries
        .filter((c) => c !== $("exporter").value)
        .map((c) => [c, region(c)])
        .sort((a, b) => a[1].localeCompare(b[1], "zh")),
    );
    setChoices($("exportPartner"), choices, $("exportPartner").value || "ALL");
  }
  async function showExports() {
    clearTimeout(exportPoll);
    const serial = ++exportNumber;
    if (
      !table ||
      table.basis !== "world" ||
      !$("exportPanel").open ||
      $("analysis").hidden
    )
      return;
    const target = $("exportResult");
    const base = path() + "/export-content";
    const current = () =>
      serial === exportNumber &&
      base === path() + "/export-content" &&
      !$("analysis").hidden &&
      $("exportPanel").open;
    const q = new URLSearchParams({
      exporter: $("exporter").value,
      sector: $("exportSector").value,
      partner: $("exportPartner").value,
    });
    let d;
    try {
      d = await json(base + "?" + q);
    } catch (e) {
      if (current()) target.textContent = e.message;
      return;
    }
    if (!current()) return;
    if (d.state !== "ready") {
      if (["queued", "running"].includes(d.state)) {
        target.textContent =
          d.state === "queued"
            ? "年度分解已排队…"
            : "正在从已入库原表计算各行业和伙伴…";
        exportPoll = setTimeout(() => run(showExports), 1500);
      } else {
        const start = button("计算本年度分解", async () => {
          start.disabled = true;
          try {
            await request(base + "/build", { method: "POST" });
          } finally {
            start.disabled = false;
          }
          if (current()) await showExports();
        });
        const status =
          d.state === "unprepared"
            ? "首次计算后可直接切换行业和伙伴。"
            : (stateNames[d.state] || d.state) +
              " · " +
              (d.message || "可重新计算");
        target.replaceChildren(el("p", status), start);
      }
      return;
    }
    const u = d.unit;
    const area = region(d.exporter);
    const title =
      area +
      " · " +
      (d.sector === "ALL"
        ? "全部行业"
        : table.names[table.codes.indexOf(d.sector)]) +
      " → " +
      (d.partner === "ALL" ? "全部境外伙伴" : region(d.partner));
    const audit = el("details");
    const gap = new Intl.NumberFormat("zh-CN", {
      maximumSignificantDigits: 5,
    }).format(d.difference);
    audit.append(
      el("summary", "核对原表与计算口径"),
      el(
        "p",
        "在原表中取出口经济体的供应行业行，加总所选境外伙伴的中间使用列和最终用途列。",
      ),
      simpleTable(
        ["原表核对", u],
        [
          ["中间品出口", number(d.intermediate_exports)],
          ["最终品出口", number(d.final_exports)],
          ["原表总出口", number(d.gross_exports)],
          ["全部分项加总", number(d.sum_components)],
          ["差额（原表减分项）", gap],
          ["本次容差", number(d.tolerance)],
        ],
      ),
      el(
        "p",
        "行业按出口产品的生产部门划分。首个贸易伙伴按货物流向确定，最终吸收地可在第三国。重复计算表示生产链多次跨境时重复计入的增加值。",
      ),
      link(
        "Wang、Wei 与 Zhu 双边行业分解方法",
        "https://www.nber.org/papers/w19677",
      ),
    );
    target.replaceChildren(
      el("h3", title),
      el(
        "p",
        "原表总出口 " +
          number(d.gross_exports) +
          " " +
          u +
          " · " +
          (d.balanced ? "分项核对通过" : "差额超过容差，请复核"),
      ),
      simpleTable(
        ["出口构成", "金额（" + u + "）", "每 100 单位出口"],
        d.components.map((c) => [
          c.label,
          number(c.amount),
          c.per_100 == null ? "—" : number(c.per_100),
        ]),
      ),
      audit,
    );
  }
  $("exportPanel").ontoggle = () => run(showExports);
  $("exporter").onchange = () => {
    setExportPartners();
    run(showExports);
  };
  for (const id of ["exportSector", "exportPartner"])
    $(id).onchange = () => run(showExports);
  async function showPartners() {
    const token = ++detailNumber;
    const output = $("worldResults");
    output.textContent = "正在读取所选地区…";
    const q = new URLSearchParams({
      origin: $("origin").value,
      destination: $("destination").value,
      sector: $("useSector").value,
    });
    let d;
    try {
      d = await json(path() + "/partners?" + q);
    } catch (e) {
      if (token === detailNumber) output.textContent = e.message;
      return;
    }
    if (token !== detailNumber) return;
    const a = region(d.origin),
      b = region(d.destination),
      unit = d.unit;
    const industry =
      d.sector === "ALL"
        ? "全部行业"
        : table.names[table.codes.indexOf(d.sector)];
    const ranks = (title, headers, rows, open = false) => {
      const panel = el("details"),
        box = el("div");
      panel.open = open;
      box.className = "rank";
      box.append(simpleTable(headers, rows));
      panel.append(el("summary", title), box);
      return panel;
    };
    const metric = (label, value) => {
      const div = el("div");
      div.className = "metric";
      div.append(
        el("small", label),
        el("strong", number(value)),
        el("small", unit),
      );
      return div;
    };
    const totals = el("div");
    totals.className = "metrics";
    totals.append(
      metric(
        a + "供应给" + b + " · " + industry + "的中间投入",
        d.intermediate,
      ),
    );
    output.replaceChildren(
      el("h3", b + "的行业采购"),
      totals,
      ranks(
        a + "各供应行业",
        ["行业", "中间投入（" + unit + "）"],
        d.inputs.map((r) => [r.code + " " + r.name, number(r.amount)]),
        true,
      ),
      ranks(
        "全部来源地区（含本地采购）",
        ["供应地", unit, "占该行业全部中间投入"],
        d.partners.map((r) => [
          region(r.country),
          number(r.amount),
          pct(r.share),
        ]),
      ),
    );
    const provenance = el("details");
    const coords = d.coordinates;
    provenance.append(
      el("summary", "在原表中定位中间投入"),
      el(
        "p",
        "表头格式为" +
          coords.layout +
          "。从 " +
          coords.row_regions.join("、") +
          " 的供应行业行，读到 " +
          coords.column_regions.join("、") +
          " 的 " +
          (d.sector === "ALL"
            ? "全部中间使用行业列"
            : coords.column_sectors.join("、") + " 列") +
          "。行业行编码见上表。",
      ),
    );
    output.append(provenance);
    const absorption = el("div");
    absorption.className = "metrics";
    absorption.append(
      metric(a + "直接供给" + b + "最终用途的产品和服务", d.final_sales),
      metric(b + "最终需求吸收的" + a + "增加值", d.value_added),
    );
    output.append(
      el("h3", b + "全部行业的最终需求"),
      absorption,
      el(
        "p",
        "直接供给按最终用途原表加总。增加值沿全球生产链追溯，包括经第三地加工的投入。两项口径有重叠，分别阅读。",
      ),
      ranks(
        "直接供给的用途明细",
        ["最终用途", unit],
        Object.entries(d.final).map(([k, v]) => [
          k + " " + (finalLabels[k] || k),
          number(v),
        ]),
      ),
      ranks(
        "增加值的来源行业",
        ["行业", unit],
        Object.entries(d.value_by_sector)
          .sort((a, b) => b[1] - a[1])
          .map(([k, v]) => [
            k + " " + table.names[table.codes.indexOf(k)],
            number(v),
          ]),
      ),
    );
  }
  let linkageNumber = 0;
  async function showLinkages() {
    const serial = ++linkageNumber,
      selection = detailNumber;
    const result = $("linkageResult"),
      hint = $("linkageHint");
    result.replaceChildren();
    if (!table || !$("linkagePanel").open) return;
    $("demandForm").hidden = !table.has_domestic;
    $("demandUnit").textContent = "（" + table.unit + "）";
    if (!table.has_domestic) {
      hint.textContent =
        "本表没有单列国产中间投入。选择区分国产与进口的表可计算产业带动。";
      return;
    }
    if (!$("demandForm").reportValidity()) return;
    hint.textContent = "正在核对投入系数…";
    const base =
      path() + "/industry/" + encodeURIComponent($("industry").value);
    let d;
    try {
      d = await json(
        base + "/linkages?demand=" + encodeURIComponent($("demand").value),
      );
    } catch (e) {
      if (serial === linkageNumber && selection === detailNumber)
        hint.textContent = e.message;
      return;
    }
    if (
      serial !== linkageNumber ||
      selection !== detailNumber ||
      !$("linkagePanel").open
    )
      return;
    if (!d.available) {
      hint.textContent = d.reason;
      return;
    }
    hint.textContent =
      "按该年投入结构估算。新增需求、第一轮采购和后续采购共同组成国内总产出。金额单位为" +
      d.unit +
      "。";
    result.append(
      simpleTable(
        [
          "新增需求",
          "第一轮国内采购",
          "后续国内采购",
          "国内总产出",
          "产出乘数",
        ],
        [
          [
            number(d.demand),
            number(d.first),
            number(d.later),
            number(d.total),
            number(d.multiplier),
          ],
        ],
      ),
    );
    if (d.benchmark) {
      const b = d.benchmark;
      const check = el("details");
      check.className = "dosm-proof";
      check.append(
        el(
          "summary",
          "与马来西亚统计局 T9 核对 · 公布乘数 " +
            b.published_multiplier.toFixed(6),
        ),
        el(
          "p",
          "本行业乘数来自 T9 对应列的合计，复算差额 " +
            b.difference.toExponential(2) +
            "。",
        ),
        el(
          "p",
          "T8 国产直接消耗系数和 T9 国内逆矩阵各核对 " +
            b.cells_per_matrix.toLocaleString("zh-CN") +
            " 个单元格。最大绝对差分别为 " +
            b.coefficient_error.toExponential(2) +
            " 和 " +
            b.inverse_error.toExponential(2) +
            "。",
        ),
      );
      result.append(check);
    }
    const ranks = el("details");
    ranks.append(el("summary", "查看各行业带动金额"));
    const box = el("div");
    box.className = "rank";
    box.append(
      simpleTable(
        ["行业", "初始需求", "第一轮", "后续", "合计"],
        d.industries.map((r) => [
          r.name,
          number(r.initial),
          number(r.first),
          number(r.later),
          number(r.total),
        ]),
      ),
    );
    ranks.append(box);
    result.append(ranks);
    result.append(el("h3", "本行业实际出口中的进口投入"));
    if (d.exports) {
      const e = d.exports;
      result.append(
        simpleTable(
          [
            "本国产品出口额",
            "直接进口投入",
            "间接进口投入",
            "进口投入合计",
            "占出口额",
          ],
          [
            [
              number(e.base),
              number(e.direct),
              number(e.indirect),
              number(e.total),
              pct(e.share),
            ],
          ],
        ),
      );
      result.append(
        el(
          "p",
          d.benchmark
            ? "出口额取自 T6 的国产品出口，排除 T7 的进口品再出口。进口含量按本产品当年平均投入结构估算，与上方情景金额无关。"
            : "采用该行业平均投入结构，出口额取自原表的国产最终用途。此项不随上方的情景金额变化。",
        ),
      );
    } else result.append(el("p", d.export_reason));
  }
  async function details() {
    const code = $("industry").value,
      token = ++detailNumber,
      t = table;
    ++linkageNumber;
    $("linkageResult").replaceChildren();
    $("linkageHint").textContent = "";
    const d = await json(path() + "/industry/" + encodeURIComponent(code));
    if (token !== detailNumber) return;
    $("industryName").textContent = t.names[t.codes.indexOf(code)];
    if (d.source_name && d.source_name !== $("industryName").textContent)
      $("industryName").append(el("small", d.source_name));
    $("metrics").replaceChildren();
    if (d.basis === "import_use") {
      $("metrics").append(
        el(
          "p",
          "已列进口中间投入合计　" +
            number(d.listed_total) +
            " " +
            t.unit +
            " · " +
            d.listed +
            " 项商品有金额",
        ),
      );
      $("importProducts").replaceChildren(
        simpleTable(
          ["商品代码", "进口商品", "金额", "原表位置"],
          d.products.map((r) => [r.code, r.name, number(r.amount), r.cell]),
        ),
      );
      if ($("trendPanel").open) await trend();
      return;
    }
    for (const [label, k] of [
      ["总产出", "go"],
      ["中间投入", "ii"],
      ["增加值", "va"],
      ["进口投入占中间投入", "import_share"],
    ]) {
      const div = el("div");
      div.className = "metric";
      div.append(
        el("small", label),
        el(
          "strong",
          k === "import_share"
            ? t.has_imports
              ? pct(d[k])
              : "未分国产与进口"
            : number(d[k]),
        ),
        el("small", d.total_cells[k] || ""),
      );
      $("metrics").append(div);
    }
    for (const [id, items] of [
      ["up", d.suppliers],
      ["down", d.buyers],
    ]) {
      const box = el("div");
      box.className = "rank";
      const columns = ["行业", "金额", "份额"];
      if (id === "up") columns.push("直接消耗系数");
      columns.push("原表位置");
      box.append(
        simpleTable(
          columns,
          items.map((r) => {
            const values = [r.name, number(r.amount), pct(r.share)];
            if (id === "up")
              values.push(
                r.coefficient == null ? "—" : r.coefficient.toFixed(4),
              );
            return [...values, r.cell];
          }),
        ),
      );
      $(id).replaceChildren(box);
    }
    $("final").replaceChildren(
      simpleTable(
        ["产地", "用途", "金额"],
        Object.entries(d.final).flatMap(([o, group]) =>
          Object.entries(group).map(([k, v]) => [
            titles[o],
            d.source_name && k === "CONS_h"
              ? "私人消费"
              : d.source_name && o === "Imports" && k === "EXP"
                ? "进口品再出口"
                : titles[k] || k,
            number(v),
          ]),
        ),
      ),
    );
    if ($("linkagePanel").open) await showLinkages();
    if ($("trendPanel").open) await trend();
  }
  async function trend() {
    if (!$("trendPanel").open) return;
    const token = detailNumber,
      rows = await json(
        "/versions/" +
          $("version").value +
          "/trend/" +
          encodeURIComponent($("industry").value) +
          "?reference_year=" +
          encodeURIComponent($("year").value),
      );
    if (token === detailNumber && table.verification && !table.has_domestic) {
      $("trend").replaceChildren(
        el("p", "只列已入库且分组一致的年份，金额按当年价格计算。"),
        simpleTable(
          ["年份", "总产出（" + table.unit + "）"],
          rows.map((r) => [r.year, number(r.go)]),
        ),
      );
      return;
    }
    if (token === detailNumber && table.basis === "import_use") {
      $("trend").replaceChildren(
        simpleTable(
          ["年份", "已列进口投入合计（" + table.unit + "）", "有金额的商品数"],
          rows.map((r) => [r.year, number(r.listed_total), r.listed]),
        ),
      );
      return;
    }
    if (token === detailNumber)
      $("trend").replaceChildren(
        simpleTable(
          [
            "年份",
            "总产出（" + table.unit + "）",
            "进口投入占中间投入",
            "国内产出乘数",
            "进口投入占出口额",
            "口径说明",
          ],
          rows.map((r) => [
            r.revision ? r.year + " · #" + r.revision : r.year,
            number(r.go),
            pct(r.import_share),
            number(r.multiplier),
            pct(r.export_share),
            r.reason || "",
          ]),
        ),
        ...(table.verification
          ? [
              el(
                "p",
                "只列已入库且分组一致的年份。2023 年采用 20 部门分类，与 2017、2020 年的 17 部门分开显示。",
              ),
            ]
          : []),
      );
  }
  function renderGrid(target, columns, rows) {
    const head = el("thead"), hr = el("tr"), body = el("tbody");
    hr.append(...columns.map((column) => el("th", column)));
    head.append(hr);
    for (const row of rows) {
      const tr = el("tr");
      tr.append(...row.map((value) => el("td", value == null ? "" : String(value))));
      body.append(tr);
    }
    target.replaceChildren(head, body);
  }
  function standardRows(data) {
    return data.values.map((row, index) => [
      data.rows[index]?.label || String(data.row_start + index),
      ...row.map((value) => number(value)),
    ]);
  }
  let standardNumber = 0;
  async function showStandard() {
    if (!table || $("standardMode").disabled) return;
    const serial = ++standardNumber;
    const size = Number($("standardPageSize").value) || 32;
    const params = new URLSearchParams({
      kind: $("standardKind").value,
      row_start: $("standardRowStart").value || "0",
      column_start: $("standardColumnStart").value || "0",
      row_limit: String(size),
      column_limit: String(size),
    });
    $("standardHint").textContent = "正在调用 pymrio 生成标准矩阵…";
    try {
      const data = await json(path() + "/standard?" + params);
      if (serial !== standardNumber || !table) return;
      const summary = data.summary;
      $("standardSummary").replaceChildren(
        metricCard("行业维度", summary.shape.industries, "标准 IOSystem"),
        metricCard("最终需求列", summary.shape.final_demand, "保留原始分类"),
        metricCard("总产出", number(summary.output_total), summary.unit),
        metricCard("最大技术系数", summary.technical_coefficient_max.toFixed(4), "A 矩阵"),
        metricCard("乘数范围", `${summary.multiplier_min.toFixed(3)} – ${summary.multiplier_max.toFixed(3)}`, "L 矩阵列和"),
      );
      const columns = ["供应行 / 使用列", ...data.columns.map((column) => column.label)];
      renderGrid($("standardMatrix"), columns, standardRows(data));
      const endRow = Math.min(data.shape[0], data.row_start + data.values.length);
      const endColumn = Math.min(data.shape[1], data.column_start + (data.values[0]?.length || 0));
      $("standardHint").textContent = `pymrio ${summary.backend.version} · ${data.matrix} · 显示行 ${data.row_start + 1}–${endRow}，列 ${data.column_start + 1}–${endColumn}，单位 ${data.unit}`;
    } catch (error) {
      if (serial === standardNumber) $("standardHint").textContent = error.message;
    }
  }
  function selectedValues(id) {
    return [...$(id).selectedOptions].map((option) => option.value);
  }
  function selectMultiple(id, values) {
    const wanted = new Set(values.map((value) => String(value)));
    for (const option of $(id).options)
      option.selected = wanted.has(String(option.value));
  }
  function configureComparison(t) {
    const version = catalog.versions.find(
      (item) => item.id === Number($("version").value),
    );
    const source = catalog.sources[version.source];
    const years = source.year_pages
      ? Array.from(
          new Set(
            catalog.versions
              .filter((item) => item.source === version.source)
              .flatMap((item) => item.years),
          ),
        ).sort((a, b) => b - a)
      : [...version.years].sort((a, b) => b - a);
    const oldYears = new Set(selectedValues("comparisonYears"));
    setChoices(
      $("comparisonYears"),
      years.map((year) => [year, year]),
    );
    const yearsToSelect = oldYears.size
      ? years.filter((year) => oldYears.has(String(year)))
      : years.slice(0, Math.min(8, years.length));
    selectMultiple("comparisonYears", yearsToSelect);
    const oldCodes = new Set(selectedValues("comparisonCodes"));
    setChoices(
      $("comparisonCodes"),
      t.codes.map((code, index) => [code, code + " " + t.names[index]]),
    );
    const codesToSelect = oldCodes.size
      ? t.codes.filter((code) => oldCodes.has(code))
      : t.codes.slice(0, Math.min(3, t.codes.length));
    selectMultiple("comparisonCodes", codesToSelect);
    if (t.basis === "import_use") $("comparisonMetric").value = "ii";
    const domesticOption = [...$("linkageBasis").options].find(
      (option) => option.value === "domestic",
    );
    domesticOption.disabled = !t.has_domestic;
    if (!t.has_domestic && $("linkageBasis").value === "domestic")
      $("linkageBasis").value = "total";
  }
  function sourceYearsFor(t) {
    const version = catalog.versions.find(
      (item) => item.id === Number($("version").value),
    );
    return Array.from(
      new Set(
        catalog.versions
          .filter((item) => item.source === version.source)
          .flatMap((item) => item.years),
      ),
    ).sort((a, b) => a - b);
  }
  function configureAdvancedControls(t) {
    const years = sourceYearsFor(t);
    setChoices(
      $("sdaYearA"),
      years.map((year) => [year, year]),
      years[0],
    );
    setChoices(
      $("sdaYearB"),
      years.map((year) => [year, year]),
      years.at(-1),
    );
    const sectors = [["ALL", "全部行业"], ...t.codes.map((code, index) => [code, code + " " + t.names[index]])];
    setChoices($("footprintSector"), sectors, $("industry").value || "ALL");
    setChoices($("sdaSector"), sectors, $("industry").value || "ALL");
    const countries = (t.countries || []).map((country) => [country, region(country)]);
    const countryChoices = countries.length ? countries : [["CN", "中国"]];
    setChoices($("footprintCountry"), countryChoices, $("destination").value || "CN");
    setChoices($("mrioCountry"), countryChoices, $("destination").value || "CN");
    setChoices($("mrioSector"), sectors, $("useSector").value || "ALL");
    $("footprintCountryLabel").hidden = !t.countries;
    const worldTable = Boolean(t.countries);
    const foreignOption = [...$("sdaMetric").options].find((option) => option.value === "foreign_output");
    const importedOption = [...$("sdaMetric").options].find((option) => option.value === "imported_inputs");
    foreignOption.disabled = !worldTable;
    importedOption.disabled = worldTable;
    if (worldTable && $("sdaMetric").value === "imported_inputs") $("sdaMetric").value = "foreign_output";
    if (!worldTable && $("sdaMetric").value === "foreign_output") $("sdaMetric").value = "output";
    const mrioChoices = [];
    const seen = new Set();
    for (const version of catalog.versions) {
      const source = catalog.sources[version.source];
      if (!source || !["icio", "figaro", "adb"].includes(source.kind)) continue;
      for (const year of version.years) {
        const key = version.source + ":" + year;
        if (seen.has(key)) continue;
        seen.add(key);
        mrioChoices.push([key, source.label + " · " + year]);
      }
    }
    setChoices($("mrioEntries"), mrioChoices);
    const current = t.source && mrioChoices.some(([key]) => key === t.source + ":" + t.year) ? [t.source + ":" + t.year] : [];
    selectMultiple("mrioEntries", current.length ? current : mrioChoices.slice(0, Math.min(3, mrioChoices.length)).map(([key]) => key));
    $("mrioComparisonMode").disabled = mrioChoices.length < 1;
  }
  async function configureEnvironmentalControls(t) {
    const sectors = [["ALL", "全部行业"], ...t.codes.map((code, index) => [code, code + " " + t.names[index]])];
    setChoices($("environmentalSector"), sectors, $("industry").value || "ALL");
    const countries = (t.countries || []).map((country) => [country, region(country)]);
    setChoices($("environmentalCountry"), countries.length ? countries : [["CN", "中国"]], $("destination").value || "CN");
    $("environmentalCountryLabel").hidden = !t.countries;
    try {
      const data = await json(path() + "/satellite");
      const account = data.accounts?.[0];
      const indicators = account ? Object.entries(account.indicators).map(([key, value]) => [key, key + " · " + value.unit]) : [];
      setChoices($("environmentalIndicator"), indicators, $("environmentalIndicator").value || indicators[0]?.[0]);
      await configureEnvironmentalSources(account);
      $("environmentalMode").disabled = t.basis === "import_use";
      const sourceText = account?.source
        ? ` · 来源 ${account.source.provider ? account.source.provider + " · " : ""}${account.source.name}${account.source.edition ? " · " + account.source.edition : ""}`
        : " · 来源未登记";
      $("environmentalAccountHint").textContent = account
        ? `已绑定账户 ${account.filename} · ${account.rows} 行 · ${indicators.length} 个指标 · SHA-256 ${account.sha}${sourceText}`
        : "当前版本尚未导入环境卫星账户。CSV 至少需要 sector_code、indicator、value 三列。";
      await configureEnvironmentalYears();
    } catch (error) {
      $("environmentalMode").disabled = t.basis === "import_use";
      $("environmentalAccountHint").textContent = "无法读取当前版本的环境卫星账户：" + error.message;
      setChoices($("environmentalYears"), []);
      setChoices($("environmentalSdaYearA"), []);
      setChoices($("environmentalSdaYearB"), []);
    }
  }
  async function configureEnvironmentalSources(account) {
    const data = await json("/satellite/sources");
    const choices = [["", "未登记来源"], ...data.sources.map((source) => [
      source.id,
      [source.provider, source.name, source.edition].filter(Boolean).join(" · "),
    ])];
    setChoices($("environmentalSource"), choices, account?.source?.id || "");
    if (account?.source) {
      $("environmentalSourceName").value = account.source.name || "";
      $("environmentalSourceProvider").value = account.source.provider || "";
      $("environmentalSourceEdition").value = account.source.edition || "";
      $("environmentalSourceUrl").value = account.source.url || "";
      $("environmentalSourceNotes").value = account.source.notes || "";
    }
  }
  async function configureEnvironmentalYears() {
    const indicator = $("environmentalIndicator").value;
    if (!indicator) {
      setChoices($("environmentalYears"), []);
      $("environmentalTrendHint").textContent = "导入环境卫星账户后选择年份。";
      return;
    }
    try {
      const data = await json(
        "/versions/" + $("version").value + "/environmental-comparison?indicator=" + encodeURIComponent(indicator),
      );
      const choices = data.available_years.map((year) => [year, String(year)]);
      const previous = selectedValues("environmentalYears");
      setChoices($("environmentalYears"), choices);
      const keep = previous.filter((year) => choices.some(([key]) => String(key) === String(year)));
      selectMultiple(
        "environmentalYears",
        keep.length ? keep : choices.slice(-Math.min(8, choices.length)).map(([key]) => key),
      );
      setChoices($("environmentalSdaYearA"), choices, choices[0]?.[0]);
      setChoices($("environmentalSdaYearB"), choices, choices.at(-1)?.[0]);
      $("environmentalTrendHint").textContent = choices.length
        ? `已发现 ${choices.length} 个可比较年份，可多选后绘制曲线。`
        : "当前指标没有可比较年份。";
    } catch (error) {
      setChoices($("environmentalYears"), []);
      $("environmentalTrendHint").textContent = error.message;
    }
  }
  function comparisonText(metric, value) {
    return metric.endsWith("share") ? pct(value) : number(value);
  }
  const chartColors = ["#086a60", "#c46b2d", "#315d9c", "#7b4b94", "#668d3c", "#ae3f54"];
  const svgElement = (tag, attributes = {}) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attributes))
      node.setAttribute(key, value);
    return node;
  };
  function drawComparisonChart(data, targetId = "comparisonChart") {
    const target = $(targetId);
    target.replaceChildren();
    const points = data.series.flatMap((series) =>
      series.values.filter((value) => value != null && Number.isFinite(value)),
    );
    if (!points.length) {
      target.append(el("p", "没有可绘制的同口径数值。"));
      return;
    }
    const width = 820,
      height = 330,
      left = 58,
      right = 22,
      top = 24,
      bottom = 54,
      plotWidth = width - left - right,
      plotHeight = height - top - bottom;
    let min = Math.min(...points), max = Math.max(...points);
    if (min === max) {
      min -= Math.abs(min || 1) * 0.1;
      max += Math.abs(max || 1) * 0.1;
    }
    const x = (index) =>
      left + (data.years.length <= 1 ? plotWidth / 2 : (index / (data.years.length - 1)) * plotWidth);
    const y = (value) => top + ((max - value) / (max - min)) * plotHeight;
    const svg = svgElement("svg", {
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": data.metric_label + "年度曲线",
    });
    for (let index = 0; index <= 4; index++) {
      const value = min + ((max - min) * index) / 4;
      svg.append(
        svgElement("line", {
          x1: left,
          x2: width - right,
          y1: y(value),
          y2: y(value),
          class: "chart-grid",
        }),
        Object.assign(svgElement("text", { x: left - 8, y: y(value) + 4, class: "chart-axis" }), {
          textContent: comparisonText(data.metric, value),
        }),
      );
    }
    data.years.forEach((row, index) => {
      svg.append(
        Object.assign(svgElement("text", { x: x(index), y: height - 20, class: "chart-axis chart-year" }), {
          textContent: String(row.year),
        }),
      );
    });
    data.series.forEach((series, seriesIndex) => {
      const color = chartColors[seriesIndex % chartColors.length];
      const coordinates = series.values
        .map((value, index) => (value == null ? null : [x(index), y(value)]))
        .filter(Boolean);
      if (coordinates.length > 1) {
        svg.append(
          svgElement("polyline", {
            points: coordinates.map(([px, py]) => `${px},${py}`).join(" "),
            class: "chart-line",
            stroke: color,
          }),
        );
      }
      coordinates.forEach(([px, py], index) => {
        const circle = svgElement("circle", { cx: px, cy: py, r: 4, fill: color });
        circle.append(
          Object.assign(svgElement("title"), {
            textContent: `${series.name} · ${data.years[index]?.year ?? ""} · ${comparisonText(data.metric, series.values[index])}`,
          }),
        );
        svg.append(circle);
      });
      const legendX = left + seriesIndex * Math.min(140, plotWidth / Math.max(1, data.series.length));
      svg.append(
        svgElement("line", { x1: legendX, x2: legendX + 18, y1: 12, y2: 12, stroke: color, class: "chart-line" }),
        Object.assign(svgElement("text", { x: legendX + 23, y: 16, class: "chart-legend" }), { textContent: series.code }),
      );
    });
    target.append(svg);
  }
  let comparisonNumber = 0;
  async function showComparison() {
    if (!table || $("comparisonMode").disabled) return;
    const serial = ++comparisonNumber;
    const years = selectedValues("comparisonYears");
    const codes = selectedValues("comparisonCodes");
    if (!years.length || !codes.length) {
      $("comparisonHint").textContent = "至少选择一个年份和一个行业。";
      return;
    }
    const metric = $("comparisonMetric").value;
    $("comparisonHint").textContent = "正在整理年度指标…";
    try {
      const params = new URLSearchParams({
        years: years.join(","),
        codes: codes.join(","),
        metric,
      });
      const data = await json("/versions/" + $("version").value + "/comparison?" + params);
      if (serial !== comparisonNumber) return;
      $("comparisonSummary").replaceChildren(
        metricCard("对比年份", data.years.length, "已选择"),
        metricCard("对比行业", data.series.length, "已选择"),
        metricCard("指标", data.metric_label, data.unit),
      );
      drawComparisonChart(data);
      renderGrid(
        $("comparisonTable"),
        ["行业", ...data.years.map((row) => row.year)],
        data.series.map((series) => [
          series.code + " " + series.name,
          ...series.values.map((value) => comparisonText(data.metric, value)),
        ]),
      );
      const incompatible = data.years.filter((row) => !row.compatible).length;
      $("comparisonHint").textContent = incompatible
        ? `已绘制 ${data.metric_label}。${incompatible} 个年份因分类、计价或单位不同而留空。`
        : `已绘制 ${data.metric_label}，单位为 ${data.unit}。`;
    } catch (error) {
      if (serial === comparisonNumber) $("comparisonHint").textContent = error.message;
    }
  }
  function drawLinkageChart(data) {
    const target = $("linkageChart");
    target.replaceChildren();
    if (!data.rows.length) {
      target.append(el("p", "没有可绘制的行业关联结果。"));
      return;
    }
    const width = 820,
      height = 350,
      left = 58,
      right = 24,
      top = 26,
      bottom = 48,
      plotWidth = width - left - right,
      plotHeight = height - top - bottom;
    const maxX = Math.max(1.2, ...data.rows.map((row) => row.backward_index)) * 1.05;
    const maxY = Math.max(1.2, ...data.rows.map((row) => row.forward_index)) * 1.05;
    const x = (value) => left + (value / maxX) * plotWidth;
    const y = (value) => top + plotHeight - (value / maxY) * plotHeight;
    const svg = svgElement("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "前向和后向产业关联散点图" });
    svg.append(
      svgElement("line", { x1: x(1), x2: x(1), y1: top, y2: top + plotHeight, class: "chart-threshold" }),
      svgElement("line", { x1: left, x2: left + plotWidth, y1: y(1), y2: y(1), class: "chart-threshold" }),
      Object.assign(svgElement("text", { x: left + plotWidth / 2, y: height - 12, class: "chart-axis chart-year" }), { textContent: "后向联系指数" }),
      Object.assign(svgElement("text", { x: 14, y: top + plotHeight / 2, class: "chart-axis" }), { textContent: "前向联系指数", transform: `rotate(-90 14 ${top + plotHeight / 2})` }),
    );
    data.rows.forEach((row, index) => {
      const circle = svgElement("circle", {
        cx: x(row.backward_index),
        cy: y(row.forward_index),
        r: row.key_sector ? 6 : 4,
        fill: chartColors[index % chartColors.length],
        class: row.key_sector ? "chart-key" : "",
      });
      circle.append(
        Object.assign(svgElement("title"), {
          textContent: `${row.code} ${row.name} · 后向 ${row.backward_index.toFixed(2)} · 前向 ${row.forward_index.toFixed(2)}`,
        }),
      );
      svg.append(circle);
    });
    target.append(svg);
  }
  let linkageAnalysisNumber = 0;
  async function showLinkageAnalysis() {
    if (!table || $("linkageAnalysisMode").disabled) return;
    const serial = ++linkageAnalysisNumber;
    const basis = $("linkageBasis").value;
    $("linkageAnalysisHint").textContent = "正在计算前向和后向关联…";
    try {
      const data = await json(path() + "/linkage-analysis?basis=" + encodeURIComponent(basis));
      if (serial !== linkageAnalysisNumber) return;
      $("linkageAnalysisSummary").replaceChildren(
        metricCard("可计算行业", data.rows.length, "正产出行业"),
        metricCard("关键行业", data.key_sectors.length, "前向与后向均高于平均"),
        metricCard("平均后向联系", number(data.averages.backward_total), "Leontief 列和"),
        metricCard("平均前向联系", number(data.averages.forward_total), "Ghosh 行和"),
      );
      drawLinkageChart(data);
      renderGrid(
        $("linkageAnalysisTable"),
        ["行业", "后向直接", "后向总量", "后向指数", "前向直接", "前向总量", "前向指数", "关键行业"],
        data.rows.map((row) => [
          row.code + " " + row.name,
          number(row.backward_direct),
          number(row.backward_total),
          row.backward_index.toFixed(3),
          number(row.forward_direct),
          number(row.forward_total),
          row.forward_index.toFixed(3),
          row.key_sector ? "是" : "",
        ]),
      );
      $("linkageAnalysisHint").textContent = data.warning;
    } catch (error) {
      if (serial === linkageAnalysisNumber) $("linkageAnalysisHint").textContent = error.message;
    }
  }
  let footprintNumber = 0;
  async function showFootprint() {
    if (!table || $("footprintMode").disabled) return;
    const serial = ++footprintNumber;
    const sector = $("footprintSector").value || "ALL";
    const country = $("footprintCountry").value || "CN";
    const demand = $("footprintDemand").value || "1";
    $("footprintHint").textContent = "正在沿生产链计算足迹…";
    try {
      const params = new URLSearchParams({ country, sector, demand });
      const data = await json(path() + "/footprint?" + params);
      if (serial !== footprintNumber) return;
      const worldFootprint = data.foreign_output != null;
      $("footprintSummary").replaceChildren(
        metricCard("总产出足迹", number(data.gross_output), data.unit),
        metricCard("增加值足迹", number(data.value_added), data.unit),
        metricCard(
          worldFootprint ? "跨境产出" : "进口投入",
          number(worldFootprint ? data.foreign_output : data.imported_inputs),
          data.unit,
        ),
        metricCard(
          "跨境占比",
          worldFootprint ? pct(data.foreign_output_share) : "按金额查看",
          worldFootprint ? "总产出足迹" : "进口中间投入",
        ),
      );
      renderGrid(
        $("footprintTable"),
        worldFootprint
          ? ["来源经济体", "总产出", "增加值", "跨境产出", "产出占比"]
          : ["行业", "总产出", "增加值", "进口投入"],
        data.rows.map((row) =>
          worldFootprint
            ? [row.code, number(row.output), number(row.value_added), number(row.foreign_output), pct(row.output / data.gross_output)]
            : [row.code + " " + row.name, number(row.output), number(row.value_added), number(row.imported_inputs)],
        ),
      );
      $("footprintHint").textContent = worldFootprint
        ? "跨国 MRIO 足迹按最终需求经济体归集，金额保留原表单位。"
        : "国内表足迹按目标行业单位最终需求展开，进口投入使用原表分来源矩阵计算。";
    } catch (error) {
      if (serial === footprintNumber) $("footprintHint").textContent = error.message;
    }
  }
  let environmentalNumber = 0;
  async function showEnvironmental() {
    if (!table || $("environmentalMode").disabled) return;
    const serial = ++environmentalNumber;
    const indicator = $("environmentalIndicator").value;
    if (!indicator) {
      $("environmentalHint").textContent = "请先导入环境卫星账户。";
      return;
    }
    const params = new URLSearchParams({
      indicator,
      country: $("environmentalCountry").value || "CN",
      sector: $("environmentalSector").value || "ALL",
      demand: $("environmentalDemand").value || "1",
    });
    $("environmentalHint").textContent = "正在计算环境卫星账户足迹…";
    try {
      const data = await json(path() + "/environmental-footprint?" + params);
      if (serial !== environmentalNumber) return;
      const worldFootprint = data.foreign != null;
      $("environmentalSummary").replaceChildren(
        metricCard("总足迹", number(data.total), data.indicator_unit),
        metricCard("直接足迹", number(data.direct), data.indicator_unit),
        metricCard("间接足迹", number(data.embodied), data.indicator_unit),
        metricCard("跨境足迹", worldFootprint ? number(data.foreign) : "国内表", worldFootprint ? pct(data.foreign_share) : "按行业查看"),
      );
      renderGrid(
        $("environmentalTable"),
        worldFootprint ? ["排名", "来源经济体", "环境强度", "足迹贡献", "占比", "累计占比"] : ["排名", "行业", "环境强度", "足迹贡献", "占比", "累计占比"],
        data.rows.map((row) => [row.rank, row.code + (row.name && row.name !== row.code ? " " + row.name : ""), row.intensity == null ? "—" : number(row.intensity), number(row.footprint), pct(row.share), pct(row.cumulative_share)]),
      );
      $("environmentalHint").textContent = data.method + "。指标单位为 " + data.indicator_unit + "。";
    } catch (error) {
      if (serial === environmentalNumber) $("environmentalHint").textContent = error.message;
    }
  }
  let environmentalAuditNumber = 0;
  async function showEnvironmentalAudit() {
    if (!table || $("environmentalMode").disabled) return;
    const serial = ++environmentalAuditNumber;
    $("environmentalAuditHint").textContent = "正在检查环境账户覆盖率和来源记录…";
    try {
      const data = await json(path() + "/satellite/audit");
      if (serial !== environmentalAuditNumber) return;
      $("environmentalAuditSummary").replaceChildren(
        metricCard("账户状态", data.ready ? "可分析" : data.valid ? "需补来源" : "需修复", data.source_registered ? "来源已登记" : "来源未登记"),
        metricCard("指标数量", data.indicators.length, "已解析指标"),
        metricCard("预期覆盖", data.expected_rows_per_indicator, "每指标行数"),
        metricCard("账户行数", data.rows, "长表记录"),
      );
      renderGrid(
        $("environmentalAuditTable"),
        ["指标", "单位", "覆盖率", "缺失行", "经济体数", "行业数", "最小值", "最大值", "均值", "负值数"],
        data.indicators.map((item) => [
          item.indicator,
          item.unit,
          pct(item.coverage),
          item.missing_rows,
          item.countries,
          item.sectors,
          number(item.min),
          number(item.max),
          number(item.mean),
          item.negative_values,
        ]),
      );
      $("environmentalAuditHint").textContent = data.message;
    } catch (error) {
      if (serial === environmentalAuditNumber) $("environmentalAuditHint").textContent = error.message;
    }
  }
  let environmentalTrendNumber = 0;
  async function showEnvironmentalTrend() {
    if (!table || $("environmentalMode").disabled) return;
    const serial = ++environmentalTrendNumber;
    const indicator = $("environmentalIndicator").value;
    const years = selectedValues("environmentalYears");
    if (!indicator || !years.length) {
      $("environmentalTrendHint").textContent = "请先选择环境指标和至少一个年份。";
      $("environmentalTrendChart").replaceChildren();
      $("environmentalTrendTable").replaceChildren();
      return;
    }
    $("environmentalTrendHint").textContent = "正在整理多年度环境足迹…";
    try {
      const params = new URLSearchParams({
        indicator,
        years: years.join(","),
        country: $("environmentalCountry").value || "CN",
        sector: $("environmentalSector").value || "ALL",
        demand: $("environmentalDemand").value || "1",
      });
      const data = await json("/versions/" + $("version").value + "/environmental-comparison?" + params);
      if (serial !== environmentalTrendNumber) return;
      drawComparisonChart(data, "environmentalTrendChart");
      renderGrid(
        $("environmentalTrendTable"),
        ["指标", ...data.years.map((row) => row.year)],
        data.series.map((series) => [
          series.name,
          ...series.values.map((value) => (value == null ? "—" : comparisonText("environment", value))),
        ]),
      );
      const incompatible = data.years.filter((row) => !row.compatible);
      $("environmentalTrendHint").textContent = incompatible.length
        ? `已绘制 ${data.indicator}。${incompatible.length} 个年份因口径或单位不一致而留空。`
        : `已绘制 ${data.indicator} 多年度曲线，单位为 ${data.indicator_unit}。`;
    } catch (error) {
      if (serial === environmentalTrendNumber) $("environmentalTrendHint").textContent = error.message;
    }
  }
  async function exportEnvironmentalTrend() {
    const indicator = $("environmentalIndicator").value;
    const years = selectedValues("environmentalYears");
    if (!indicator || !years.length) {
      $("environmentalTrendHint").textContent = "请先选择环境指标和至少一个年份。";
      return;
    }
    const params = new URLSearchParams({
      indicator,
      years: years.join(","),
      country: $("environmentalCountry").value || "CN",
      sector: $("environmentalSector").value || "ALL",
      demand: $("environmentalDemand").value || "1",
    });
    const response = await request("/versions/" + $("version").value + "/environmental-comparison/export?" + params);
    const url = URL.createObjectURL(await response.blob());
    const anchor = el("a");
    anchor.href = url;
    anchor.download = "environmental-footprint-" + indicator + ".csv";
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    $("environmentalTrendHint").textContent = "已导出当前多年度环境足迹 CSV。";
  }
  let environmentalSdaNumber = 0;
  async function showEnvironmentalDecomposition() {
    if (!table || $("environmentalMode").disabled) return;
    const serial = ++environmentalSdaNumber;
    const indicator = $("environmentalIndicator").value;
    const yearA = $("environmentalSdaYearA").value;
    const yearB = $("environmentalSdaYearB").value;
    if (!indicator || !yearA || !yearB || yearA === yearB) {
      $("environmentalSdaHint").textContent = "请选择两个不同的已绑定账户年份。";
      return;
    }
    $("environmentalSdaHint").textContent = "正在计算环境足迹结构分解…";
    try {
      const params = new URLSearchParams({
        indicator,
        year_a: yearA,
        year_b: yearB,
        country: $("environmentalCountry").value || "CN",
        sector: $("environmentalSector").value || "ALL",
        demand: $("environmentalDemand").value || "1",
      });
      const data = await json("/versions/" + $("version").value + "/environmental-decomposition?" + params);
      if (serial !== environmentalSdaNumber) return;
      $("environmentalSdaSummary").replaceChildren(
        metricCard("基准总足迹", number(data.total.baseline), data.indicator_unit),
        metricCard("比较总足迹", number(data.total.target), data.indicator_unit),
        metricCard("总变化", number(data.total.change), data.indicator_unit),
        metricCard("残差", data.total.residual.toExponential(2), "分解核对"),
      );
      renderGrid(
        $("environmentalSdaTable"),
        ["分解因素", "总足迹贡献", "直接足迹贡献", "间接足迹贡献", "占总变化"],
        data.components.map((component) => [
          component.name,
          number(component.total),
          number(component.direct),
          number(component.embodied),
          data.total.change ? pct(component.total / data.total.change) : "—",
        ]),
      );
      $("environmentalSdaHint").textContent = data.method + "。总足迹三项贡献相加后与年度变化核对。";
    } catch (error) {
      if (serial === environmentalSdaNumber) $("environmentalSdaHint").textContent = error.message;
    }
  }
  let sdaNumber = 0;
  async function showSda() {
    if (!table || $("sdaMode").disabled) return;
    const serial = ++sdaNumber;
    const params = new URLSearchParams({
      year_a: $("sdaYearA").value,
      year_b: $("sdaYearB").value,
      country: $("mrioCountry").value || "CN",
      sector: $("sdaSector").value || "ALL",
      demand: $("sdaDemand").value || "1",
      metric: $("sdaMetric").value,
    });
    $("sdaHint").textContent = "正在进行三因素结构分解…";
    try {
      const data = await json("/versions/" + $("version").value + "/structure-decomposition?" + params);
      if (serial !== sdaNumber) return;
      $("sdaSummary").replaceChildren(
        metricCard("基准年", number(data.baseline), data.year_a + " · " + data.unit),
        metricCard("比较年", number(data.target), data.year_b + " · " + data.unit),
        metricCard("总变化", number(data.change), data.metric),
        metricCard("残差", data.residual.toExponential(2), "分解核对"),
      );
      renderGrid(
        $("sdaTable"),
        ["分解因素", "金额变化", "占总变化"],
        Object.entries(data.components).map(([key, value]) => [
          { intensity: "强度变化", technology: "技术系数变化", final_demand: "最终需求变化" }[key] || key,
          number(value),
          data.change ? pct(value / data.change) : "—",
        ]),
      );
      $("sdaHint").textContent = data.method + "。三项贡献相加后与总变化核对。";
    } catch (error) {
      if (serial === sdaNumber) $("sdaHint").textContent = error.message;
    }
  }
  let mrioComparisonNumber = 0;
  async function showMrioComparison() {
    const serial = ++mrioComparisonNumber;
    const entries = selectedValues("mrioEntries");
    if (entries.length < 2) {
      $("mrioComparisonHint").textContent = "至少选择两个已入库的来源年度。";
      return;
    }
    const params = new URLSearchParams({
      entries: entries.join(","),
      country: $("mrioCountry").value || "CN",
      sector: $("mrioSector").value || "ALL",
      demand: $("mrioDemand").value || "1",
    });
    $("mrioComparisonHint").textContent = "正在计算多来源 MRIO 足迹…";
    try {
      const data = await json("/mrio-comparison?" + params);
      if (serial !== mrioComparisonNumber) return;
      $("mrioComparisonSummary").replaceChildren(
        metricCard("比较来源", data.rows.length, "已入库 MRIO"),
        metricCard("最终需求经济体", data.country, data.sector === "ALL" ? "全部行业" : data.sector),
      );
      renderGrid(
        $("mrioComparisonTable"),
        ["来源", "年份", "单位", "地区数", "行业数", "总产出足迹", "增加值足迹", "跨境产出", "跨境占比"],
        data.rows.map((row) => [
          row.source,
          row.year,
          row.unit,
          row.countries,
          row.sectors,
          number(row.gross_output),
          number(row.value_added),
          number(row.foreign_output),
          pct(row.foreign_output_share),
        ]),
      );
      $("mrioComparisonHint").textContent = data.warning;
    } catch (error) {
      if (serial === mrioComparisonNumber) $("mrioComparisonHint").textContent = error.message;
    }
  }
  function setRawMembers(members, selected) {
    const options = [["", members?.length ? "选择 ZIP 内的文件" : "当前文件无需选择"]];
    for (const item of members || []) options.push([item.name, item.name + " · " + number(item.size) + " bytes"]);
    setChoices($("rawMember"), options, selected || "");
  }
  function setRawSheets(sheets, selected) {
    setChoices($("rawSheet"), [["", "默认工作表"], ...(sheets || []).map((sheet) => [sheet, sheet])], selected || "");
  }
  let rawNumber = 0;
  async function loadRawPreview() {
    if (!table) return;
    const serial = ++rawNumber;
    const params = new URLSearchParams({
      offset: $("rawOffset").value || "0",
      limit: $("rawLimit").value || "50",
    });
    if ($("rawMember").value) params.set("member", $("rawMember").value);
    if ($("rawSheet").value) params.set("sheet", $("rawSheet").value);
    $("rawHint").textContent = "正在读取原始文件预览…";
    try {
      const data = await json("/versions/" + table.revision + "/original/preview?" + params);
      if (serial !== rawNumber) return;
      setRawMembers(data.members, data.member);
      setRawSheets(data.sheets, data.sheet);
      if (!data.rows.length && data.members?.length) {
        $("rawHint").textContent = "原件包含多个文件，请先选择 ZIP 内的文件。";
        $("rawTable").replaceChildren();
        return;
      }
      renderGrid($("rawTable"), data.columns, data.rows);
      $("rawHint").textContent = `原件 ${data.filename}${data.member ? " · " + data.member : ""} · 第 ${data.offset + 1} 行起显示 ${data.rows.length} 行${data.has_more ? " · 还有更多" : ""}`;
    } catch (error) {
      if (serial === rawNumber) $("rawHint").textContent = error.message;
    }
  }
  $("upload").onchange = () =>
    run(async () => {
      const file = $("upload").files[0];
      if (!file) return;
      $("message").textContent = "正在导入 " + file.name;
      const response = await (
        await request(
          "/sources/" + selectedUpload + "/import" + selectedUploadYear,
          {
            method: "POST",
            body: file,
            headers: { "X-Filename": encodeURIComponent(file.name) },
          },
        )
      ).json();
      $("message").textContent = response.added
        ? "已入库 · 版本 #" + response.revision
        : "原件已存在 · 版本 #" + response.revision;
      await refresh();
    });
  $("batchFetch").onclick = () => run(batchFetch);
  $("selectAvailable").onclick = () => {
    for (const input of document.querySelectorAll('#coverage input[data-collect="true"]'))
      input.checked = !input.disabled;
    updateSelectionSummary();
  };
  for (const id of ["selectAll", "selectAllHeader"])
    $(id).onchange = () => {
      const checked = $(id).checked;
      for (const input of document.querySelectorAll('#coverage input[data-collect="true"]'))
        if (!input.disabled) input.checked = checked;
      $("selectAll").checked = checked;
      $("selectAllHeader").checked = checked;
      updateSelectionSummary();
    };
  $("authForm").onsubmit = (e) => {
    e.preventDefault();
    sessionStorage.setItem("tradeview_api_key", $("key").value);
    $("auth").open = false;
    $("message").textContent = "";
    run(refresh);
  };
  $("version").onchange = () => run(showYears);
  for (const key of ["origin", "destination", "useSector"])
    $(key).onchange = () => run(showPartners);
  $("year").onchange = () =>
    run(async () => {
      const current = catalog.versions.find(
        (v) => v.id === Number($("version").value),
      );
      const year = Number($("year").value);
      if (
        catalog.sources[current.source].year_pages &&
        !current.years.includes(year)
      ) {
        const match = catalog.versions.find(
          (v) => v.source === current.source && v.years.includes(year),
        );
        if (!match) throw new Error("该年份还没有可用版本");
        $("version").value = String(match.id);
      }
      await load();
    });
  for (const id of ["rowRange", "columnRange"])
    $(id).onchange = () => drawMatrix(table);
  $("industry").onchange = () => run(details);
  $("demandForm").onsubmit = (e) => {
    e.preventDefault();
    run(showLinkages);
  };
  $("linkagePanel").ontoggle = () => run(showLinkages);
  $("trendPanel").ontoggle = () => run(trend);
  $("standardMode").onclick = () => setViewMode("standard");
  $("rawMode").onclick = () => setViewMode("raw");
  $("detailMode").onclick = () => setViewMode("detail");
  $("comparisonMode").onclick = () => setViewMode("comparison");
  $("linkageAnalysisMode").onclick = () => setViewMode("linkage");
  $("footprintMode").onclick = () => setViewMode("footprint");
  $("environmentalMode").onclick = () => setViewMode("environmental");
  $("sdaMode").onclick = () => setViewMode("sda");
  $("mrioComparisonMode").onclick = () => setViewMode("mrio");
  $("standardLoad").onclick = () => run(showStandard);
  $("rawLoad").onclick = () => run(loadRawPreview);
  $("comparisonLoad").onclick = () => run(showComparison);
  $("linkageAnalysisLoad").onclick = () => run(showLinkageAnalysis);
  $("footprintLoad").onclick = () => run(showFootprint);
  $("environmentalLoad").onclick = () => run(showEnvironmental);
  $("satelliteAuditButton").onclick = () => run(showEnvironmentalAudit);
  $("environmentalTrendLoad").onclick = () => run(showEnvironmentalTrend);
  $("environmentalTrendExport").onclick = () => run(exportEnvironmentalTrend);
  $("environmentalSdaLoad").onclick = () => run(showEnvironmentalDecomposition);
  $("satelliteTemplateButton").onclick = () =>
    run(async () => {
      const response = await request(path() + "/satellite/template");
      const url = URL.createObjectURL(await response.blob());
      const anchor = el("a");
      anchor.href = url;
      anchor.download = "tradeview-satellite-template.csv";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      $("environmentalAccountHint").textContent = "已下载当前投入产出版本的环境卫星账户模板。";
    });
  $("satelliteValidateButton").onclick = () =>
    run(async () => {
      const file = $("satelliteUpload").files[0];
      if (!file) {
        $("environmentalAccountHint").textContent = "请先选择环境卫星账户文件。";
        return;
      }
      const report = await (
        await request(path() + "/satellite/validate", {
          method: "POST",
          body: file,
          headers: { "X-Filename": encodeURIComponent(file.name) },
        })
      ).json();
      $("environmentalAccountHint").textContent = report.valid
        ? `校验通过：${report.rows} 行，${report.indicators.length} 个指标，可导入当前版本。`
        : `校验未通过：${report.message}`;
    });
  $("sdaLoad").onclick = () => run(showSda);
  $("mrioComparisonLoad").onclick = () => run(showMrioComparison);
  $("satelliteSourceRefresh").onclick = () =>
    run(async () => {
      const data = await json(path() + "/satellite");
      await configureEnvironmentalSources(data.accounts?.[0]);
      $("satelliteSourceHint").textContent = "来源目录已刷新。";
    });
  $("satelliteSourceSave").onclick = () =>
    run(async () => {
      const source = await (
        await request("/satellite/sources", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $("environmentalSourceName").value,
            provider: $("environmentalSourceProvider").value,
            edition: $("environmentalSourceEdition").value,
            url: $("environmentalSourceUrl").value,
            notes: $("environmentalSourceNotes").value,
          }),
        })
      ).json();
      await configureEnvironmentalSources({ source });
      $("environmentalSource").value = String(source.id);
      $("satelliteSourceHint").textContent = "来源已保存，可在下次导入时绑定。";
    });
  $("satelliteImportButton").onclick = () => $("satelliteUpload").click();
  $("satelliteUpload").onchange = () =>
    run(async () => {
      const file = $("satelliteUpload").files[0];
      if (!file || !table) return;
      $("environmentalAccountHint").textContent = "正在校验环境卫星账户 " + file.name + "…";
      const validation = await (
        await request(path() + "/satellite/validate", {
          method: "POST",
          body: file,
          headers: { "X-Filename": encodeURIComponent(file.name) },
        })
      ).json();
      if (!validation.valid) {
        $("environmentalAccountHint").textContent = "校验未通过：" + validation.message;
        return;
      }
      $("environmentalAccountHint").textContent = "正在导入环境卫星账户 " + file.name + "…";
      const sourceQuery = $("environmentalSource").value
        ? "?source_id=" + encodeURIComponent($("environmentalSource").value)
        : "";
      const result = await (
        await request(path() + "/satellite/import" + sourceQuery, {
          method: "POST",
          body: file,
          headers: { "X-Filename": encodeURIComponent(file.name) },
        })
      ).json();
      $("environmentalAccountHint").textContent = result.added
        ? "环境卫星账户已绑定当前版本"
        : "相同环境卫星账户已存在于当前版本";
      await configureEnvironmentalControls(table);
      await showEnvironmentalTrend();
    });
  for (const id of ["standardKind", "standardRowStart", "standardColumnStart", "standardPageSize"])
    $(id).onchange = () => {
      if (viewMode === "standard") run(showStandard);
    };
  for (const id of ["rawMember", "rawSheet", "rawOffset", "rawLimit"])
    $(id).onchange = () => {
      if (viewMode === "raw" && $("rawMember").value) run(loadRawPreview);
    };
  for (const id of ["comparisonMetric", "comparisonYears", "comparisonCodes"])
    $(id).onchange = () => {
      if (viewMode === "comparison") run(showComparison);
    };
  $("linkageBasis").onchange = () => {
    if (viewMode === "linkage") run(showLinkageAnalysis);
  };
  for (const id of ["footprintCountry", "footprintSector", "footprintDemand"])
    $(id).onchange = () => {
      if (viewMode === "footprint") run(showFootprint);
    };
  for (const id of ["environmentalIndicator", "environmentalCountry", "environmentalSector", "environmentalDemand"])
    $(id).onchange = () => {
      if (id === "environmentalIndicator")
        run(async () => {
          await configureEnvironmentalYears();
          if (viewMode === "environmental") await showEnvironmentalTrend();
        });
      if (viewMode === "environmental") {
        run(showEnvironmental);
        if (id !== "environmentalIndicator") run(showEnvironmentalTrend);
      }
    };
  $("environmentalYears").onchange = () => {
    if (viewMode === "environmental") run(showEnvironmentalTrend);
  };
  for (const id of ["sdaYearA", "sdaYearB", "sdaMetric", "sdaSector", "sdaDemand"])
    $(id).onchange = () => {
      if (viewMode === "sda") run(showSda);
    };
  for (const id of ["mrioEntries", "mrioCountry", "mrioSector", "mrioDemand"])
    $(id).onchange = () => {
      if (viewMode === "mrio") run(showMrioComparison);
    };
  $("dataTab").onclick = () => tab(false);
  $("toData").onclick = () => tab(false);
  $("analysisTab").onclick = () => tab(true);
  run(refresh);
})();
