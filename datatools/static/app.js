const $ = selector => document.querySelector(selector);
const day = $("#day");
const content = $("#content");
const roles = { admin: "管理员", operator: "操作员", viewer: "只读" };
const states = { preparing: "准备中", ready: "已就绪", published: "已发布", failed: "失败" };
const number = value => value.toLocaleString("zh-CN");
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumSignificantDigits: 5 });
const encode = encodeURIComponent;

let token = "";
let data;
let topic;
let sources = false;
let busy = false;

function element(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  node.append(...children);
  return node;
}

function button(text, action, className = "") {
  const node = element("button", className, text);
  node.onclick = () => {
    if (!busy && node.isConnected) action();
  };
  return node;
}

function message(text = "", error = false) {
  $("#message").className = error ? "error" : "";
  $("#message").textContent = text;
}

function logout() {
  token = "";
  data = topic = undefined;
  sources = false;
  day.value = "";
  content.replaceChildren();
  $("#role").textContent = "";
  $("nav").hidden = $("#toolbar").hidden = $("#session").hidden = true;
  $("#login").hidden = false;
  $("#token").value = "";
  $("#token").focus();
  message();
}

// Serialize operations so an older response cannot replace a newer day or role.
async function perform(action) {
  if (busy) return;
  busy = true;
  const focused = document.activeElement;
  $("main").inert = $("header").inert = true;
  message("正在处理…");
  try {
    message(await action());
  } catch (error) {
    message(error instanceof ServiceError ? error.message : "请求未完成，请检查连接并刷新核对。", true);
  } finally {
    busy = false;
    $("main").inert = $("header").inert = false;
    if (!token) $("#token").focus();
    else if (focused.isConnected) focused.focus({ preventScroll: true });
  }
}

class ServiceError extends Error {}

async function request(path, method = "GET", body, type) {
  const headers = { Authorization: "Bearer " + token };
  if (type) headers["Content-Type"] = type;
  const res = await fetch("/api/" + path, {
    method, headers, body, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(120000)
  });
  if (res.status === 401) {
    logout();
    throw new ServiceError("令牌无效或已过期，请重新输入。");
  }
  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({}));
    throw new ServiceError(typeof detail === "string" && !detail.includes(token)
      ? detail : "服务请求失败（" + res.status + "）");
  }
  return res;
}

async function refresh() {
  content.replaceChildren();
  data = undefined;
  const wanted = day.value;
  const response = await request("dashboard" + (wanted ? "?day=" + encode(wanted) : ""));
  const result = await response.json();
  if ((wanted && result.day !== wanted) || !Object.hasOwn(roles, result.role)) {
    throw new ServiceError("服务返回的日期或角色异常，请重新加载。");
  }
  data = result;
  day.value = data.day;
  $("#role").textContent = roles[data.role];
  $("#login").hidden = true;
  $("nav").hidden = $("#session").hidden = $("#toolbar").hidden = false;
  render(sources);
}

$("form").onsubmit = event => {
  event.preventDefault();
  token = $("#token").value.trim();
  $("#token").value = "";
  if (!token) return message("请输入访问令牌。", true);
  perform(refresh);
};
$("#logout").onclick = logout;
$("#refresh").onclick = () => perform(refresh);
day.onchange = () => {
  if (day.value) perform(refresh);
  else {
    data = undefined;
    content.replaceChildren();
    message("请选择业务日。", true);
  }
};
$("#topics").onclick = () => render(false);
$("#sources").onclick = () => render(true);

function render(showSources) {
  if (!data) return;
  sources = showSources;
  message();
  $("#title").textContent = sources ? "数据来源" : "运行概览";
  $("#topics").setAttribute("aria-pressed", !sources);
  $("#sources").setAttribute("aria-pressed", sources);
  $("#toolbar label").hidden = sources;
  content.replaceChildren(sources ? sourceList() : dashboard());
}

function metric(label, value) {
  return element("div", "metric", element("small", "", label), element("strong", "", value));
}

function badge(state) {
  return element("span", "badge " + state, states[state] || "未知");
}

function dashboard() {
  const windows = data.windows;
  if (!windows.length) return element("p", "panel empty", "此业务日暂无专题记录。");
  const summary = element("div", "panel metrics",
    metric("专题总数", number(windows.length)),
    metric("已发布", number(windows.filter(w => w.state === "published").length)),
    metric("待交接", number(windows.flatMap(w => w.packages).filter(p => p.status === "waiting").length)),
    metric("告警待确认", number(windows.reduce((sum, w) => sum + w.alerts - w.acknowledged, 0)))
  );
  const selected = windows.find(w => w.topic === topic) || windows[0];
  topic = selected.topic;
  const list = element("div", "panel topics", element("h2", "", "专题列表"));
  const detail = element("section", "panel detail");
  function select(w) {
    topic = w.topic;
    message();
    list.querySelectorAll("button").forEach((item, i) =>
      item.setAttribute("aria-pressed", windows[i] === w));
    detail.replaceChildren(windowInfo(w));
  }
  for (const w of windows) {
    const item = button(w.title, () => select(w));
    item.replaceChildren(element("span", "line", element("strong", "", w.title), badge(w.state)),
      element("small", "", w.missing.length ? "缺少 " + w.missing.join("、") : w.topic));
    list.append(item);
  }
  select(selected);
  return element("div", "", summary, element("div", "split", list, detail));
}

function windowInfo(w) {
  const info = element("div", "info",
    element("div", "line", element("h2", "", w.title), badge(w.state)),
    element("small", "", w.topic + " · 更新于 " + new Date(w.updated_at).toLocaleString("zh-CN")),
    element("p", "", "必需来源　" + w.required.join("、")),
    element("p", w.missing.length ? "warning" : "", "缺失来源　" + (w.missing.join("、") || "无"))
  );
  if (w.error) info.append(element("p", "error", w.error));
  const published = w.state === "published";
  const publishedInfo = element("div", "line",
    element("h3", "", "发布结果"),
    element("span", "", published ? number(w.rows) + " 条明细" : "尚未发布"),
    element("span", "", "告警已确认 " + number(w.acknowledged) + " / " + number(w.alerts))
  );
  const rows = element("div", "");
  if (published) {
    publishedInfo.append(button("查看明细", () => showRecords(w, rows, 0)));
  }
  const panel = element("div", "", info, element("h3", "", "人工交接"));
  for (const pkg of w.packages) panel.append(handoff(w, pkg));
  if (!w.packages.length) panel.append(element("p", "muted", "暂无查询包。"));
  panel.append(element("section", "results", publishedInfo, rows));
  if (w.events?.length) panel.append(timeline(w));
  return panel;
}

function timeline(w) {
  const statuses = { completed: "完成", waiting: "等待", failed: "失败", skipped: "跳过" };
  const section = element("details", "timeline",
    element("summary", "", "运行明细 · " + number(w.attempt) + " 次执行"),
    element("p", "", "累计异常 " + number(w.errors) + "　待发送 " + number(w.pending)
      + "　结果未知 " + number(w.unknown)));
  if (w.wait_seconds) section.append(element("p", "warning",
    "已等待回传 " + number(Math.floor(w.wait_seconds / 60)) + " 分钟"));
  if (w.batch) section.append(element("code", "", "批次 " + w.batch));
  const table = element("table", "");
  const headings = table.createTHead().insertRow();
  for (const label of ["执行 / 步骤", "状态", "输入 / 输出", "耗时 (ms)"]) {
    headings.append(element("th", "", label));
  }
  const body = table.createTBody();
  for (const e of w.events) {
    const row = body.insertRow();
    const values = [e.attempt + " / " + e.stage, statuses[e.outcome] || e.outcome,
      number(e.inputs) + " / " + number(e.outputs), number(e.elapsed_ms)];
    for (const value of values) row.insertCell().textContent = value;
  }
  section.append(table, element("small", "", "最近 100 次步骤记录，等待为执行当时的状态。"));
  return section;
}

function handoff(w, pkg) {
  const waiting = pkg.status === "waiting";
  const rate = pkg.hit_rate == null
    ? (!waiting && pkg.query_count === 0 ? "不适用" : "暂无")
    : percent.format(pkg.hit_rate);
  const panel = element("section", "package",
    element("div", "line", element("strong", "", pkg.source + " · " + (waiting ? "待入库" : "已入库")),
      element("code", "", pkg.id)),
    element("div", "metrics",
      metric("查询数", number(pkg.query_count)),
      metric("命中数", pkg.hit_count == null ? "暂无" : number(pkg.hit_count)),
      metric("命中率", rate))
  );
  if (data.role !== "operator" && data.role !== "admin") return panel;
  const base = "packages/" + encode(pkg.id);
  const query = "?" + new URLSearchParams({ topic: w.topic, day: data.day });
  const download = button("下载查询包", () => perform(async () => {
    const res = await request(base + "/download" + query);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await res.blob());
    link.download = data.day + "-" + pkg.id + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }));
  panel.append(download);
  if (!waiting) return panel;
  const file = element("input", "");
  file.type = "file";
  file.accept = ".jsonl,.ndjson";
  const send = button("提交入库", () => {
    const result = file.files[0];
    if (!result || day.value !== data.day) return;
    if (result.size === 0 && !confirm(
      [data.day, w.title, pkg.id, "所选文件为 0 字节。确认按零命中入库？"].join("\n")
    )) return;
    perform(async () => {
      await request(base + "/results" + query, "PUT", result, "application/x-ndjson");
      await refresh();
      return "结果已入库。";
    });
  }, "primary");
  send.disabled = true;
  file.onchange = () => send.disabled = !file.files.length;
  panel.append(element("div", "upload", element("label", "", "回传结果（JSONL）", file), send));
  return panel;
}

function showRecords(w, target, offset, previous = []) {
  perform(async () => {
    const path = "windows/" + encode(w.topic) + "/" + data.day + "/records?limit=50&offset=" + offset;
    const { items, total } = await (await request(path)).json();
    const table = element("table", "");
    const header = table.createTHead().insertRow();
    for (const label of ["记录 ID", "IOC", "标签"]) header.append(element("th", "", label));
    const body = table.createTBody();
    for (const row of items) {
      const tr = body.insertRow();
      for (const value of [row.id, row.ioc, row.labels.join("、") || "—"]) tr.insertCell().textContent = value;
    }
    const pager = element("div", "line", "共 " + number(total) + " 条");
    if (previous.length) pager.append(button("上一页", () =>
      showRecords(w, target, previous.at(-1), previous.slice(0, -1))));
    const next = offset + items.length;
    if (items.length && next < total) pager.append(button("下一页", () =>
      showRecords(w, target, next, [...previous, offset])));
    pager.append(button("收起", () => target.replaceChildren()));
    target.replaceChildren(table, pager);
  });
}

function sourceList() {
  const list = element("section", "panel",
    element("p", "notice", "来源设置对所有业务日生效。停用后将阻止新采集，已有批次仍可查询。")
  );
  if (!data.sources.length) list.append(element("p", "empty", "暂无来源。"));
  for (const source of data.sources) {
    const row = element("div", "source line",
      element("div", "", element("strong", "", source.name + " · " + source.kind),
        element("small", "", "关联专题　" + (source.topics.join("、") || "无"))),
      element("span", source.enabled ? "positive" : "muted", source.enabled ? "已启用" : "已停用")
    );
    if (data.role === "admin") {
      row.append(button(source.enabled ? "停用" : "启用", () => perform(async () => {
        await request("sources/" + encode(source.name), "PATCH",
          JSON.stringify({ enabled: !source.enabled }), "application/json");
        await refresh();
        return "来源设置已更新。";
      })));
    }
    list.append(row);
  }
  return list;
}
