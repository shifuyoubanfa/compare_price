"use strict";

const main = document.querySelector("#main");
const dialog = document.querySelector("#confirmation");
const modeLabel = document.querySelector("#mode");
const dimensions = [
  ["size", "屏幕尺寸"], ["chip", "芯片"], ["memory", "内存"], ["storage", "存储"],
];
const platformNames = {jd: "京东", taobao: "淘宝", pdd: "拼多多"};
const state = {
  request: null,
  destinationRequest: null,
  configuration: null,
  variant: null,
  offers: [],
  recognizedOffers: [],
  purchase: null,
  notice: "",
  mode: "",
};

function html(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function routeUrl(page, values = {}) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "") params.set(name, value);
  }
  return "#" + page + (params.size ? "?" + params : "");
}

function readRoute() {
  const parts = location.hash.slice(1).split("?");
  return {page: parts[0] || "home", args: Object.fromEntries(new URLSearchParams(parts.slice(1).join("?")))};
}

function navigate(page, args, replace = false) {
  const url = routeUrl(page, args);
  if (replace) history.replaceState(history.state, "", url);
  else if (location.hash !== url) history.pushState({from: location.hash || "#home"}, "", url);
  renderRoute();
  if (!replace) {
    window.scrollTo(0, 0);
    if (page !== "search") main.focus({preventScroll: true});
  }
}

function setMode(mode) {
  state.mode = mode;
  modeLabel.hidden = mode !== "demo";
}

function image(series) {
  const key = series.image;
  if (!["air", "pro"].includes(key)) return "";
  const src = document.body.dataset.images + key + ".webp";
  return '<img src="' + html(src) + '" alt="' + html(series.name) + ' 外观">';
}

function formattedAmount(value) {
  return (Number(value) / 100).toLocaleString("zh-CN", {
    minimumFractionDigits: Number(value) % 100 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

function bigPrice(value) {
  return '<span class="money"><small>¥</small>' + formattedAmount(value) + "</span>";
}

function observedAt(value) {
  const time = new Date(value);
  if (!Number.isFinite(time.getTime())) return "";
  return "采集于 " + time.toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

async function api(path, signal) {
  const response = await fetch("/api/" + path, {signal, headers: {Accept: "application/json"}, cache: "no-store"});
  if (!response.ok) {
    const error = new Error("请求失败");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function anchor(page, args, body, css = "") {
  return '<a class="' + css + '" href="' + html(routeUrl(page, args)) + '">' + body + "</a>";
}

function back(page, args, text) {
  return anchor(page, args, '<i aria-hidden="true"></i>' + html(text), "back");
}

function status(message, retry = false) {
  return '<div class="status-box" role="status">' + html(message)
    + (retry ? '<div><button class="text-action" data-action="retry">重新加载</button></div>' : "") + "</div>";
}

function home() {
  return '<section class="home"><h1>查同款<span>最低价</span></h1>'
    + '<p>输入商品名，就能比较各家店铺的价格。</p>'
    + anchor("search", {}, '<i class="lens" aria-hidden="true"></i>搜索商品，如 MacBook', "search-trigger")
    + anchor("series", {q: "MacBook Air"}, "<span>试试</span> MacBook Air", "try") + "</section>";
}

function search(args) {
  return '<section class="search-panel">' + back("home", {}, "首页") + '<h1>搜什么商品？</h1>'
    + '<form id="search-form" class="search-form"><i class="lens" aria-hidden="true"></i>'
    + '<input name="q" type="search" maxlength="180" aria-label="商品名称或型号" autocomplete="off" enterkeyhint="search"'
    + ' placeholder="输入商品名称或型号" required value="' + html(args.q) + '"><button class="primary">搜索</button></form>'
    + '<p class="hint">试试搜索</p><div class="chips">'
    + ["MacBook", "MacBook Air"].map(q => anchor("series", {q}, html(q))).join("") + "</div></section>";
}

async function seriesPage(args, signal) {
  const query = args.q || "MacBook";
  const header = anchor("search", {q: query}, '<i class="lens" aria-hidden="true"></i>' + html(query), "query-anchor")
    + '<h1>选择系列</h1><p class="subtitle">「' + html(query) + '」的搜索结果</p>';
  main.innerHTML = header + '<div class="hint" role="status">正在查找商品…</div>';
  const payload = await api("series?q=" + encodeURIComponent(query), signal);
  if (signal.aborted) return;
  setMode(payload.mode);
  if (!payload.items.length) {
    main.innerHTML = header + '<div class="hint">' + status("没有找到匹配的系列。")
      + anchor("search", {q: query}, "重新搜索", "text-action") + "</div>";
    return;
  }
  const cards = payload.items.map(series => anchor("config", {q: query, series: series.id},
    '<div class="card-heading"><h2>' + html(series.name) + '</h2><i class="chevron" aria-hidden="true"></i></div>'
    + (series.note ? '<p>' + html(series.note) + '</p>' : "")
    + (series.recognized_count > 0 ? '<p class="series-count">' + html(series.recognized_count) + ' 条识别报价</p>' : "")
    + image(series), "series-card"));
  main.innerHTML = header + '<div class="series-grid">' + cards.join("") + "</div>";
}

function numericValue(value) {
  const number = Number.parseFloat(value);
  return number * (String(value).endsWith("TB") ? 1024 : 1);
}

function orderedValues(values, dimension) {
  return [...new Set(values)].sort((a, b) => dimension === "chip"
    ? a.localeCompare(b, "en", {numeric: true})
    : numericValue(a) - numericValue(b) || a.localeCompare(b));
}

function configuration(items, args) {
  let pool = items;
  let ready = true;
  const rows = dimensions.map(([key, label]) => {
    const values = orderedValues(pool.map(item => item.attrs[key]), key);
    const enabled = ready;
    const selected = values.length === 1 ? values[0] : (ready && values.includes(args[key]) ? args[key] : null);
    if (selected) pool = pool.filter(item => item.attrs[key] === selected);
    else ready = false;
    return {key, label, values, selected, enabled};
  });
  const alternatives = ready && pool.length > 1 ? pool : [];
  const variant = ready && (pool.length === 1 ? pool[0] : pool.find(item => String(item.id) === args.sku));
  return {rows, alternatives, variant: variant || null};
}

function pills(row) {
  return '<div class="spec-row" role="group" aria-label="' + html(row.label) + '"><b>' + html(row.label)
    + '</b><div class="pills">' + row.values.map(value => '<button class="pill" data-dimension="' + row.key
      + '" data-value="' + html(value) + '" aria-pressed="' + (value === row.selected)
      + '"' + (row.enabled ? "" : " disabled") + ">" + html(value) + "</button>").join("") + "</div></div>";
}

function extraVariants(alternatives, variant) {
  if (!alternatives.length) return "";
  return '<div class="spec-row" role="group" aria-label="具体版本"><b>具体版本</b><div class="pills">'
    + alternatives.map(item => {
      const label = [item.color, item.details].filter(Boolean).join(" · ") || item.id;
      return '<button class="pill" data-dimension="sku" data-value="' + html(item.id) + '" aria-pressed="'
        + (variant?.id === item.id) + '">' + html(label) + "</button>";
    }).join("") + "</div></div>";
}

function specLine(variant) {
  return [...dimensions.map(([key, label]) => {
    const value = variant.attrs[key];
    return key === "memory" || key === "storage" ? value + " " + label : value;
  }), variant.color, variant.details].filter(Boolean).join(" · ");
}

function quoteContents(offers) {
  if (!offers.length) return "";
  const winner = offers[0];
  const venue = platformNames[winner.platform] || winner.platform;
  const other = offers.slice(1).map((offer, index) => '<button class="alt-line" data-buy="' + (index + 1) + '"><span>'
    + html(offer.shop) + ' · ' + html(platformNames[offer.platform] || offer.platform) + '</span><strong>¥'
    + formattedAmount(offer.price_fen) + "</strong></button>").join("");
  return '<div class="quote"><div class="quote-top"><b>同款最低价</b><span>已比 ' + offers.length + ' 家店铺</span></div>'
    + bigPrice(winner.price_fen) + '<div class="card-shop">' + html(winner.shop) + "</div>"
    + '<button class="primary" data-buy="0">去' + html(venue) + '购买</button><p class="observed">'
    + (state.mode === "demo" ? "演示报价" : "列表展示价") + (winner.observed_at ? " · " + html(observedAt(winner.observed_at)) : "")
    + "</p></div>" + (other ? '<details><summary>查看其他 ' + (offers.length - 1) + ' 家报价</summary>' + other + "</details>" : "");
}

function recognizedPriceLabel(offer) {
  const labels = [...(offer.conditions || [])];
  if (offer.price_kind === "from") labels.unshift("起售价");
  if (labels.length) return [...new Set(labels)].join(" · ");
  return {exact: "列表标价", conditional: "优惠条件价", unknown: "价格条件待核对"}[offer.price_kind] || "识别价";
}

function recognizedQuotes(offers, filterApplied) {
  if (!offers.length) return "";
  const rows = offers.map((offer, index) => {
    const platform = offer.platform_name || platformNames[offer.platform];
    const seller = [platform, offer.shop].filter(Boolean).join(" · ");
    return '<button type="button" class="recognized-row" data-recognized-buy="' + index + '">'
      + '<span class="recognized-seller">' + html(seller) + '</span>'
      + '<span class="recognized-title">' + html(offer.title) + '</span>'
      + '<span class="recognized-bottom"><span><strong>¥' + formattedAmount(offer.price_fen) + '</strong>'
      + ' <small>' + html(recognizedPriceLabel(offer)) + '</small></span>'
      + '<span class="recognized-go">查看商品 ›</span></span></button>';
  });
  return '<section class="recognized-quotes" aria-label="识别报价"><div class="quote-top"><b>识别报价</b><span>'
    + offers.length + ' 条商品</span></div><p class="recognized-note">'
    + (filterApplied ? "同系列商品，具体配置请到店铺核对。" : "以下是该系列的商品卡价格。选择配置可缩小范围。")
    + '</p>' + rows.slice(0, 3).join("")
    + (rows.length > 3 ? '<details><summary>查看其余 ' + (rows.length - 3) + ' 条报价</summary>'
      + rows.slice(3).join("") + '</details>' : "") + '</section>';
}

async function configPage(args, signal) {
  const cacheKey = JSON.stringify([args.series, args.q || ""]);
  const parent = back("series", {q: args.q}, "选择系列");
  if (state.configuration?.key !== cacheKey) {
    main.innerHTML = parent + status("正在读取可选配置…");
    const result = await api("series/" + encodeURIComponent(args.series) + "/variants?q=" + encodeURIComponent(args.q || ""), signal);
    if (signal.aborted) return;
    state.configuration = {key: cacheKey, ...result};
  }
  const data = state.configuration;
  setMode(data.mode);
  if (!data.items.length) {
    main.innerHTML = parent + status("当前没有匹配这一搜索条件的配置。");
    return;
  }
  const {rows, alternatives, variant} = configuration(data.items, args);
  state.variant = variant;
  const selected = rows.filter(row => row.selected && args[row.key]);
  state.recognizedOffers = (data.recognized_items || []).filter(offer => selected.every(row =>
    !offer.attrs?.[row.key] || offer.attrs[row.key] === row.selected));
  const colors = [...new Set(data.items.map(item => item.color).filter(Boolean))];
  const color = variant?.color || (colors.length === 1 ? colors[0] : "");
  main.innerHTML = parent + '<header class="model-strip"><div><h1>' + html(data.series.name) + "</h1>"
    + (color ? "<p>" + html(color) + "</p>" : "") + "</div>" + image(data.series) + "</header>"
    + '<div class="config-layout"><div><section class="config-card" aria-label="选择配置">' + rows.map(pills).join("")
    + extraVariants(alternatives, variant) + "</section>" + (variant?.details ? '<p class="spec-detail">'
      + html(variant.details) + "</p>" : "") + '</div><section aria-label="店铺报价" aria-live="polite">'
    + (state.notice ? '<p class="alert">' + html(state.notice) + "</p>" : "") + '<div id="quotePanel">'
    + (variant ? status("正在读取同款报价…")
      : recognizedQuotes(state.recognizedOffers, selected.length > 0) || '<p class="await">选好配置后，自动显示同款最低价。</p>')
    + "</div></section></div>";
  if (!variant) return;
  try {
    const result = await api("variants/" + encodeURIComponent(variant.id) + "/offers", signal);
    if (signal.aborted) return;
    if (result.mode !== data.mode) {
      state.configuration = null;
      document.querySelector("#quotePanel").innerHTML = status("数据来源已更新，请重新读取配置。", true);
      return;
    }
    if (String(result.variant.id) !== String(variant.id)) throw new Error("报价配置不一致");
    setMode(result.mode);
    state.offers = result.items;
    state.recognizedOffers = result.recognized_items || [];
    let content = quoteContents(state.offers) + recognizedQuotes(state.recognizedOffers, true);
    if (!content) {
      content = status(result.empty_scope === "catalog"
        ? "已收录机型，目前所有配置都没有可展示的店铺报价。" : "这套配置暂无已核实的店铺报价。");
      if (data.recognized_items?.length) {
        content += anchor("config", {series: args.series}, "查看该系列的识别报价", "text-action");
      } else if (result.suggested_series) {
        const suggestion = result.suggested_series;
        content += anchor("config", {series: suggestion.id},
          "查看 " + html(suggestion.name) + " 的 " + html(suggestion.recognized_count) + " 条识别报价", "text-action");
      } else if (result.empty_scope === "variant") {
        content += anchor("series", {q: "MacBook"}, "查看其他系列", "text-action");
      }
    }
    document.querySelector("#quotePanel").innerHTML = content;
  } catch (error) {
    if (!signal.aborted) document.querySelector("#quotePanel").innerHTML = status("暂时无法读取该配置的报价。", true);
  }
}

function configArgs(args) {
  const {offer, version, ...remaining} = args;
  return remaining;
}

async function merchantPage(args, signal) {
  const parent = back("config", configArgs(args), "返回同款报价");
  main.innerHTML = parent + status("正在读取演示商品…");
  try {
    const data = await api("offers/" + encodeURIComponent(args.offer) + "/destination?version=" + encodeURIComponent(args.version), signal);
    if (signal.aborted) return;
    if (data.kind !== "demo") {
      main.innerHTML = parent + status("该入口不提供演示商品页。");
      return;
    }
    setMode("demo");
    const {series, variant, offer} = data;
    const rows = [...dimensions.map(([key, title]) => [title, variant.attrs[key]]),
      ["颜色", variant.color], ["处理器", variant.details]].filter(([, value]) => value);
    main.innerHTML = parent + '<article class="merchant-card"><p class="muted">演示商品页</p>'
      + image(series) + bigPrice(offer.price_fen) + "<h1>" + html(series.name) + "</h1>"
      + '<p class="subtitle">' + html(offer.shop) + "</p><dl>" + rows.map(([title, value]) =>
        "<div><dt>" + html(title) + "</dt><dd>" + html(value) + "</dd></div>").join("") + "</dl></article>";
  } catch (error) {
    if (!signal.aborted) main.innerHTML = parent + status("这条报价已失效或暂时无法读取。", true);
  }
}

async function renderRoute() {
  state.request?.abort();
  state.destinationRequest?.abort();
  if (dialog.open) dialog.close();
  const request = new AbortController();
  state.request = request;
  state.offers = [];
  state.recognizedOffers = [];
  state.variant = null;
  const {page, args} = readRoute();
  if (page !== "config") state.notice = "";
  if (page !== "config" && page !== "demo") state.configuration = null;
  const titles = {home: "同款比价", search: "搜索", series: "选择系列", config: "选择配置", demo: "演示商品页"};
  document.title = page === "home" ? titles.home : (titles[page] || "首页") + " · 同款比价";
  try {
    if (page === "search") {
      main.innerHTML = search(args);
      main.querySelector("input").focus();
    } else if (page === "series") await seriesPage(args, request.signal);
    else if (page === "config" && args.series) await configPage(args, request.signal);
    else if (page === "demo" && args.offer && args.version) await merchantPage(args, request.signal);
    else main.innerHTML = home();
  } catch (error) {
    if (!request.signal.aborted) main.innerHTML = back("search", {q: args.q}, "返回搜索") + status("暂时无法读取商品数据。", true);
  }
}

function selectDimension(button) {
  const key = button.dataset.dimension;
  const value = button.dataset.value;
  const {args} = readRoute();
  if (args[key] === value) return;
  state.notice = "";
  args[key] = value;
  if (key !== "sku") delete args.sku;
  const derived = configuration(state.configuration.items, args);
  for (const row of derived.rows) {
    if (!row.enabled || !row.values.includes(args[row.key])) delete args[row.key];
  }
  navigate("config", args, true);
  const focused = Array.from(main.querySelectorAll("[data-dimension]")).find(option =>
    option.dataset.dimension === key && option.dataset.value === value);
  focused?.focus({preventScroll: true});
}

function openPurchase(button) {
  const recognized = button.dataset.recognizedBuy !== undefined;
  const offer = recognized ? state.recognizedOffers[Number(button.dataset.recognizedBuy)] : state.offers[Number(button.dataset.buy)];
  if (!offer || (!recognized && !state.variant)) return;
  state.purchase = {offer, recognized, variantId: state.variant?.id, seriesId: state.configuration.series.id, origin: button};
  const seller = offer.shop || offer.platform_name || platformNames[offer.platform];
  document.querySelector("#dialog-shop").textContent = seller + " · ¥" + formattedAmount(offer.price_fen)
    + (recognized ? " · " + recognizedPriceLabel(offer) : "");
  document.querySelector("#dialog-spec").textContent = recognized ? offer.title : state.configuration.series.name + " · " + specLine(state.variant);
  let note = "商家商品页可能恢复默认规格，请核对配置和实际售价。";
  if (recognized) note = "将打开这条报价对应的商品页，可在那里核对规格、优惠和当前价格。";
  if (state.mode === "demo") note = "本次为演示报价，将打开本站的示例商品页。";
  document.querySelector("#dialog-note").textContent = note;
  document.querySelector("#allow").disabled = false;
  dialog.showModal();
}

async function confirmPurchase() {
  const current = state.purchase;
  if (!current || !dialog.open) return;
  const {offer, recognized, variantId, seriesId} = current;
  document.querySelector("#allow").disabled = true;
  const request = new AbortController();
  state.destinationRequest = request;
  try {
    const resource = recognized ? "recognized-offers/" : "offers/";
    const dest = await api(resource + encodeURIComponent(offer.id) + "/destination?version=" + encodeURIComponent(offer.version), request.signal);
    if (request.signal.aborted || !dialog.open || current !== state.purchase) return;
    const sameProduct = recognized ? dest.series.id === seriesId : String(dest.variant.id) === String(variantId);
    if (!sameProduct || String(dest.offer.id) !== String(offer.id)
      || String(dest.offer.version) !== String(offer.version) || dest.offer.price_fen !== offer.price_fen
      || dest.offer.shop !== offer.shop || dest.offer.platform !== offer.platform) throw new Error("购买目标已变更");
    if (dest.kind === "demo" && state.mode === "demo") {
      const {args} = readRoute();
      dialog.close();
      navigate("demo", {...args, offer: offer.id, version: offer.version});
    } else if (dest.kind === "external" && state.mode === "live") {
      const target = new URL(dest.url);
      if (target.protocol !== "https:") throw new Error("无效商品入口");
      dialog.close();
      location.assign(target.href);
    } else throw new Error("无法打开此商品");
  } catch (error) {
    if (request.signal.aborted) return;
    state.notice = [409, 410].includes(error.status)
      ? "这条报价已变更或失效。请按最新报价重新选择店铺。" : "这次未能打开商品页。请核对最新报价后重试。";
    state.configuration = null;
    dialog.close();
    renderRoute();
  }
}

document.addEventListener("submit", event => {
  if (event.target.id !== "search-form") return;
  event.preventDefault();
  const query = event.target.elements.q.value.trim();
  if (query) navigate("series", {q: query});
});

document.addEventListener("click", event => {
  const control = event.target.closest("button, a");
  if (!control) return;
  if (control.classList.contains("skip")) {
    event.preventDefault();
    main.focus();
  } else if (control.tagName === "A" && control.hash && !event.ctrlKey && !event.metaKey
             && !event.shiftKey && !event.altKey && event.button === 0) {
    event.preventDefault();
    if (control.classList.contains("back") && history.state?.from === control.hash) {
      history.back();
    } else {
      const [page, query] = control.hash.slice(1).split("?");
      navigate(page, Object.fromEntries(new URLSearchParams(query)));
    }
  } else if (control.dataset.dimension) selectDimension(control);
  else if (control.dataset.buy !== undefined || control.dataset.recognizedBuy !== undefined) openPurchase(control);
  else if (control.id === "allow") confirmPurchase();
  else if (control.dataset.action === "retry") renderRoute();
});

dialog.addEventListener("close", () => {
  state.destinationRequest?.abort();
  state.purchase?.origin.focus({preventScroll: true});
  state.purchase = null;
});
window.addEventListener("hashchange", renderRoute);
window.addEventListener("pageshow", event => {
  if (event.persisted) {
    state.configuration = null;
    renderRoute();
  }
});
renderRoute();
