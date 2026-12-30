/* One console route per trade view. Only product identifiers cross data providers.
   Reporter and partner codes belong to the provider that issued them. */
window.TradeWorkspace = {
  create({consolePath, navigate, replace, readKey}) {
    const $ = id => document.getElementById(id);
    const tabs = Array.from(document.querySelectorAll("[data-trade-section]"));
    const root = document.body.dataset.rootPath;
    const routes = new Map();
    const panels = {
      customs: window.TradeCustoms, gta: window.TradeGta, tariffs: window.TradeTariffs,
    };
    const isPanel = view => Object.hasOwn(panels, view);
    let active = "", section = "", last = "", recentStats = "";
    const path = params => consolePath + (params.size ? "?" + params : "") + "#comtrade";
    function alias(url) {
      for (const name of Object.keys(panels)) {
        if (url.pathname.replace(/\/$/, "") === root + "/" + name) {
          if (name === "gta" || name === "tariffs") {
            return destination(name, [url.searchParams.get("hs_code"), url.searchParams.get("hs_version")]);
          }
          url.searchParams.set("trade_view", name);
          return path(url.searchParams);
        }
      }
      return null;
    }
    const entry = document.body.dataset.tradeEntry;
    if (isPanel(entry)) {
      const params = new URLSearchParams(location.search);
      params.set("trade_view", entry);
      history.replaceState(null, "", path(params));
    }

    // Keep an unfinished local filter separate from the query that produced the
    // displayed results. Only these forms are eligible, never credentials or files.
    const drafts = new Map();
    for (const [view,id] of [["analysis","ta-form"],["observations","ct-observation-form"],["tariffs","tf-query"]]) {
      const form = $(id);
      form.addEventListener("input", () => {
        const fields = [...form.querySelectorAll("input[id],select[id]")].map(e => [e.id,e.value]);
        drafts.set(view, {href:location.href, fields});
      });
      form.addEventListener("submit", () => drafts.delete(view), true);
    }
    function restoreDraft() {
      const draft = drafts.get(active);
      if (draft?.href !== location.href) return;
      for (const [id,value] of draft.fields) $(id).value = value;
    }
    function closeDialogs() {
      document.querySelectorAll("#page-comtrade dialog[open]").forEach(dialog => dialog.close());
    }
    function remember() {
      if (!active) return;
      last = location.href;
      routes.set(section, last);
      if (section === "comtrade") recentStats = last;
    }
    function record(view, values) {
      if (view !== active) return;
      const params = new URLSearchParams({trade_view:view});
      for (const [k,v] of Object.entries(values)) {
        if (v !== undefined && v !== null && v !== "") params.set(k, v);
      }
      replace(path(params));
      remember();
    }
    function product() {
      if (active === "analysis") return [$("ta-code").value, $("ta-version").value];
      if (active === "observations") return [$("ct-obs-code").value, $("ct-obs-classification").value];
      if (active === "gta") {
        const selected = !$("gta-detail").hidden && $("gta-goods").value;
        return [selected || $("gta-hs").value, $("gta-edition").value];
      }
      if (active === "tariffs") return [$("tf-hs").value, new URLSearchParams(location.search).get("hs_version")];
      return [];
    }
    function destination(target, source = product()) {
      if (section === target) return location.href;
      if (target === "comtrade" && recentStats) return recentStats;
      const old = routes.get(target);
      const params = old ? new URL(old).searchParams : new URLSearchParams();
      if (target !== "comtrade") params.set("trade_view",target);
      const [code,edition] = source;
      if ((target === "tariffs" || target === "gta") && /^\d{6}$/.test(code?.trim())) {
        if (params.get("hs_code") !== code.trim()) {
          params.delete("batch");
          params.delete("page");
        }
        params.set("hs_code", code.trim());
        if (/^H[0-6]$/.test(edition)) params.set("hs_version",edition);
        else params.delete("hs_version");
      }
      return path(params);
    }
    function follow(event) {
      const link = event.target.closest?.("a[href]");
      if (!link || link.target || link.hasAttribute("download")) return;
      const url = new URL(link.href, location.href);
      if (url.origin !== location.origin) return;
      const target = link.dataset.tradeSection;
      let href = target ? destination(target) : alias(url);
      if (!href && link.closest("#page-comtrade") && url.pathname === consolePath &&
          ["#comtrade","#hs-catalog"].includes(url.hash)) href = url.href;
      if (!href) return;
      link.href = href;
      if (event.type !== "click" || event.defaultPrevented || event.button > 0 ||
          event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      navigate(href);
    }
    for (const ev of ["pointerdown","click","contextmenu"]) document.addEventListener(ev, follow);
    function show(view) {
      const next = isPanel(view) ? view : "comtrade";
      if (section && section !== next) {
        closeDialogs();
        window.scrollTo(0,0);
      }
      section = next;
      active = view;
      remember();
      for (const tab of tabs) {
        const name = tab.dataset.tradeSection;
        if (name === section) tab.setAttribute("aria-current","page");
        else tab.removeAttribute("aria-current");
        tab.href = destination(name);
      }
      $("ct-nav").hidden = section !== "comtrade";
      for (const name of Object.keys(panels)) $("trade-"+name).hidden = name !== section;
      document.body.classList.add("trade-active");
    }
    function leave() {
      closeDialogs();
      active = section = "";
      document.body.classList.remove("trade-active");
    }
    function load(view, force) {
      const params = new URLSearchParams(location.search);
      return panels[view].enter(params, force, readKey(), values => record(view, values));
    }
    return { show, leave, load, isPanel, record, restoreDraft, home: () => last || consolePath+"#comtrade" };
  }
};
