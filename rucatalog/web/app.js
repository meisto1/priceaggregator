"use strict";

const byId = (id) => document.getElementById(id);
const money = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
const time = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow",
});
const shortDate = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", timeZone: "Europe/Moscow" });
const palette = ["#5140cb", "#097451", "#9d4708", "#953d8f", "#235de3"];
const shareAlike = { name: "CC BY-SA 4.0", url: "https://creativecommons.org/licenses/by-sa/4.0/" };
const publicDomain = { name: "CC0 1.0", url: "https://creativecommons.org/publicdomain/zero/1.0/" };
const applePhotos = new Map([
  ["MTP03HN/A", {
    asset: "iphone-15-black.webp", author: "ThePhotoGraphIc", source: "Back_of_iPhone_15.jpg", license: shareAlike,
  }],
  ["MYEA3HN/A", {
    asset: "iphone-16-pink.webp", author: "メイド理世", source: "Back_view_of_iPhone_16_in_Pink.jpg", license: shareAlike,
  }],
  ["MG6L4HN/A", {
    asset: "iphone-17-blue.webp", author: "Ahmad Ali Karim", source: "Mist_Blue_iPhone_17_(cropped).jpg",
    license: publicDomain,
  }],
  ["MG8H4ZA/A", {
    asset: "iphone-17-pro-orange.webp", author: "茅野ふたば",
    source: "IPhone_17_Pro_backside_(Cosmic_Orange)_(Oct_1,_2025).jpg", license: shareAlike,
  }],
]);
const defaultCategories = ["Смартфоны", "Компьютеры", "Аудио", "ТВ и видео", "Бытовая техника", "Аксессуары"];
const pageSize = 25;
let results = [];
let rendered = 0;
let selected = null;
let category = "";
let groups = [];
let searchVersion = 0;
let selectionVersion = 0;
let points = [];
let observations = [];
let historyAsOf = 0;
let historyError = "";
let storeColors = new Map();

async function get(path) {
  const response = await fetch(path).catch(() => { throw new Error("Сервис временно недоступен. Попробуйте ещё раз."); });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Ошибка сервиса");
  return data;
}

function status(id, message, error = false) {
  const element = byId(id);
  element.textContent = message;
  element.toggleAttribute("data-error", error);
}

function groupLabel(product) {
  return [product.category, product.series].filter(Boolean).join(" / ");
}

function productPhoto(product) {
  if (product.brand?.toLowerCase() === "apple") return applePhotos.get(product.mpn?.toUpperCase());
}

function itemVisual(element, photo) {
  element.replaceChildren();
  element.toggleAttribute("data-photo", Boolean(photo));
  if (!photo) return;

  const image = new Image();
  image.alt = "";
  image.decoding = "async";
  image.addEventListener("error", () => {
    if (image.parentElement !== element) return;
    image.remove();
    element.removeAttribute("data-photo");
  }, { once: true });
  element.append(image);
  image.src = `/assets/products/${photo.asset}`;
}

function cell(row, text) {
  const element = row.insertCell();
  element.textContent = text;
  if (row.hasAttribute("role")) element.setAttribute("role", "cell");
  return element;
}

function showMore() {
  for (const product of results.slice(rendered, rendered + pageSize)) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    const art = document.createElement("span");
    const description = document.createElement("span");
    const title = document.createElement("span");
    const price = document.createElement("span");
    const [model, storage] = product.title.split(/ (?=[0-9]+\s*(?:ГБ|ТБ|GB|TB)(?:[,\s]|$))/i, 2);
    const variant = storage || product.series || product.category;
    art.className = "item-visual";
    art.setAttribute("aria-hidden", "true");
    itemVisual(art, productPhoto(product));
    title.className = "result-model";
    title.textContent = model;
    description.append(title);
    if (variant) {
      const specs = document.createElement("span");
      specs.className = "result-variant";
      specs.textContent = variant;
      description.append(specs);
    }
    price.className = "result-price";
    price.textContent = product.min_available_price
      ? `от ${money.format(product.min_available_price)}` : "Нет актуальной цены";
    description.append(price);
    button.append(art, description);
    button.dataset.id = product.id;
    button.type = "button";
    button.setAttribute("aria-current", String(product.id === selected));
    button.addEventListener("click", event => selectProduct(product, event));
    item.append(button);
    byId("results").append(item);
  }
  rendered += pageSize;
  byId("more").hidden = rendered >= results.length;
}

function renderCategories() {
  const bar = byId("categories");
  const names = new Map(defaultCategories.map(name => [name.toLowerCase(), name]));
  for (const group of groups) {
    if (!names.has(group.category.toLowerCase())) names.set(group.category.toLowerCase(), group.category);
  }
  for (const name of ["", ...names.values()]) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.category = name;
    button.textContent = name || "Все товары";
    button.setAttribute("aria-pressed", String(name === category));
    button.addEventListener("click", () => {
      if (category === name) return;
      category = name;
      for (const choice of bar.querySelectorAll("button")) {
        choice.setAttribute("aria-pressed", String(choice.dataset.category === category));
      }
      updateSeries();
      search();
    });
    item.append(button);
    bar.append(item);
  }
}

function updateSeries() {
  const series = byId("series");
  const values = groups.filter(group => group.category.toLowerCase() === category.toLowerCase() && group.series);
  const isPhone = category === "Смартфоны";
  byId("series-field").hidden = !values.length;
  byId("series-label").textContent = isPhone ? "Серия" : "Подкатегория";
  series.replaceChildren(new Option(isPhone ? "Все серии" : "Все подкатегории", ""));
  for (const group of values) series.add(new Option(group.series, group.series));
  byId("search").classList.toggle("with-series", values.length > 0);
}

async function search() {
  const version = ++searchVersion;
  const params = new URLSearchParams();
  const query = byId("query").value.trim();
  const series = byId("series").value;
  const maximum = byId("max-price").value.trim();
  const sort = byId("sort").value;
  if (query) params.set("q", query);
  if (category) params.set("category", category);
  if (series) params.set("series", series);
  if (maximum) params.set("max_price", maximum);
  if (sort !== "title") params.set("sort", sort);
  if (byId("available").checked) params.set("available", "1");
  status("search-status", "Загружаем товары…");
  try {
    const products = await get(`/catalog?${params}`);
    if (version !== searchVersion) return;
    results = products;
    rendered = 0;
    byId("results").replaceChildren();
    byId("count").textContent = String(products.length);
    const emptyCategory = category && !groups.some(group => group.category.toLowerCase() === category.toLowerCase());
    const emptyMessage = emptyCategory ? "В этой категории пока нет товаров." : "Товары не найдены.";
    status("search-status", results.length ? "" : emptyMessage);
    byId("detail").hidden = !results.length;
    showMore();
    if (products.length) {
      selectProduct(products.find(item => item.id === selected) || products[0]);
    } else {
      ++selectionVersion;
      selected = null;
      byId("product-name").textContent = "Товар не выбран";
      byId("product-category").textContent = "";
      byId("product-visual").hidden = true;
      byId("minimum-summary").hidden = true;
      status("product-status", "");
      byId("offer-data").hidden = true;
      byId("product-data").hidden = true;
    }
  } catch (error) {
    if (version === searchVersion) status("search-status", error.message, true);
  }
}

async function selectProduct(product, event) {
  const version = ++selectionVersion;
  selected = product.id;
  for (const button of byId("results").querySelectorAll("button")) {
    button.setAttribute("aria-current", String(button.dataset.id === selected));
  }
  const title = byId("product-name");
  title.textContent = product.title;
  byId("product-category").textContent = groupLabel(product);
  const photo = productPhoto(product);
  const visual = byId("product-visual");
  itemVisual(visual, photo);
  visual.hidden = false;
  byId("photo-credit").hidden = !photo;
  if (photo) {
    const source = byId("photo-source");
    source.href = `https://commons.wikimedia.org/wiki/File:${encodeURIComponent(photo.source)}`;
    source.textContent = photo.author;
    const license = byId("photo-license");
    license.href = photo.license.url;
    license.textContent = photo.license.name;
  }
  status("product-status", "Загружаем предложения…");
  byId("offer-data").hidden = true;
  byId("product-data").hidden = true;
  byId("minimum-summary").hidden = true;
  if (event && window.matchMedia("(max-width: 700px)").matches) {
    if (event.detail === 0) title.focus({ preventScroll: true });
    const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
    byId("detail").scrollIntoView({ behavior, block: "start" });
  }
  try {
    const path = `/products/${encodeURIComponent(product.id)}`;
    const [cardResult, historyResult] = await Promise.allSettled([get(`${path}?fresh=1`), get(`${path}/history`)]);
    if (version !== selectionVersion) return;
    if (cardResult.status === "rejected") throw cardResult.reason;
    const card = cardResult.value;
    title.textContent = card.title;
    byId("product-category").textContent = groupLabel(card);
    showOffers(card);
    historyAsOf = Date.parse(card.as_of);
    observations = historyResult.status === "fulfilled"
      ? historyResult.value.filter(point => Date.parse(point.observed_at) <= historyAsOf) : [];
    historyError = historyResult.status === "rejected" ? "Не удалось загрузить историю цен." : "";
    const store = byId("store");
    store.options.length = 1;
    const names = [...new Set(observations.map(point => point.source_id))].sort();
    storeColors = new Map(names.map((name, index) => [name, palette[index % palette.length]]));
    for (const name of names) {
      store.add(new Option(name, name));
    }
    byId("product-data").hidden = false;
    showHistory();
  } catch (error) {
    if (version === selectionVersion) status("product-status", error.message, true);
  }
}

function showOffers(card) {
  const minimum = card.min_available_price;
  byId("minimum").textContent = minimum ? money.format(minimum) : "";
  byId("minimum-summary").hidden = !minimum;
  status("product-status", minimum ? "" : "Нет доступных предложений со свежей ценой.");
  byId("offers").replaceChildren();
  for (const offer of card.offers) {
    const row = byId("offers").insertRow();
    row.setAttribute("role", "row");
    cell(row, offer.source_id);
    const stock = cell(row, offer.available ? "В наличии" : "Нет в наличии");
    stock.className = offer.available ? "stock-indicator in-stock" : "stock-indicator";
    const price = cell(row, money.format(offer.price));
    if (offer.available && minimum) {
      const difference = Number(offer.price) - Number(minimum);
      const note = document.createElement("span");
      if (difference === 0) row.classList.add("leading-offer");
      note.className = difference > 0 ? "price-note" : "price-note best-price";
      note.textContent = difference > 0 ? `+${money.format(difference)}` : "Лучшая цена";
      price.append(note);
    }
    const action = cell(row, "—");
    if (offer.url && /^https?:\/\//i.test(offer.url)) {
      const link = document.createElement("a");
      link.href = offer.url;
      link.rel = "noopener noreferrer";
      link.target = "_blank";
      link.textContent = "В магазин";
      link.className = "merchant-link";
      link.setAttribute("aria-label", `В магазин «${offer.source_id}»`);
      action.replaceChildren(link);
    }
  }
  byId("offer-data").hidden = !card.offers.length;
}

function showHistory() {
  const period = byId("period").value;
  const store = byId("store").value;
  const lower = period === "all" ? -Infinity : historyAsOf - Number(period) * 86_400_000;
  points = observations.filter(point =>
    (!store || point.source_id === store) && Date.parse(point.observed_at) >= lower
  );
  byId("history").replaceChildren();
  for (const point of points) {
    const row = byId("history").insertRow();
    cell(row, point.source_id);
    cell(row, time.format(new Date(point.observed_at)));
    cell(row, money.format(point.price));
  }
  if (historyError || !points.length) {
    status("history-caption",
      historyError || (observations.length ? "За выбранный период нет наблюдений." : "История пока пуста."),
      Boolean(historyError));
  } else {
    const first = Date.parse(points[0].observed_at);
    const last = Date.parse(points.at(-1).observed_at);
    status("history-caption", last - first < 60_000
      ? `Снимок цен от ${time.format(last)} МСК.`
      : `${time.format(first)} — ${time.format(last)} МСК`);
  }
  const legend = byId("chart-legend");
  legend.replaceChildren();
  for (const name of [...new Set(points.map(point => point.source_id))].sort()) {
    const item = document.createElement("li");
    item.textContent = name;
    item.style.setProperty("--series-color", storeColors.get(name));
    legend.append(item);
  }
  legend.hidden = !points.length;
  byId("history-summary").textContent = `Показать значения (${points.length})`;
  byId("history-details").hidden = !points.length;
  byId("chart").hidden = !points.length;
  drawChart();
}

function drawChart() {
  const canvas = byId("chart");
  if (!points.length || !canvas.clientWidth) return;
  const scale = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const data = points.map((point) => ({ ...point, x: Date.parse(point.observed_at), y: Number(point.price) }));
  const limits = data.reduce((range, point) => ({
    first: Math.min(range.first, point.x), last: Math.max(range.last, point.x),
    low: Math.min(range.low, point.y), high: Math.max(range.high, point.y),
  }), { first: Infinity, last: -Infinity, low: Infinity, high: -Infinity });
  const seriesByStore = new Map();
  const left = 88;
  const plotWidth = Math.max(12, width - left - 18);
  const plotHeight = height - 48;
  const oneSnapshot = limits.last - limits.first < 60_000;
  const x = (n) => left + (oneSnapshot ? .5 : (n - limits.first) / (limits.last - limits.first)) * plotWidth;
  const y = (n) => 14 + (limits.high === limits.low ? .5 : (limits.high - n) / (limits.high - limits.low)) * plotHeight;
  ctx.font = "12px system-ui";
  ctx.fillStyle = "#565f76";
  for (const value of new Set([limits.high, (limits.high + limits.low) / 2, limits.low])) {
    ctx.fillText(money.format(value), 8, y(value) + 4, left - 14);
    ctx.strokeStyle = "#dde2ef";
    ctx.beginPath();
    ctx.moveTo(left, y(value));
    ctx.lineTo(width - 10, y(value));
    ctx.stroke();
  }
  for (const point of data) {
    if (!seriesByStore.has(point.source_id)) seriesByStore.set(point.source_id, []);
    seriesByStore.get(point.source_id).push(point);
  }
  if (oneSnapshot) {
    ctx.textAlign = "center";
    ctx.fillText(shortDate.format(limits.last), x(limits.last), height - 10);
  } else {
    ctx.fillText(shortDate.format(limits.first), left, height - 10);
    ctx.textAlign = "right";
    ctx.fillText(shortDate.format(limits.last), width - 10, height - 10);
  }
  for (const [source, series] of seriesByStore) {
    const color = storeColors.get(source);
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    series.forEach((point, i) => (i ? ctx.lineTo(x(point.x), y(point.y)) : ctx.moveTo(x(point.x), y(point.y))));
    ctx.stroke();
    for (const point of series) {
      ctx.beginPath();
      ctx.arc(x(point.x), y(point.y), 4, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

byId("search").addEventListener("submit", (event) => {
  event.preventDefault();
  search();
});
byId("search").addEventListener("reset", () => requestAnimationFrame(() => search()));
byId("more").addEventListener("click", showMore);
byId("period").addEventListener("change", showHistory);
byId("store").addEventListener("change", showHistory);
window.addEventListener("resize", drawChart);

get("/catalog/groups")
  .then(value => { groups = value; }, () => {})
  .finally(() => {
    renderCategories();
    search();
  });
