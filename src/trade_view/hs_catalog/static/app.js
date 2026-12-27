(() => {
    "use strict";

    const root = document.getElementById("hs-workbench");
    if (!root) return;
    let workbench;
    function controller() {
        if (!workbench) workbench = createWorkbench(root);
        return workbench;
    }
    const host = {
        enter: () => controller().enter(),
        refresh: () => controller().refresh(),
        leave: () => workbench?.leave(),
    };
    if (document.getElementById("page-hs-catalog")) {
        window.TradeViewHS = host;
    } else {
        host.enter();
    }

    function createWorkbench(root) {
        const prefix = root.dataset.hsPrefix || "";
        const $ = (id) => root.querySelector("#" + prefix + id);
        const hsBasePath = root.dataset.hsBase || "";
        const tradeConsolePath = root.dataset.tradeConsole || "";
        let active = false;
        let lastCodeRequest = "";
        let previousAccessKey = readAccessKey();
        let catalogNeedsReload = false;
        const pageSize = 25;
        const number = new Intl.NumberFormat("zh-CN");
        const requests = {};
        const state = {
            version: $("version").value,
            view: "search",
            info: null,
            infoError: "",
            query: "",
            offset: 0,
            total: 0,
            selectedCode: "",
            treeLoaded: false,
            importingVersion: null,
            workspace: "catalog",
            busy: false,
        };
        const classification = {
            configured: null,
            answers: new Map(),
        };

        function element(tag, className, text) {
            const node = document.createElement(tag);
            if (className) node.className = className;
            if (text !== undefined) node.textContent = text;
            return node;
        }

        function textButton(text, action, className = "text-button") {
            const button = element("button", className, text);
            button.type = "button";
            button.onclick = action;
            return button;
        }

        function status(id, message, error = false) {
            const node = $(id);
            node.textContent = message;
            node.classList.toggle("error", error);
        }

        function nextRequest(slot) {
            cancelRequest(slot);
            const controller = new AbortController();
            requests[slot] = controller;
            return controller;
        }

        function cancelRequest(slot) {
            requests[slot]?.abort();
            delete requests[slot];
        }

        function current(slot, controller) {
            return requests[slot] === controller && !controller.signal.aborted;
        }

        function apiPath(path, params = {}) {
            const query = new URLSearchParams(params).toString();
            return query ? `${path}?${query}` : path;
        }

        function readAccessKey() {
            if (tradeConsolePath) {
                try {
                    return sessionStorage.getItem("tradeview_api_key") || "";
                } catch (_) { /* Session storage may be unavailable. */ }
            }
            return "";
        }

        async function getJson(path, options) {
            const headers = {...options?.headers};
            const key = readAccessKey();
            if (key) headers["X-API-Key"] = key;
            const response = await fetch(hsBasePath + path, {...options, headers});
            const data = await response.json().catch(() => null);
            if (key !== readAccessKey()) throw new Error("连接设置已更改，请重新查询。");
            if (!response.ok) {
                const message = typeof data?.detail === "string" ? data.detail : data?.error?.message;
                if (response.status === 401 && tradeConsolePath) {
                    throw new Error("请在右上角「连接设置」中填写 TradeView 访问密钥。");
                }
                throw new Error(message || `请求失败（${response.status}）`);
            }
            if (data === null) throw new Error("服务返回了无法读取的数据");
            return data;
        }

        function tradeConsoleUrl(code, version, view) {
            const current = new URLSearchParams(location.search);
            const params = new URLSearchParams();
            for (const key of ["reporter_code", "partner_code", "flow_code", "period_from", "period_to"]) {
                const value = current.get(key);
                if (value) params.set(key, value);
            }
            if (view === "analysis") params.set("trade_view", view);
            if (code) params.set("hs_code", code);
            if (/^H[0-6]$/.test(version)) params.set("hs_version", version);
            return `${tradeConsolePath}${params.size ? `?${params}` : ""}#comtrade`;
        }

        function tradeLinks(code, version, detailLabel) {
            if (!tradeConsolePath || !/^[A-Z0-9]{1,20}$/.test(code)) return [];
            const actions = [["observations", detailLabel]];
            if (/^H[0-6]$/.test(version) && /^(?:[0-9]{2}){1,3}$/.test(code)) {
                actions.push(["analysis", "分析这个商品"]);
            }
            const links = actions.map(([view, label]) => {
                const link = element("a", "hs-trade-query", label);
                Object.assign(link.dataset, {hsCode: code, hsVersion: version, tradeView: view});
                link.href = tradeConsoleUrl(code, version, view);
                return link;
            });
            if (/^[0-9]{6}$/.test(code)) {
                const link = element("a", "hs-policy-query", "查询贸易政策");
                const target = new URL(tradeConsolePath, location.href);
                target.pathname = target.pathname.replace(/\/console\/?$/, "/gta/");
                target.search = new URLSearchParams({hs_code: code, hs_version: version || ""});
                link.href = target.href;
                links.push(link);
            }
            return links;
        }

        function localTime(value) {
            if (!value) return "";
            const date = new Date(value);
            return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN");
        }

        function renderInfo() {
            if (state.infoError) {
                status("catalog-status", `读取本地数据库失败 · ${state.infoError}`, true);
                return;
            }
            if (!state.info) return;
            const version = state.version;
            const count = state.info.counts[version] || 0;
            const metadata = state.info.versions.find((item) => item.version === version);
            if (count) {
                const lastUpdate = localTime(metadata?.fetched_at);
                status("catalog-status", `本地已有 ${number.format(count)} 条目${lastUpdate ? ` · 更新于 ${lastUpdate}` : ""}`);
            } else {
                status("catalog-status", "当前版本尚未入库。可下载参考文件，或导入本地 JSON。");
            }
        }

        async function loadInfo() {
            const req = nextRequest("info");
            $("refresh").disabled = true;
            try {
                const result = await getJson("/api/info", {signal: req.signal});
                if (current("info", req)) {
                    state.info = result;
                    state.infoError = "";
                    renderInfo();
                    renderClassificationSetup();
                }
            } catch (error) {
                if (current("info", req)) {
                    state.infoError = error.message;
                    renderInfo();
                }
            } finally {
                if (current("info", req)) $("refresh").disabled = false;
            }
        }

        function emptyResults() {
            $("results").replaceChildren();
            $("search-table").hidden = true;
            $("pagination").hidden = true;
        }

        function highlightSearchSelection() {
            for (const button of $("results").querySelectorAll("button[data-code]")) {
                const selected = button.dataset.code === state.selectedCode;
                button.closest("tr").dataset.selected = String(selected);
                button.setAttribute("aria-current", String(selected));
            }
        }

        function drawSearchResults(result) {
            if (!result.results.length) {
                const knownCount = state.info?.counts?.[state.version];
                const message = state.info && !state.infoError && !knownCount
                    ? "当前版本尚未入库。导入数据后可搜索。"
                    : `未找到与「${state.query}」匹配的编码。`;
                status("search-status", message);
                emptyResults();
                return;
            }
            const rows = result.results.map((item) => {
                const row = element("tr");
                const code = element("td");
                const button = textButton("", () => showCode(item.code, {fromBrowser: true}));
                button.append(element("code", "", item.code));
                button.dataset.code = item.code;
                code.append(button);
                row.append(code, element("td", "", `${item.level} 位`), element("td", "", item.description));
                return row;
            });
            $("results").replaceChildren(...rows);
            $("search-table").hidden = false;
            highlightSearchSelection();
            $("pagination").hidden = result.total <= pageSize;
            $("previous").disabled = state.offset === 0;
            $("next").disabled = state.offset + result.results.length >= result.total;
            status("search-status", `「${state.query}」命中 ${number.format(result.total)} 条`);
            $("page-info").textContent = `第 ${Math.floor(state.offset / pageSize) + 1} / ${Math.ceil(result.total / pageSize)} 页`;
        }

        async function search(offset = 0) {
            if (!state.query) {
                cancelRequest("search");
                emptyResults();
                status("search-status", "输入商品编码或英文描述，搜索当前版本。");
                return;
            }
            const req = nextRequest("search");
            const version = state.version;
            const query = state.query;
            status("search-status", "正在搜索…");
            $("previous").disabled = true;
            $("next").disabled = true;
            try {
                const result = await getJson(apiPath("/api/search", {q: query, version, limit: pageSize, offset}),
                    {signal: req.signal});
                if (!current("search", req)) return;
                if (result.total > 0 && offset >= result.total) {
                    await search(Math.floor((result.total - 1) / pageSize) * pageSize);
                    return;
                }
                state.offset = offset;
                state.total = result.total;
                drawSearchResults(result);
            } catch (error) {
                if (!current("search", req)) return;
                emptyResults();
                status("search-status", `搜索失败 · ${error.message}`, true);
            }
        }

        function resetDetail() {
            cancelRequest("detail");
            state.selectedCode = "";
            $("detail").hidden = true;
            $("detail").replaceChildren();
            status("detail-status", "从搜索结果、分类树或产品归类选择一个编码。");
        }

        function codeButton(code, description, fromBrowser = false, className = "text-button") {
            const button = textButton("", () => showCode(code, {fromBrowser}), className);
            button.append(element("code", "", code));
            if (description) button.append(document.createTextNode(` ${description}`));
            return button;
        }

        async function showCode(code, {fromBrowser = false} = {}) {
            const req = nextRequest("detail");
            const version = state.version;
            const pathCode = encodeURIComponent(code);
            state.selectedCode = code;
            highlightSearchSelection();
            $("detail").hidden = true;
            status("detail-status", `正在读取 ${code}…`);
            if (fromBrowser && window.matchMedia("(max-width: 780px)").matches) {
                $("detail-heading").tabIndex = -1;
                $("detail-heading").focus();
            }
            try {
                const options = {signal: req.signal};
                const [item, children] = await Promise.all([
                    getJson(apiPath(`/api/code/${pathCode}`, {version}), options),
                    getJson(apiPath(`/api/children/${pathCode}`, {version}), options),
                ]);
                if (!current("detail", req)) return;
                const heading = element("div", "node-heading");
                heading.append(element("code", "", item.code), element("span", "node-level", `${item.level} 位`));
                const parent = element("p", "node-parent");
                if (item.parent_code) parent.append("上级 ", codeButton(item.parent_code));
                else parent.textContent = "顶层节点";
                const list = element("ul", "node-children");
                for (const child of children) {
                    const line = element("li");
                    line.append(codeButton(child.code, child.description));
                    list.append(line);
                }
                const terminal = children.length ? [element("h3", "", `直接子节点（${children.length}）`), list]
                    : [element("p", "section-note", "没有直接子节点")];
                const links = tradeLinks(item.code, version, "查贸易数据");
                $("detail").replaceChildren(heading, element("p", "node-text", item.description), parent,
                    ...links, ...terminal);
                $("detail").hidden = false;
                status("detail-status", "");
            } catch (error) {
                if (current("detail", req)) status("detail-status", `读取节点失败 · ${error.message}`, true);
            }
        }

        function clearTree() {
            cancelRequest("tree");
            state.treeLoaded = false;
            $("reload-tree").disabled = false;
            $("treebrowser").replaceChildren();
            status("tree-status", "");
        }

        function treeItem(item, version, signal) {
            const li = element("li");
            const row = element("div", "tree-row");
            const label = codeButton(item.code, item.description, true, "text-button tree-label");
            if (item.is_leaf) {
                const mark = element("span", "tree-empty-toggle", "·");
                mark.setAttribute("aria-hidden", "true");
                row.append(mark, label);
                li.append(row);
                return li;
            }
            const children = element("ul", "tree-list");
            children.hidden = true;
            const errorNote = element("p", "section-note error");
            errorNote.hidden = true;
            const toggle = textButton("+", expand, "tree-toggle");
            let loaded = false;
            updateToggle(false);
            row.append(toggle, label);
            li.append(row, errorNote, children);
            return li;

            function updateToggle(expanded) {
                toggle.textContent = expanded ? "−" : "+";
                toggle.setAttribute("aria-expanded", String(expanded));
                toggle.setAttribute("aria-label", `${expanded ? "收起" : "展开"} ${item.code}`);
                children.hidden = !expanded;
            }

            async function expand() {
                if (!children.hidden || loaded) {
                    updateToggle(children.hidden);
                    return;
                }
                toggle.disabled = true;
                toggle.textContent = "…";
                errorNote.hidden = true;
                try {
                    const data = await getJson(apiPath(`/api/children/${encodeURIComponent(item.code)}`, {version}),
                        {signal});
                    if (signal.aborted) return;
                    children.replaceChildren(...data.map((child) => treeItem(child, version, signal)));
                    if (!data.length) children.append(element("li", "section-note", "没有子节点"));
                    loaded = true;
                    updateToggle(true);
                } catch (error) {
                    if (!signal.aborted) {
                        errorNote.textContent = `读取子节点失败 · ${error.message}`;
                        errorNote.hidden = false;
                        updateToggle(false);
                    }
                } finally {
                    if (!signal.aborted) toggle.disabled = false;
                }
            }
        }

        async function loadTree() {
            clearTree();
            const req = nextRequest("tree");
            const version = state.version;
            $("reload-tree").disabled = true;
            status("tree-status", "正在加载顶层编码…");
            try {
                const rows = await getJson(apiPath("/api/roots", {version}), {signal: req.signal});
                if (!current("tree", req)) return;
                if (rows.length) {
                    $("treebrowser").replaceChildren(...rows.map((row) => treeItem(row, version, req.signal)));
                }
                status("tree-status", rows.length ? `${number.format(rows.length)} 个顶层节点` : "当前版本尚无可浏览的分类。");
                state.treeLoaded = true;
            } catch (error) {
                if (current("tree", req)) status("tree-status", `加载分类树失败 · ${error.message}`, true);
            } finally {
                if (current("tree", req)) $("reload-tree").disabled = false;
            }
        }

        function showView(view) {
            state.view = view;
            for (const option of ["search", "tree"]) {
                $(`show-${option}`).setAttribute("aria-pressed", String(view === option));
                $(`${option}-panel`).hidden = view !== option;
            }
            if (view === "tree" && !state.treeLoaded && !$("reload-tree").disabled) loadTree();
        }

        function setTask(message, error = false) {
            const task = $("buildmsg");
            task.hidden = !message;
            task.textContent = message;
            task.dataset.error = String(error);
        }

        async function updateVersion(version, path, options, pendingMessage) {
            if (state.busy) return;
            state.busy = true;
            $("build").disabled = true;
            $("open-import").disabled = true;
            $("submit-import").disabled = true;
            setTask(pendingMessage);
            try {
                const result = await getJson(path, options);
                const count = number.format(result.count);
                const removed = Number(result.removed);
                setTask(`${version} 已更新 · ${count} 条目${removed > 0 ? ` · 移除 ${number.format(removed)} 条旧记录` : ""}`);
                if ($("import-dialog").open) $("import-dialog").close();
                if (state.version === version) {
                    resetDetail();
                    clearTree();
                    emptyResults();
                    lastCodeRequest = "";
                    catalogNeedsReload = true;
                }
                if (active) await refresh();
            } catch (error) {
                const message = `${version} 更新失败 · ${error.message}`;
                setTask(message, true);
                if ($("import-dialog").open) {
                    $("import-status").hidden = false;
                    status("import-status", message, true);
                }
            } finally {
                state.busy = false;
                $("build").disabled = false;
                $("open-import").disabled = false;
                $("submit-import").disabled = false;
            }
        }

        function setCatalogVersion(version) {
            state.version = version;
            $("version").value = version;
            renderInfo();
            resetDetail();
            clearTree();
            emptyResults();
            search();
            if (state.view === "tree") loadTree();
        }

        $("version").addEventListener("change", (event) => setCatalogVersion(event.target.value));
        $("refresh").addEventListener("click", loadInfo);
        $("search-form").addEventListener("submit", (event) => {
            event.preventDefault();
            $("q").value = $("q").value.trim();
            state.query = $("q").value;
            search();
        });
        $("show-search").addEventListener("click", () => showView("search"));
        $("show-tree").addEventListener("click", () => showView("tree"));
        $("previous").addEventListener("click", () => search(Math.max(0, state.offset - pageSize)));
        $("next").addEventListener("click", () => {
            if (state.offset + pageSize < state.total) search(state.offset + pageSize);
        });
        $("reload-tree").addEventListener("click", loadTree);
        $("build").addEventListener("click", () => {
            const version = state.version;
            updateVersion(version, `/api/build/${version}`, {method: "POST"}, `正在下载并构建 ${version}…`);
        });
        $("open-import").addEventListener("click", () => {
            state.importingVersion = state.version;
            $("import-form").reset();
            $("import-status").hidden = true;
            $("import-target").textContent = `导入版本 · ${state.importingVersion}`;
            $("import-dialog").showModal();
        });
        $("close-import").addEventListener("click", () => $("import-dialog").close());
        $("import-form").addEventListener("submit", (event) => {
            event.preventDefault();
            const file = $("import-file").files[0];
            if (!file || state.busy) return;
            const version = state.importingVersion;
            $("import-status").hidden = false;
            status("import-status", `正在导入 ${file.name}…`);
            updateVersion(version, apiPath(`/api/import/${version}`, {filename: file.name}),
                {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file},
                `正在导入 ${version} 的本地 JSON…`);
        });

        function openWorkspace(view) {
            state.workspace = view;
            for (const option of ["catalog", "classification"]) {
                $(`${option}-workspace`).hidden = view !== option;
                $(`open-${option}`).setAttribute("aria-pressed", String(view === option));
            }
            if (view === "classification") loadClassificationSetup();
        }

        function renderClassificationSetup() {
            const config = classification.configured;
            if (!config) return;
            const badge = $("classification-service");
            badge.dataset.configured = String(config.configured);
            const modelLabel = config.configured ? `已配置模型 · ${config.model}` : "本地规则模式";
            status("classification-service", config.error ? "模型配置需要检查" : modelLabel, Boolean(config.error));
            const note = $("classification-provider-note");
            note.hidden = false;
            if (state.info ? !state.info.counts?.[config.version] : config.catalog_ready === false) {
                const open = textButton("前往目录", () => {
                    openWorkspace("catalog");
                    setCatalogVersion(config.version);
                    $("build").focus();
                });
                note.replaceChildren("请先下载或导入 HS 2022（H6）参考目录。", open);
                return;
            }
            note.textContent = config.error || (config.configured
                ? "查询时，产品描述和补充答案将发送至当前配置的模型服务。"
                : "本地规则适用于已覆盖的电机归类案例。");
        }

        async function loadClassificationSetup() {
            const req = nextRequest("classification-setup");
            try {
                const config = await getJson("/api/classification/status", {signal: req.signal});
                if (current("classification-setup", req)) {
                    classification.configured = config;
                    renderClassificationSetup();
                }
            } catch (error) {
                if (current("classification-setup", req)) {
                    classification.configured = null;
                    status("classification-service", `读取模型配置失败 · ${error.message}`, true);
                }
            }
        }

        function setClassificationBusy(busy) {
            $("classification-form").setAttribute("aria-busy", String(busy));
            $("product-description").readOnly = busy;
            $("classification-example").disabled = busy;
            $("submit-classification").disabled = busy;
            for (const input of $("classification-questions").querySelectorAll("input, select")) input.disabled = busy;
        }

        function showCandidateInCatalog(code, version) {
            openWorkspace("catalog");
            if (state.version !== version) setCatalogVersion(version);
            $("detail-heading").tabIndex = -1;
            $("detail-heading").focus();
            showCode(code, {fromBrowser: true});
        }

        function candidateCard(candidate, version) {
            const card = element("li", "classification-candidate");
            const head = element("div", "classification-candidate-top");
            head.append(element("code", "", candidate.code),
                element("span", "node-level", `${candidate.level} 位`),
                element("span", "node-level", candidate.status === "supported" ? "规则支持" : "待复核候选"));
            const meta = element("div", "classification-candidate-meta");
            meta.append(textButton("查看目录条目", () => showCandidateInCatalog(candidate.code, version)));
            meta.append(...tradeLinks(candidate.code, version, "用此候选查贸易数据"));
            if (candidate.source) meta.append(element("span", "", candidate.source));
            if (candidate.source_url) {
                try {
                    const url = new URL(candidate.source_url);
                    if (["https:", "http:"].includes(url.protocol)) {
                        const link = element("a", "", "查看来源");
                        link.href = url.href;
                        link.target = "_blank";
                        link.rel = "noopener noreferrer";
                        meta.append(link);
                    }
                } catch {
                    // The local catalog remains available when a source URL is unavailable.
                }
            }
            card.append(head, element("p", "classification-candidate-title", candidate.description));
            if (candidate.reason) card.append(element("p", "classification-candidate-reason", candidate.reason));
            if (candidate.evidence) card.append(element("p", "section-note", `原文「${candidate.evidence}」`));
            card.append(meta);
            return card;
        }

        function drawClassificationQuestions(questions) {
            const controls = questions.map((question, index) => {
                const label = element("label", "classification-question", question.label);
                const field = question.field;
                const input = element(question.options?.length ? "select" : "input");
                input.id = `${prefix}classification-answer-${index}`;
                label.htmlFor = input.id;
                if (question.options?.length) {
                    input.append(new Option("请选择", ""), ...question.options.map((option) => new Option(option, option)));
                } else {
                    input.type = "text";
                    input.maxLength = 500;
                }
                input.value = classification.answers.get(field) ?? "";
                input.addEventListener("input", () => {
                    const value = input.value.trim();
                    if (value) classification.answers.set(field, value);
                    else classification.answers.delete(field);
                });
                label.append(input);
                return label;
            });
            $("classification-questions").replaceChildren(...controls);
            $("classification-followup").hidden = !controls.length;
            $("submit-classification").textContent = controls.length ? "补充并更新结果" : "查找 HS 编码";
        }

        function drawClassification(result) {
            const assessments = {
                needs_details: "现有信息可用于筛选候选。补充关键特征可进一步判断。",
                candidates: "候选编码已与本地 HS 2022 目录核对。",
                insufficient: "当前信息尚不足以匹配候选编码。",
            };
            const facts = result.facts.map((fact) => {
                const row = element("div", "classification-fact");
                const value = element("dd", "", fact.value);
                const sources = {description: "由描述提取", answer: "用户确认"};
                if (fact.source) value.append(element("small", "", sources[fact.source] || fact.source));
                if (fact.evidence) value.append(element("p", "section-note", `原文「${fact.evidence}」`));
                row.append(element("dt", "", fact.label), value);
                return row;
            });
            $("classification-facts").replaceChildren(...facts);
            $("classification-fact-panel").hidden = !facts.length;
            const candidates = result.candidates.map((item) => candidateCard(item, result.version));
            $("classification-candidates").replaceChildren(...candidates);
            $("classification-candidates").hidden = !candidates.length;
            $("classification-notes").replaceChildren(...result.notes.map((note) => element("li", "", note)));
            $("classification-notes").hidden = !result.notes.length;
            const mode = result.mode === "llm" ? `LLM · ${result.model}` : "本地规则";
            status("classification-assessment", `${assessments[result.assessment] || "已完成本次查询。"} ${mode}。`);
            drawClassificationQuestions(result.questions);
        }

        function resetClassification() {
            classification.answers.clear();
            $("classification-candidates").hidden = true;
            $("classification-fact-panel").hidden = true;
            $("classification-notes").hidden = true;
            status("classification-request-status", "");
            status("classification-assessment", "提交产品描述后，可查看候选编码和判断依据。");
            drawClassificationQuestions([]);
        }

        $("open-catalog").addEventListener("click", () => openWorkspace("catalog"));
        $("open-classification").addEventListener("click", () => openWorkspace("classification"));
        $("classification-example").addEventListener("click", () => {
            $("product-description").value = "三相交流异步电动机，用于工业机械驱动，铭牌额定输出功率 7.5 kW，380 V，不带控制器，独立完整电机单独出货。";
            resetClassification();
            $("product-description").focus();
        });
        $("product-description").addEventListener("input", resetClassification);
        $("classification-form").addEventListener("submit", async (event) => {
            event.preventDefault();
            const description = $("product-description").value.trim();
            if (!description) {
                status("classification-request-status", "请先填写产品描述。", true);
                return;
            }
            if (classification.answers.size > 16) {
                status("classification-request-status", "请将补充答案合并到产品描述后重试。", true);
                return;
            }
            if ($("submit-classification").disabled) return;
            const req = nextRequest("classification");
            setClassificationBusy(true);
            status("classification-request-status", "正在归类…");
            $("classification-candidates").hidden = true;
            $("classification-fact-panel").hidden = true;
            $("classification-notes").hidden = true;
            status("classification-assessment", "正在核对候选编码…");
            try {
                const answers = Object.fromEntries(classification.answers);
                const result = await getJson("/api/classification", {
                    method: "POST", signal: req.signal,
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({description, answers}),
                });
                if (!current("classification", req)) return;
                drawClassification(result);
                status("classification-request-status", "");
            } catch (error) {
                if (current("classification", req)) {
                    status("classification-request-status", `归类失败 · ${error.message}`, true);
                    status("classification-assessment", "可以修改产品信息后重试。");
                }
            } finally {
                if (current("classification", req)) setClassificationBusy(false);
            }
        });

        function applyCodeLink() {
            const params = new URLSearchParams(location.search);
            const code = params.get("hs_code") || "";
            const version = params.get("hs_version") || "";
            const key = code + ":" + version;
            if (lastCodeRequest === key) return;
            lastCodeRequest = key;
            if (!/^[A-Z0-9]{1,20}$/.test(code)) return;
            openWorkspace("catalog");
            if (version && !["HS", "H6"].includes(version)) {
                resetDetail();
                status("detail-status", `当前目录没有 ${version} 版本，无法显示该版本的 ${code}。`);
                return;
            }
            if (version && state.version !== version) setCatalogVersion(version);
            return showCode(code);
        }

        function enter() {
            // Existing result cards can acquire a different country/month scope on return.
            for (const link of root.querySelectorAll("a.hs-trade-query")) {
                link.href = tradeConsoleUrl(link.dataset.hsCode, link.dataset.hsVersion, link.dataset.tradeView);
            }
            return refresh();
        }

        async function refresh() {
            active = true;
            const key = readAccessKey();
            if (previousAccessKey !== key) {
                previousAccessKey = key;
                for (const slot of Object.keys(requests)) cancelRequest(slot);
                resetDetail();
                clearTree();
                emptyResults();
                resetClassification();
                setClassificationBusy(false);
                state.info = null;
                classification.configured = null;
                lastCodeRequest = "";
                catalogNeedsReload = true;
            }
            const reads = [loadInfo(), applyCodeLink()];
            if (state.workspace === "classification") reads.push(loadClassificationSetup());
            if (catalogNeedsReload) {
                catalogNeedsReload = false;
                if (state.view === "tree") reads.push(loadTree());
                if (state.query) reads.push(search(state.offset));
            }
            await Promise.all(reads);
        }

        function leave() {
            active = false;
            cancelRequest("info");
            cancelRequest("classification-setup");
            $("refresh").disabled = false;
            // Reads and user-submitted writes may finish inside this retained panel.
            // Dismiss a top-layer dialog so that it cannot cover the next module.
            if ($("import-dialog").open) $("import-dialog").close();
        }

        return {enter, refresh, leave};
    }
})();
