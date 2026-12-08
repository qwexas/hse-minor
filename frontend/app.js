const view = document.querySelector("#view");
const title = document.querySelector("#page-title");
const statusMessage = document.querySelector("#status");
const errors = document.querySelector("#errors");
const retry = document.querySelector("#retry");
const navigation = [...document.querySelectorAll(".navigation a")];

const groupNames = {
  low: "Низкая продуктивность",
  mid: "Средняя продуктивность",
  high: "Высокая продуктивность",
};
const groupRanges = { low: "Удой < 28 кг/сут.", mid: "28 ≤ удой < 35 кг/сут.", high: "Удой ≥ 35 кг/сут." };
const importKinds = {
  cows: ["Измерения удоя", "Идентификаторы коров, даты, удой, жирность и белок."],
  feeds: ["Справочник кормов", "Наименование, цена, питательность и допустимые количества."],
  norms: ["Нормы питательности", "Ограничения по энергии, протеину и сухому веществу."],
  base_rations: ["Исходные рационы", "Количество каждого корма для трёх групп."],
};
const mappedErpFields = new Set([
  "ЦенаЗаКг", "СухоеВещество", "Энергия", "Протеин", "МинимумКг", "МаксимумКг", "Концентрат",
]);
const exchangeKinds = {
  prices: "Цены кормов",
  requirement: "Требование на корма",
  anomaly: "Заявка на проверку данных",
};
const exchangeStatuses = {
  sent: "Отправлено",
  failed: "Ошибка",
  disabled: "Не настроено",
  pending: "Отправляется",
};

const numbers = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
const shortNumbers = new Intl.NumberFormat("ru-RU", {
  notation: "compact", maximumFractionDigits: 1,
});
const dates = new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeZone: "UTC" });
const timestamps = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });
const absent = "Нет данных";

let state;
let mutationPending = false;
let chartObserver;
let routeRequest = 0;
let draftGroupBy;
let draftDate;

function node(tag, attributes, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.append(...children);
  return element;
}

function readout(value, format = numbers) {
  return value == null ? absent : format.format(value);
}

function percent(value) {
  return value == null ? absent : `${numbers.format(value)} %`;
}

function dateLabel(value) {
  return value ? dates.format(new Date(`${value}T00:00:00Z`)) : absent;
}

function timestampLabel(value) {
  return value ? timestamps.format(new Date(value)) : absent;
}

function errorText(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return "Проверьте значения полей и повторите действие.";
  return detail?.message || "Сервер не смог выполнить запрос.";
}

async function request(path, { method = "GET", data, form } = {}) {
  const options = { method };
  if (form) options.body = form;
  if (data) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(data);
  }
  const response = await fetch(`/api${path}`, options);
  const payload = await response.json().catch(() => null);
  if (response.ok && payload) return payload;
  const error = new Error(errorText(payload?.detail));
  error.alerts = payload?.detail?.alerts;
  throw error;
}

function alertList(items) {
  return node("ul", { class: "alert-list" }, ...items.map(({ level, message, row }) =>
    node("li", { class: level === "warning" ? "alert warning" : "alert" },
      node("strong", {}, level === "warning" ? "Предупреждение." : "Ошибка."),
      row == null ? message : `Строка ${row}. ${message}`,
    ),
  ));
}

function showError(error) {
  const items = error.alerts?.length ? error.alerts : [
    { level: "error", message: error instanceof TypeError ? "Сервер недоступен. Проверьте подключение и повторите действие." : error.message },
  ];
  errors.replaceChildren(alertList(items));
}

function button(text, options = {}) {
  return node("button", { type: "button", class: "button", ...options }, text);
}

function link(text, href, className = "button secondary compact") {
  return node("a", { href, class: className }, text);
}

function heading(name, subtitle) {
  const contents = [node("h2", {}, name)];
  if (subtitle) contents.push(node("p", {}, subtitle));
  return node("header", { class: "section-heading" }, ...contents);
}

function empty(message) {
  return node("p", { class: "empty" }, message);
}

function cell(value, className = "") {
  return node("td", { class: className }, value);
}

function table(label, columns, rows, { className = "" } = {}) {
  const headers = columns.map(([text, className]) => node("th", {
    scope: "col", class: className || "",
  }, text));
  const caption = node("caption", { class: "sr-only" }, label);
  const body = node("tbody", {}, ...rows.map((cells) => node("tr", {}, ...cells)));
  const result = node("table", { class: className }, caption,
    node("thead", {}, node("tr", {}, ...headers)), body,
  );
  const container = node("div", {
    class: "table-wrap", role: "region", "aria-label": label, tabindex: "0",
  }, result);
  return container;
}

function pager(label, columns, values, rowFor) {
  const container = node("div", {});
  const pageSize = 15;
  let page = 0;

  function draw(focus) {
    const start = page * pageSize;
    const navigator = node("div", { class: "table-pagination" });
    const buttons = [["Назад", -1], ["Вперёд", 1]].map(([label, direction]) => {
      const control = button(label, { class: "button secondary compact" });
      control.disabled = page + direction < 0 || (page + direction) * pageSize >= values.length;
      control.onclick = () => {
        page += direction;
        draw(direction);
      };
      return control;
    });
    navigator.append(node("span", { "aria-live": "polite" },
      `${start + 1}–${Math.min(start + pageSize, values.length)} из ${values.length}`),
      node("div", {}, ...buttons),
    );
    container.replaceChildren(table(label, columns, values.slice(start, start + pageSize).map(rowFor)));
    if (values.length > pageSize) container.append(navigator);
    if (focus !== undefined) {
      const preferred = buttons[focus === 1 ? 1 : 0];
      (preferred.disabled ? buttons.find((control) => !control.disabled) : preferred)?.focus();
    }
  }

  if (values.length) draw();
  else container.append(empty("Записей пока нет."));
  return container;
}

function metric(label, value, note, className = "", negative = false) {
  return node("div", { class: className },
    node("dt", {}, label),
    node("dd", { class: negative ? "negative" : "" }, value),
    node("small", {}, note),
  );
}

function metrics(calculation) {
  const herd = calculation || state.herd;
  return node("dl", { class: "metrics" },
    metric("Поголовье", readout(herd.cow_count), "коров в выборке"),
    metric("Исходный рацион", readout(calculation?.baseline_cost_rub, rubles), "на всё стадо в сутки"),
    metric("Оптимальный рацион", readout(calculation?.optimized_cost_rub, rubles), "на всё стадо в сутки"),
    metric("Экономия", readout(calculation?.savings_rub, rubles), percent(calculation?.savings_pct),
      "metric-savings", calculation?.savings_rub < 0),
  );
}

function calculationForm(calculation) {
  const field = node("input", { id: "reference-date", name: "reference_date", type: "date" });
  if (state.herd.date_min) field.min = state.herd.date_min;
  if (state.herd.date_max) field.max = state.herd.date_max;
  const previous = calculation || state.history.at(-1);
  const preferredDate = draftDate || previous?.reference_date;
  field.value = preferredDate && preferredDate >= field.min && preferredDate <= field.max
    ? preferredDate : state.herd.date_max || "";
  field.onchange = () => { draftDate = field.value; };
  const mode = node("select", { id: "group-by", name: "group_by" },
    node("option", { value: "forecast" }, "Прогноз удоя на завтра"),
    node("option", { value: "observed" }, "Фактический удой"),
  );
  mode.value = draftGroupBy || (previous ? previous.group_by || "observed" : "forecast");
  mode.onchange = () => { draftGroupBy = mode.value; };
  const submit = button("Рассчитать рационы", { type: "submit" });
  submit.disabled = !state.herd.record_count;
  const form = node("form", { class: "action-line", "aria-labelledby": "calc-heading" },
    node("div", { class: "action-text" },
      node("h2", { id: "calc-heading" }, "Расчёт на дату"),
      node("p", {}, calculation
        ? `Последний расчёт за ${dateLabel(calculation.reference_date)}`
        : "Выберите дату и запустите расчёт."),
    ),
    node("div", { class: "field" }, node("label", { for: field.id }, "Дата данных"), field),
    node("div", { class: "field" }, node("label", { for: mode.id }, "Группировать по"), mode),
    submit,
  );
  form.onsubmit = (event) => {
    event.preventDefault();
    const data = { group_by: mode.value };
    if (field.value) data.reference_date = field.value;
    mutate(form, "Рассчитываем рационы…", async () => {
      const result = await request("/calculate", { method: "POST", data });
      return result.status === "infeasible"
        ? "Расчёт завершён. Проверьте предупреждения по группам."
        : "Рационы рассчитаны.";
    });
  };
  return form;
}

function erpNote(exchange) {
  if (!exchange) return "";
  if (exchange.status === "sent") {
    return exchange.document ? ` В 1С создана заявка № ${exchange.document}.` : " Заявка передана в 1С.";
  }
  return " Заявку в 1С отправить не удалось, она сохранена в разделе «1С».";
}

function requirementForm(calculation) {
  const submit = button("Передать в 1С", { type: "submit" });
  submit.disabled = !calculation.groups.some((group) => group.status === "ok" && group.cow_count);
  const form = node("form", { class: "surface action-line", "aria-labelledby": "erp-heading" },
    node("div", { class: "action-text" },
      node("h2", { id: "erp-heading" }, "Утверждение рациона"),
      node("p", {}, state.erp_enabled
        ? "Суточная потребность в кормах по группам уйдёт в 1С для списания со склада."
        : "Интеграция с 1С не настроена. Требование сохранится в журнале обмена."),
    ),
    submit,
  );
  form.onsubmit = (event) => {
    event.preventDefault();
    mutate(form, "Передаём потребность в 1С…", async () => {
      const exchange = await request(`/calculations/${calculation.id}/requirement`, { method: "POST" });
      return exchange.document
        ? `Требование на корма создано в 1С, № ${exchange.document}.`
        : "Требование на корма передано в 1С.";
    });
  };
  return form;
}

function groupingNote(calculation) {
  if (calculation.group_by !== "forecast") {
    return node("p", { class: "muted" }, "Группировка по фактическому удою.");
  }
  const { forecast_date: date, forecasted_cow_count: count, cow_count: total, model_version: version } = calculation;
  const items = [`Прогноз на ${dateLabel(date)} для ${readout(count)} из ${readout(total)} коров.`];
  if (count < total) {
    items.push(`По последнему фактическому удою сгруппировано коров: ${readout(total - count)}.`);
  }
  if (version) items.push(`Модель: ${version}.`);
  return node("p", { class: "muted grouping-note" }, items.join(" "));
}

function groupBoard(calculation, calculationPath = "overview") {
  const groups = calculation?.groups || state.herd.groups;
  const rows = groups.map((group) => {
    const href = `#${calculationPath}/${group.group}`;
    const name = groupNames[group.group];
    return [
      node("th", { scope: "row" },
        node("span", { class: calculation ? "desktop-group" : "" }, name),
        ...(calculation ? [link(name, href, "mobile-group")] : []),
        node("span", { class: "group-range" }, groupRanges[group.group]),
      ),
      cell(readout(group.cow_count), "number"),
      cell(readout(group.avg_milk_kg_day), "number"),
      cell(readout(group.optimized_cost_rub, rubles), "number board-optional"),
      cell(calculation ? link("Смотреть рацион", href) : absent, "cell-action board-optional"),
    ];
  });
  return node("section", { class: "surface board" },
    heading("Группы продуктивности", calculation?.group_by === "forecast"
      ? "Группа учитывает прогноз, если он доступен. Средний удой указан по фактическим замерам."
      : "Группа определяется по последнему доступному удою каждой коровы на выбранную дату."),
    table("Группы продуктивности", [
      ["Группа"], ["Коров", "number"], ["Удой, кг/сут.", "number"],
      ["После расчёта, ₽/сут.", "number board-optional"], ["Детали", "cell-action board-optional"],
    ], rows, { className: "board-table" }),
  );
}

function legend() {
  return node("ul", { class: "legend", "aria-label": "Серии графика" },
    node("li", {}, node("span", { class: "legend-mark baseline", "aria-hidden": "true" }), "Исходный рацион"),
    node("li", {}, node("span", { class: "legend-mark", "aria-hidden": "true" }), "Оптимальный рацион"),
  );
}

function bar(value, max, baseline) {
  const track = node("span", { class: "bar-track", "aria-hidden": "true" });
  if (value != null) {
    const fill = node("span", { class: baseline ? "bar baseline" : "bar" });
    fill.style.setProperty("--value", `${value / max * 100}%`);
    track.append(fill);
  }
  const amount = node("span", { class: "bar-amount" },
    node("span", { class: "sr-only" }, baseline ? "Исходный рацион " : "Оптимальный рацион "),
    readout(value, rubles),
  );
  return [track, amount];
}

function costComparison(calculation) {
  const section = node("section", { class: "surface" },
    heading("Сравнение расходов", "Стоимость кормления одной коровы в сутки, ₽."),
  );
  if (!calculation?.groups.length) {
    section.append(empty("Запустите расчёт, чтобы сравнить стоимость рационов."));
    return section;
  }
  const max = Math.max(1, ...calculation.groups.flatMap(
    (group) => [group.baseline_cost_per_cow_rub, group.optimized_cost_per_cow_rub],
  ));
  section.append(legend(), node("div", { class: "bars" }, ...calculation.groups.map((group) =>
    node("div", { class: "bar-group" },
      node("strong", { class: "bar-label" }, groupNames[group.group]),
      ...bar(group.baseline_cost_per_cow_rub, max, true),
      ...bar(group.optimized_cost_per_cow_rub, max, false),
    ),
  )));
  return section;
}

function drawTrend(canvas, points) {
  const bounds = canvas.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return;
  const { width, height } = bounds;
  const resolution = window.devicePixelRatio || 1;
  const chart = canvas.getContext("2d");
  if (!chart) return;
  canvas.width = width * resolution;
  canvas.height = height * resolution;
  chart.scale(resolution, resolution);
  const styles = getComputedStyle(canvas);
  const chartColor = (name) => styles.getPropertyValue(name).trim();
  const chartWidth = Math.max(1, width - 63);
  const chartHeight = height - 33;
  const max = Math.max(1, ...points.flatMap(({ baseline_cost_rub, optimized_cost_rub }) =>
    [baseline_cost_rub, optimized_cost_rub]));
  const ceiling = Math.ceil(max / 1000) * 1000;
  const x = (index) => points.length === 1 ? 49 + chartWidth / 2 : 49 + index / (points.length - 1) * chartWidth;
  const y = (value) => 8 + chartHeight * (1 - value / ceiling);

  chart.font = "12px Manrope, system-ui";
  chart.textAlign = "right";
  chart.textBaseline = "middle";
  chart.fillStyle = chartColor("--muted");
  chart.strokeStyle = chartColor("--rule");
  for (let tick = 0; tick <= 4; tick++) {
    const value = ceiling * tick / 4;
    chart.fillText(shortNumbers.format(value), 43, y(value));
    chart.beginPath();
    chart.moveTo(49, y(value));
    chart.lineTo(width - 13, y(value));
    chart.stroke();
  }

  for (const [key, color, dash] of [
    ["baseline_cost_rub", "--baseline", [5, 3]], ["optimized_cost_rub", "--accent", []],
  ]) {
    chart.beginPath();
    chart.setLineDash(dash);
    chart.strokeStyle = chartColor(color);
    chart.fillStyle = chartColor(color);
    chart.lineWidth = 2;
    let drawing = false;
    points.forEach((point, index) => {
      if (point[key] == null) {
        drawing = false;
        return;
      }
      if (drawing) chart.lineTo(x(index), y(point[key]));
      else chart.moveTo(x(index), y(point[key]));
      drawing = true;
    });
    chart.stroke();
    chart.setLineDash([]);
    points.forEach((point, index) => {
      if (point[key] == null) return;
      chart.beginPath();
      chart.arc(x(index), y(point[key]), 3.3, 0, Math.PI * 2);
      chart.fill();
    });
  }

  chart.fillStyle = chartColor("--muted");
  const labels = points.length > 1 ? [0, points.length - 1] : [0];
  labels.forEach((index) => {
    chart.textAlign = points.length === 1 ? "center" : (index === 0 ? "left" : "right");
    chart.fillText(`№ ${points[index].id}`, x(index), height - 10);
  });
}

function trend() {
  const points = state.history.slice(-10);
  const section = node("section", { class: "surface" },
    heading("Динамика расходов", "Последние 10 расчётов, ₽ на стадо в сутки."),
  );
  if (!points.length) {
    section.append(empty("Здесь появится динамика после первого расчёта."));
    return section;
  }
  const canvas = node("canvas", { class: "trend-chart", width: "500", height: "176", "aria-hidden": "true" });
  const values = table("Точные значения динамики расходов", [
    ["Расчёт"], ["Исходный, ₽", "number"], ["Оптимальный, ₽", "number"],
  ], points.map((point) => [
    node("th", { scope: "row" }, `№ ${point.id}`),
    cell(readout(point.baseline_cost_rub, rubles), "number"),
    cell(readout(point.optimized_cost_rub, rubles), "number"),
  ]));
  const details = node("details", { class: "trend-details" },
    node("summary", {}, "Значения графика"), values,
  );
  section.append(legend(), canvas, details);
  chartObserver = new ResizeObserver(() => drawTrend(canvas, points));
  chartObserver.observe(canvas);
  return section;
}

function overview(calculation = state.latest, path = "overview") {
  if (path === "overview") view.append(calculationForm(calculation));
  else view.append(node("p", { class: "muted" },
    `Дата данных: ${dateLabel(calculation.reference_date)}. Выполнен ${timestampLabel(calculation.created_at)}.`,
  ));
  if (calculation) view.append(groupingNote(calculation));
  if (calculation?.alerts?.length) view.append(alertList(calculation.alerts));
  view.append(metrics(calculation), groupBoard(calculation, path));
  if (calculation) view.append(requirementForm(calculation));
  view.append(node("div", { class: "analytics" }, costComparison(calculation), trend()));
}

function dataPage() {
  const herd = state.herd;
  const summary = herd.record_count
    ? `${readout(herd.record_count)} записей по ${readout(herd.cow_count)} коровам, ${dateLabel(herd.date_min)} – ${dateLabel(herd.date_max)}.`
    : "Загрузите файл с измерениями, чтобы начать расчёт.";
  view.append(node("p", { class: "muted" }, summary));
  const forms = node("div", { class: "imports" });
  for (const [kind, [name, description]] of Object.entries(importKinds)) {
    const field = node("input", {
      id: `file-${kind}`, type: "file", name: "file", accept: ".csv,text/csv", required: "",
      "aria-describedby": `hint-${kind}`,
    });
    const form = node("form", { class: "surface import-form", "aria-labelledby": `import-${kind}` },
      node("h2", { id: `import-${kind}` }, name),
      node("p", { id: `hint-${kind}` }, description),
      node("div", { class: "field" }, node("label", { for: field.id }, "Файл CSV"), field),
      button("Загрузить", { type: "submit" }),
    );
    form.onsubmit = (event) => {
      event.preventDefault();
      const upload = new FormData(form);
      mutate(form, "Проверяем файл…", async () => {
        const result = await request(`/import/${kind}`, { method: "POST", form: upload });
        return {
          text: `Файл принят. Строк в таблице: ${readout(result.rows)}.${erpNote(result.erp)}`,
          alerts: result.alerts,
        };
      });
    };
    forms.append(form);
  }
  view.append(forms);
}

function pricesPage() {
  const form = node("form", { class: "surface", "aria-labelledby": "prices-heading" },
    node("h2", { id: "prices-heading" }, "Стоимость кормов"),
  );
  if (!state.feeds.length) {
    form.append(empty("Загрузите справочник кормов в разделе «Данные»."), link("Открыть данные", "#data"));
    view.append(form);
    return;
  }
  const inputs = [];
  const extra = new Map();
  for (const items of Object.values(state.erp_fields || {})) {
    for (const item of items) {
      if (!mappedErpFields.has(item.name) && !extra.has(item.name)) extra.set(item.name, item.title);
    }
  }
  const extraValue = (feed, name) => {
    const item = state.erp_fields?.[feed.feed_name]?.find((field) => field.name === name);
    if (item?.value == null || item.value === "") return absent;
    if (typeof item.value === "boolean") return item.value ? "Да" : "Нет";
    if (typeof item.value === "number") return readout(item.value);
    return item.value;
  };
  const rows = state.feeds.map((feed, index) => {
    const field = node("input", {
      class: "price-input", id: `price-${index}`, type: "number", min: "0", max: "1000000", step: "any",
      inputmode: "decimal", required: "", value: feed.price_rub_kg,
      "aria-describedby": "price-unit",
    });
    inputs.push([field, feed]);
    return [
      node("th", { scope: "row" }, node("label", { for: field.id }, feed.feed_name)),
      cell(field, "number"),
      cell(readout(feed.energy_mj), "number"),
      cell(readout(feed.protein_g), "number"),
      cell(readout(feed.dm_kg), "number"),
      ...[...extra.keys()].map((name) => cell(extraValue(feed, name))),
    ];
  });
  form.append(
    node("p", { class: "muted", id: "price-unit" }, "Цена в рублях за килограмм корма."),
    table("Справочник кормов и цены", [
      ["Корм"], ["Цена, ₽/кг", "number"], ["Энергия, МДж/кг", "number"],
      ["Протеин, г/кг", "number"], ["Сухое вещество, кг/кг", "number"],
      ...[...extra.values()].map((title) => [`${title} (1С)`]),
    ], rows),
    node("div", { class: "form-footer" },
      node("p", { class: "muted" }, "После изменения цен выполните новый расчёт."),
      button("Сохранить цены", { type: "submit" }),
    ),
  );
  form.onsubmit = (event) => {
    event.preventDefault();
    const prices = Object.fromEntries(inputs
      .filter(([field, feed]) => field.valueAsNumber !== feed.price_rub_kg)
      .map(([field, feed]) => [feed.feed_name, field.valueAsNumber]));
    if (!Object.keys(prices).length) {
      statusMessage.textContent = "Цены уже актуальны.";
      return;
    }
    mutate(form, "Сохраняем цены…", async () => {
      await request("/prices", { method: "PATCH", data: { prices } });
      return "Цены сохранены. Выполните новый расчёт в разделе «Обзор».";
    });
  };
  view.append(form, priceSyncForm());
}

function priceSyncForm() {
  const form = node("form", { class: "surface action-line", "aria-labelledby": "price-sync-heading" },
    node("div", { class: "action-text" },
      node("h2", { id: "price-sync-heading" }, "Корма из 1С"),
      node("p", {}, state.erp_enabled
        ? "Цены и новые корма будут загружены из справочника «Корма» в 1С."
        : "Интеграция с 1С не настроена."),
    ),
    button("Загрузить корма из 1С", { type: "submit" }),
  );
  form.querySelector("button").disabled = !state.erp_enabled;
  form.onsubmit = (event) => {
    event.preventDefault();
    mutate(form, "Загружаем цены из 1С…", async () => {
      const result = await request("/erp/prices", { method: "POST" });
      return {
        text: result.added || result.updated
          ? `Из 1С добавлено кормов: ${readout(result.added)}, обновлено: ${readout(result.updated)}. Выполните новый расчёт в разделе «Обзор».`
          : "Справочник кормов совпадает с 1С.",
        alerts: result.alerts,
      };
    });
  };
  return form;
}

async function erpPage(drawRequest) {
  view.setAttribute("aria-busy", "true");
  view.append(empty("Загружаем журнал обмена…"));
  let erp;
  try {
    erp = await request("/erp");
  } catch (error) {
    if (drawRequest !== routeRequest) return;
    view.replaceChildren(empty("Журнал обмена недоступен."));
    showError(error);
    return;
  } finally {
    if (drawRequest === routeRequest) view.setAttribute("aria-busy", "false");
  }
  if (drawRequest !== routeRequest) return;
  view.replaceChildren(node("p", { class: "muted" }, erp.enabled
    ? "Интеграция с 1С включена. Цены загружаются из 1С, утверждённые рационы и аномалии передаются в 1С."
    : "Интеграция с 1С не настроена. Заявки сохраняются в журнале и могут быть отправлены после настройки."));
  const rowFor = (exchange) => {
    const action = node("div", {});
    if (exchange.kind !== "prices" && exchange.status !== "sent") {
      const form = node("form", { class: "inline-form" }, button("Отправить повторно", {
        type: "submit", class: "button secondary compact",
      }));
      form.onsubmit = (event) => {
        event.preventDefault();
        mutate(form, "Отправляем в 1С…", async () => {
          const result = await request(`/erp/exchanges/${exchange.id}/retry`, { method: "POST" });
          return result.document ? `Отправлено, в 1С создан документ № ${result.document}.` : "Отправлено в 1С.";
        });
      };
      action.append(form);
    }
    return [
      node("th", { scope: "row" }, timestampLabel(exchange.created_at)),
      cell(exchangeKinds[exchange.kind] || exchange.kind),
      cell(exchange.calculation_id
        ? link(`№ ${exchange.calculation_id}`, `#history/${exchange.calculation_id}`, "")
        : absent),
      cell(exchangeStatuses[exchange.status] || exchange.status),
      cell(exchange.document || exchange.error || absent),
      cell(action, "cell-action"),
    ];
  };
  view.append(node("section", { class: "surface" }, heading("Журнал обмена с 1С", "Последние 50 операций."),
    pager("Журнал обмена с 1С", [
      ["Время"], ["Операция"], ["Расчёт"], ["Статус"], ["Документ 1С / ошибка"], ["Действие", "cell-action"],
    ], erp.exchanges, rowFor),
  ));
}

function historyPage() {
  view.append(trend());
  const columns = [
    ["Время расчёта"], ["Дата данных"], ["Группировка"], ["Исходный, ₽/сут.", "number"], ["Оптимальный, ₽/сут.", "number"],
    ["Статус"], ["Детали"],
  ];
  const rowFor = (run) => [
    node("th", { scope: "row" }, timestampLabel(run.created_at)),
    cell(dateLabel(run.reference_date)),
    cell(run.group_by === "forecast" ? "Прогноз удоя" : "Фактический удой"),
    cell(readout(run.baseline_cost_rub, rubles), "number"),
    cell(readout(run.optimized_cost_rub, rubles), "number"),
    cell(run.status === "ok" ? "Рассчитан" : "Недопустимый рацион"),
    cell(link(`Расчёт № ${run.id}`, `#history/${run.id}`), "cell-action"),
  ];
  const history = pager("Журнал расчётов", columns, [...state.history].reverse(), rowFor);
  view.append(node("section", { class: "surface" }, heading("Журнал расчётов"), history));
}

function groupPage(calculation, name) {
  const group = calculation?.groups.find((item) => item.group === name);
  if (!group) {
    view.append(node("p", { class: "empty" }, "Для этой группы пока нет результатов расчёта."));
    return;
  }
  const alerts = calculation.alerts.filter((item) => item.group === name);
  const useForecast = calculation.group_by === "forecast";
  if (alerts.length) view.append(alertList(alerts));
  view.append(node("p", { class: "muted" },
    `Дата данных: ${dateLabel(calculation.reference_date)}. Граница группы: ${groupRanges[name]}`,
  ), groupingNote(calculation));
  view.append(node("dl", { class: "metrics" },
    metric("Поголовье", readout(group.cow_count), "коров в группе"),
    metric("Средний фактический удой", readout(group.avg_milk_kg_day), "кг на корову в сутки"),
    metric("Рацион после расчёта", readout(group.optimized_cost_rub, rubles), "на группу в сутки"),
    metric("Экономия", readout(group.savings_rub, rubles), percent(group.savings_pct),
      "metric-savings", group.savings_rub < 0),
  ));
  const ration = table("Состав исходного и оптимального рационов", [
    ["Корм"], ["Исходный, кг", "number"], ["Оптимальный, кг", "number"], ["Цена, ₽/кг", "number"],
  ], group.ration.map((item) => [
    node("th", { scope: "row" }, item.feed_name),
    cell(readout(item.baseline_kg), "number"),
    cell(readout(item.optimized_kg), "number"),
    cell(readout(item.price_rub_kg, rubles), "number"),
  ]));
  const rationInfo = node("section", { class: "surface" },
    heading("Состав рациона", "Количество кормов на одну корову в сутки."),
    node("p", { class: "muted" },
      `На группу в сутки: исходный ${readout(group.baseline_cost_rub, rubles)}, оптимальный ${readout(group.optimized_cost_rub, rubles)}.`,
    ), ration,
  );
  const cows = pager("Коровы в группе", [
    ["Идентификатор"], ["Дата замера"], ["Факт, кг/сут.", "number"],
    ...(useForecast ? [["Прогноз, кг/сут.", "number"]] : []),
    ["Жир, %", "number"], ["Белок, %", "number"],
  ], group.cows, (cow) => [
    node("th", { scope: "row" }, cow.cow_id),
    cell(dateLabel(cow.date)),
    cell(readout(cow.milk_kg_day), "number"),
    ...(useForecast ? [cell(cow.forecast_milk_kg_day == null
      ? "Без прогноза" : readout(cow.forecast_milk_kg_day), "number")] : []),
    cell(readout(cow.fat_pct), "number"),
    cell(readout(cow.protein_pct), "number"),
  ]);
  const nutrients = [
    ["Энергия, МДж", "energy_mj", group.norm ? `≥ ${readout(group.norm.energy_min)}` : absent],
    ["Протеин, г", "protein_g", group.norm ? `≥ ${readout(group.norm.protein_min)}` : absent],
    ["Сухое вещество, кг", "dm_kg", group.norm ? `${readout(group.norm.dm_min)}–${readout(group.norm.dm_max)}` : absent],
    ["Доля концентратов", "conc_share", group.norm ? `≤ ${percent(group.norm.conc_share_max * 100)}` : absent],
  ];
  const comparison = table("Питательность исходного и оптимального рационов", [
    ["Показатель"], ["Исходный", "number"], ["Оптимальный", "number"],
    ...(group.norm ? [["Норма", "number"]] : []),
  ], nutrients.map(([label, key, norm]) => {
    const format = (values) => key === "conc_share" && values
      ? percent(values[key] * 100) : readout(values?.[key]);
    return [
      node("th", { scope: "row" }, label),
      cell(format(group.baseline_nutrients), "number"),
      cell(format(group.optimized_nutrients), "number"),
      ...(group.norm ? [cell(norm, "number")] : []),
    ];
  }));
  view.append(node("section", { class: "surface" },
    heading("Питательность рациона", "На одну корову в сутки."), comparison,
  ));
  view.append(node("div", { class: "data-detail" }, rationInfo,
    node("section", { class: "surface" }, heading("Коровы в группе"), cows),
  ));
}

async function render({ focus = false } = {}) {
  if (!state) return;
  const drawRequest = ++routeRequest;
  const [route, nested, detail] = location.hash.slice(1).split("/");
  const active = ["overview", "data", "prices", "history", "erp"].includes(route) ? route : "overview";
  const headings = {
    overview: "Обзор кормления", data: "Входные данные", prices: "Цены на корма",
    history: "История расчётов", erp: "Обмен с 1С",
  };
  navigation.forEach((item) => {
    if (item.hash === `#${active}`) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  title.textContent = headings[active];
  chartObserver?.disconnect();
  view.replaceChildren();
  view.setAttribute("aria-busy", "false");
  if (active === "data") dataPage();
  else if (active === "prices") pricesPage();
  else if (active === "erp") await erpPage(drawRequest);
  else if (active === "history" && /^\d+$/.test(nested || "")) {
    title.textContent = Object.hasOwn(groupNames, detail) ? groupNames[detail] : `Расчёт № ${nested}`;
    view.setAttribute("aria-busy", "true");
    view.append(empty("Загружаем результат расчёта…"));
    try {
      const calculation = await request(`/calculations/${nested}`);
      if (drawRequest !== routeRequest) return;
      view.replaceChildren(
        node("div", { class: "subnav" }, detail
          ? link(`К расчёту № ${nested}`, `#history/${nested}`)
          : link("К истории", "#history")),
      );
      if (detail && Object.hasOwn(groupNames, detail)) groupPage(calculation, detail);
      else overview(calculation, `history/${nested}`);
    } catch (error) {
      if (drawRequest !== routeRequest) return;
      view.replaceChildren(link("К истории", "#history"), empty("Результат расчёта недоступен."));
      showError(error);
    } finally {
      if (drawRequest === routeRequest) view.setAttribute("aria-busy", "false");
    }
  } else if (active === "history") historyPage();
  else if (active === "overview" && Object.hasOwn(groupNames, nested)) {
    title.textContent = groupNames[nested];
    view.append(node("div", { class: "subnav" }, link("К обзору", "#overview")));
    groupPage(state.latest, nested);
  } else overview();
  if (focus) {
    title.setAttribute("tabindex", "-1");
    title.focus();
    window.scrollTo(0, 0);
  }
}

async function mutate(form, pendingMessage, work) {
  if (mutationPending) return;
  mutationPending = true;
  const restoreFocus = form.contains(document.activeElement);
  const controls = [...form.querySelectorAll("button:enabled, input:enabled, select:enabled")];
  controls.forEach((control) => { control.disabled = true; });
  form.setAttribute("aria-busy", "true");
  errors.replaceChildren();
  statusMessage.textContent = pendingMessage;
  const originalHash = location.hash;
  try {
    const result = await work();
    state = await request("/state");
    await render();
    const text = typeof result === "string" ? result : result.text;
    statusMessage.textContent = text;
    if (result.alerts?.length) errors.replaceChildren(alertList(result.alerts));
    if (location.hash === originalHash) {
      if (restoreFocus) statusMessage.focus({ preventScroll: true });
      statusMessage.scrollIntoView({ block: "nearest" });
    }
  } catch (error) {
    statusMessage.textContent = "";
    showError(error);
    if (location.hash === originalHash) errors.scrollIntoView({ block: "nearest" });
  } finally {
    mutationPending = false;
    form.setAttribute("aria-busy", "false");
    controls.forEach((control) => { control.disabled = false; });
  }
}

async function load() {
  retry.hidden = true;
  errors.replaceChildren();
  statusMessage.textContent = "Загружаем данные…";
  view.setAttribute("aria-busy", "true");
  try {
    state = await request("/state");
    statusMessage.textContent = "";
    await render();
  } catch (error) {
    statusMessage.textContent = "";
    view.setAttribute("aria-busy", "false");
    showError(error);
    retry.hidden = false;
  }
}

retry.onclick = load;
window.addEventListener("hashchange", () => {
  if (location.hash === "#main") return;
  if (!mutationPending) {
    statusMessage.textContent = "";
    errors.replaceChildren();
  }
  render({ focus: true });
});
load();
