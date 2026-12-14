"use strict";

const get = (id) => document.getElementById(id);
const names = { human: "You", planner: "Planner", system: "System" };
const providerNames = { hkgai: "HKGAI", deepseek: "DeepSeek" };
const states = { OPEN: "待分配", ASSIGNED: "已分配", RUNNING: "执行中", DONE: "已完成", FAILED: "失败" };
const example = "请只用以下材料写一份中文展示简报，保存为 brief.md，无需搜索。系统设计：协调员拆解任务，文件员整理材料。期中测试：本例无成绩数据，在这一节写「待补充」。小组反思：应核对生成的文件是否实际存在。这些是本例的全部材料。";
let state;
let conversationId = null;
let choosing = false;
let submitting = false;
let connected = false;
let currentPreviewText = "";
const previous = new Map();
const drafts = new Map();
const dateFormat = new Intl.DateTimeFormat("zh-HK", { year: "numeric", month: "short", day: "numeric" });

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const label = (id) => (id === "planner" && state?.planner) || names[id] || state?.roles[id] || id;

function changed(key, value) {
  const signature = JSON.stringify(value);
  if (previous.get(key) === signature) return false;
  previous.set(key, signature);
  return true;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "任务台请求失败。");
  return data;
}

function showError(text) {
  get("error").textContent = text;
  get("error").hidden = !text;
}

function composer() {
  const needsInput = state?.phase === "needs_input";
  const readOnly = Boolean(state?.read_only);
  const navigating = !connected || choosing || submitting || state?.conversation_id !== conversationId;
  const locked = navigating || readOnly || state?.phase === "running";
  for (const id of ["conversation-select", "conversation-new", "conversation-rename"]) {
    get(id).disabled = navigating;
  }
  if (needsInput) get("target").value = "";
  get("target").disabled = locked || needsInput;
  get("history-note").hidden = !readOnly;
  get("message").disabled = readOnly;
  get("composer").querySelector(".composer-box").hidden = readOnly;
  get("example").hidden = readOnly;
  get("prompt-tip").hidden = !needsInput;
  get("send").disabled = locked || !get("message").value.trim();
  get("send").firstChild.textContent = needsInput ? "回复 " : "发送 ";
}

function render(next) {
  state = next;
  if (changed("conversations", next.conversations)) {
    get("conversation-select").replaceChildren(...next.conversations.map((entry) => {
      const mode = entry.legacy ? " · 旧版" : entry.demo ? " · 离线" : "";
      const date = dateFormat.format(entry.updated_at * 1000);
      return new Option(`${entry.title} · ${date}${mode}`, entry.id);
    }));
  }
  get("conversation-select").value = next.conversation_id;
  const mode = get("mode");
  mode.dataset.demo = String(next.demo);
  const search = { ddgs: "网页检索 · DDGS", deepseek: "网页检索 · DeepSeek" }[next.search_provider];
  mode.lastChild.textContent = next.read_only ? "历史记录" : next.demo ? "离线示例" :
    [providerNames[next.provider] || "真实运行", search || "网页检索关闭"].join(" · ");

  if (changed("roles", [next.planner, next.roles])) {
    const team = get("team");
    team.replaceChildren(
      element("span", label("planner"), "role-pill is-planner"),
      ...Object.keys(next.roles).map((role) => element("span", label(role), "role-pill"))
    );
    get("target").replaceChildren(new Option("团队群聊", ""), ...Object.keys(next.roles).map(
      (role) => new Option(label(role), role)
    ));
  }

  const filesChanged = changed("files", next.files);
  const tasksChanged = changed("tasks", next.tasks);
  if (changed("messages", next.messages) || filesChanged || tasksChanged) {
    const chat = get("chat");
    const scrollTop = chat.scrollTop;
    const nearBottom = chat.scrollHeight - scrollTop - chat.clientHeight < 56;
    get("empty").hidden = next.messages.length > 0;
    get("messages").replaceChildren(...presentMessages(next.messages).map(renderMessage));
    chat.scrollTop = nearBottom ? chat.scrollHeight : scrollTop;
  }

  const phase = next.approvals.length ? "approval" : next.phase;
  const phaseLabels = {
    ready: "等待任务", running: next.tasks.length || next.target ? "正在执行" : `${label("planner")} 正在规划`,
    approval: "等待操作审批", needs_input: "等待你补充信息", done: "任务完成",
    failed: "任务未通过", unverified: "已回复，结果未验证", partial: "部分交付，仍有证据缺口",
    interrupted: "上次任务中断",
  };
  const status = get("run-status");
  status.dataset.phase = phase;
  status.lastChild.textContent = phaseLabels[phase];
  get("elapsed").hidden = next.phase === "ready";
  get("elapsed").textContent = `${next.elapsed.toFixed(1)} 秒`;

  if (tasksChanged) {
    const list = get("tasks");
    const scroll = get("execution-scroll");
    const scrollTop = scroll.scrollTop;
    const opened = new Set(Array.from(list.querySelectorAll("details[open]"), (item) => item.dataset.taskId));
    list.replaceChildren(...next.tasks.map((task) => renderTask(task, opened.has(task.id))));
    scroll.scrollTop = scrollTop;
  }
  get("tasks-empty").hidden = next.tasks.length > 0;
  get("tasks-empty").textContent = next.target ? "私聊模式" : "暂无任务";

  if (changed("approvals", next.approvals)) {
    get("approvals").replaceChildren(...next.approvals.map((request) => {
      const card = element("div", undefined, "approval");
      const actions = element("div");
      for (const allow of [false, true]) {
        const button = element("button", allow ? "允许本次" : "拒绝", allow ? "primary" : "quiet");
        actions.append(button);
        button.addEventListener("click", () => decide(request.id, allow, actions, next.conversation_id));
      }
      const actionNames = { file_delete: "删除文件", git_push: "推送代码", shell: "运行命令" };
      card.append(element("h3", `${label(request.agent)}请求${actionNames[request.kind] || request.kind}`),
        element("p", request.detail), actions);
      return card;
    }));
  }

  if (filesChanged) {
    get("files-empty").hidden = next.files.length > 0;
    const countBadge = get("files-count");
    countBadge.hidden = next.files.length === 0;
    countBadge.textContent = String(next.files.length);
    get("files").replaceChildren(...next.files.map(renderFileItem));
  }
  composer();
}

function fileExtension(name) {
  const match = String(name || "").match(/\.([a-z0-9]+)$/i);
  return match ? match[1].toLowerCase() : "file";
}

function renderFileItem(file) {
  const row = element("li", undefined, "file-item");
  const openBtn = element("button", undefined, "file-open");
  openBtn.type = "button";
  const ext = fileExtension(file.name);
  const extBadge = element("span", ext, "file-ext");
  extBadge.dataset.ext = ext;
  const info = element("div", undefined, "file-info");
  info.append(element("span", file.name, "file-name"));
  const meta = element("div", undefined, "file-meta");
  if (Number.isInteger(file.round)) {
    meta.append(element("span", `第 ${file.round} 轮`, "round-tag"));
  }
  meta.append(element("span", label(file.agent)));
  if (file.saved_path || file.save_failed) {
    meta.append(element("span", file.saved_path ? "已保存到本机" : "自动保存失败",
      file.saved_path ? "file-saved" : "file-save-failed"));
  }
  info.append(meta);
  openBtn.append(extBadge, info);
  openBtn.addEventListener("click", () => preview(file.id, file));

  const download = element("a", "↓", "file-download");
  download.href = fileUrl(file.id, "/download");
  download.title = `下载 ${file.name}`;
  download.setAttribute("aria-label", `下载 ${file.name}`);
  download.setAttribute("download", file.name.split("/").pop() || file.name);

  row.append(openBtn, download);
  return row;
}

function taskTitle(task) {
  const description = (task.description || "").trim().replace(/^\[[a-z_ -]+\]\s*/i, "");
  const explicit = description.match(/^(?:Title|标题)\s*[:：]\s*([^\r\n]+)/i);
  const body = description.replace(/^You are [^.!?]+[.!?]\s*/i, "")
    .replace(/^(?:Using|Based on|After)\s+[^,\r\n]+,\s*/i, "");
  const title = (explicit?.[1] || body.split(/[。；\r\n]|[.!?](?=\s|$)/, 1)[0]).trim();
  if (!title) {
    const number = task.id.match(/\.(\d+)$/)?.[1];
    return number ? `子任务 ${number}` : "子任务";
  }
  if (title.length <= 68) return title;
  const clipped = title.slice(0, 68);
  const space = clipped.lastIndexOf(" ");
  return `${space > 44 ? clipped.slice(0, space) : clipped}…`;
}

function taskLabel(id) {
  const task = state.tasks.find((row) => row.id === id) ||
    state.messages.flatMap((message) => message.subtasks || []).find((row) => row.id === id);
  return task ? taskTitle(task) : id;
}

function renderTask(task, open) {
  const row = element("li");
  const header = element("div", undefined, "task-top");
  const assigned = task.worker && task.worker !== "未分配";
  const notRun = !assigned && task.state === "FAILED";
  const title = taskTitle(task);
  const status = element("span", notRun ? "未执行" : states[task.state] || task.state || "等待", "task-state");
  status.dataset.state = notRun ? "NOT_RUN" : task.state;
  header.append(element("strong", title), status);
  row.append(header);
  if (assigned) row.append(element("span", label(task.worker), "task-worker"));

  const description = (task.description || "").replace(
    /^\s*(?:\[[a-z_ -]+\]\s*)?(?:Title|标题)\s*[:：][^\r\n]+(?:\r?\n|$)/i, ""
  ).trim();
  if (!description || description === title) return row;
  if (description.length <= 160 && !description.includes("\n")) {
    row.append(element("p", description));
    return row;
  }
  const details = element("details", undefined, "task-details");
  details.dataset.taskId = task.id;
  details.open = open;
  const summary = element("summary");
  summary.append(element("span", description, "task-preview"),
    element("span", "展开全文", "task-expand"),
    element("span", "收起全文", "task-collapse"));
  details.append(summary, element("p", description, "task-full"));
  row.append(details);
  return row;
}

function readReceipt(text) {
  if (!text.startsWith("{")) return null;
  try {
    const receipt = JSON.parse(text);
    return typeof receipt?.success === "boolean" && typeof receipt.agent_id === "string" &&
      Array.isArray(receipt.artifacts) ? receipt : null;
  } catch {
    return null;
  }
}

function presentMessages(messages) {
  const delivered = new Map();
  return messages.map((message) => {
    if (message.kind === "result" && !message.receipt) {
      const match = message.content.match(/^\*\*子任务 `([^`]+)` 完成\*\*\s+([\s\S]+)$/);
      if (!match) return message;
      const [, taskId, body] = match;
      delivered.set(taskId, body.trim());
      const receipt = readReceipt(body.trim());
      if (receipt) {
        return { ...message, task_id: taskId, receipt, content: receipt.summary || "", html: "" };
      }
    }
    if (message.sender !== "planner" || !message.subtasks?.length) return message;
    const [intro, ...parts] = message.content.split(/(?:^|\n{2,})【([^】\r\n]+)】\r?\n/);
    if (!parts.length) return message;
    const sections = [];
    for (let index = 0; index < parts.length; index += 2) {
      sections.push({ title: parts[index], content: parts[index + 1].trim() });
    }
    if (message.success && !intro.trim() && sections.every(({ title, content }) => delivered.get(title) === content)) {
      return { ...message, content: `本轮完成，共 ${sections.length} 项子任务。各角色的结果已发到群聊。`, html: "" };
    }
    for (const section of sections) section.receipt = readReceipt(section.content);
    if (!sections.some((section) => section.receipt)) return message;
    return { ...message, content: intro.trim(), html: "", sections };
  });
}

function appendMessageText(container, text, html) {
  if (html) {
    container.innerHTML = html;
  } else if (text) {
    container.append(element("p", text, "plain-text"));
  }
}

function fileList(paths, agentId, taskId) {
  const list = element("ul", undefined, "receipt-files");
  for (const path of paths) {
    const item = element("li");
    const file =
      state.files.find((entry) => entry.agent === agentId && entry.name === path && entry.task_id === taskId) ||
      state.files.find((entry) => entry.agent === agentId && entry.name === path);
    if (file) {
      const button = element("button", path);
      button.type = "button";
      button.addEventListener("click", () => preview(file.id, file));
      item.append(button);
    } else {
      item.append(element("code", path));
    }
    list.append(item);
  }
  return list;
}

function renderReceipt(taskId, receipt, note, noteHtml) {
  const card = element("section", undefined, "receipt");
  const header = element("div", undefined, "receipt-header");
  const heading = element("div", undefined, "receipt-heading");
  const badge = element("span", receipt.success ? "已完成" : "未通过",
    receipt.success ? "receipt-badge" : "receipt-badge is-failed");
  heading.append(element("strong", taskLabel(taskId)), badge);
  header.append(heading);
  if (Number.isFinite(receipt.duration_s)) {
    header.append(element("span", `${receipt.duration_s.toFixed(1)} 秒`, "muted"));
  }
  card.append(header);

  if (receipt.tests) {
    const tests = receipt.tests;
    const labels = { passed: "通过", failed: "失败", errors: "错误", skipped: "跳过" };
    const stats = element("dl", undefined, "receipt-stats");
    for (const [key, name] of Object.entries(labels)) {
      if (!Number.isInteger(tests[key])) continue;
      const metric = element("div", undefined, `metric metric-${key}`);
      metric.append(element("dt", name), element("dd", tests[key]));
      stats.append(metric);
    }
    const testTitle = tests.ok === true ? "测试通过" : tests.ok === false ? "测试未通过" : "测试结果";
    const status = element("h3", testTitle, "receipt-test-title");
    status.dataset.ok = String(tests.ok);
    card.append(status, stats.childElementCount ? stats : element("p", tests.summary || "", "muted"));
  }

  const changedFiles = [...new Set(receipt.artifacts.map((entry) => entry?.path).filter((path) => typeof path === "string"))];
  const handoff = Array.isArray(receipt.handoff_files) ? receipt.handoff_files : [];
  const otherFiles = [...new Set(handoff.filter((path) => typeof path === "string" && !changedFiles.includes(path)))];
  if (changedFiles.length) {
    card.append(element("h3", "本次更新"), fileList(changedFiles, receipt.agent_id, taskId));
  }
  if (otherFiles.length) {
    const details = element("details", undefined, "receipt-details");
    details.append(element("summary", `其他交接文件（${otherFiles.length}）`), fileList(otherFiles, receipt.agent_id, taskId));
    card.append(details);
  }
  if (receipt.error) card.append(element("p", receipt.error, "receipt-error"));

  const tests = receipt.tests;
  if (taskId || note || tests?.details || tests?.report) {
    const details = element("details", undefined, "receipt-details");
    details.append(element("summary", "执行详情"));
    const text = element("div", undefined, "markdown");
    appendMessageText(text, note, noteHtml);
    if (tests?.details) text.append(element("pre", tests.details));
    if (tests?.report) text.append(element("code", tests.report));
    if (taskId) {
      const identity = element("p", "任务编号 ", "muted");
      identity.append(element("code", taskId));
      text.append(identity);
    }
    details.append(text);
    card.append(details);
  }
  return card;
}

function showTaskTitles(content, message) {
  if (message.kind === "progress" || message.kind === "result") {
    for (const code of content.querySelectorAll("code")) {
      if (code.closest("pre")) continue;
      const title = taskLabel(code.textContent);
      if (title !== code.textContent) code.replaceWith(element("strong", title));
    }
  }
  if (message.sender === "planner" && message.subtasks?.length) {
    for (const paragraph of content.querySelectorAll("p")) {
      const first = paragraph.firstChild;
      if (first?.nodeType !== Node.TEXT_NODE) continue;
      const match = first.data.match(/^【([^】\r\n]+)】/);
      if (!match || !message.subtasks.some((subtask) => subtask.id === match[1])) continue;
      first.data = first.data.slice(match[0].length).trimStart();
      paragraph.prepend(element("strong", taskLabel(match[1]), "result-subheading"));
    }
  }
}

function renderMessage(message) {
  const article = element("article", undefined, "message");
  article.dataset.sender = message.sender;
  const name = label(message.sender);
  const avatar = element("span", name.charAt(0).toUpperCase(), "avatar");
  avatar.setAttribute("aria-hidden", "true");
  const identity = element("header", name);
  if (message.channel.startsWith("private:")) {
    identity.append(element("small", `私聊 · ${label(message.channel.slice(8))}`));
  }
  const content = element("div", undefined, "message-content markdown");
  if (message.receipt) {
    content.classList.add("message-receipt");
    content.append(renderReceipt(message.task_id, message.receipt, message.content, message.html));
  } else {
    appendMessageText(content, message.content, message.html);
    for (const section of message.sections || []) {
      const { title, content: text, receipt } = section;
      if (receipt) {
        content.append(renderReceipt(title, receipt, receipt.summary));
      } else {
        content.append(element("h3", taskLabel(title)), element("p", text, "plain-text"));
      }
    }
    showTaskTitles(content, message);
  }
  if (message.kind === "progress") content.classList.add("progress-message");
  const body = element("div", undefined, "message-body");
  body.append(identity, content);
  article.append(avatar, body);
  return article;
}

let stateVersion = 0;

const sessionQuery = (id) => `conversation=${encodeURIComponent(id)}`;
const fileUrl = (id, suffix = "", session = conversationId) =>
  `/api/files/${encodeURIComponent(id)}${suffix}?${sessionQuery(session)}`;

async function refresh({ full = false } = {}) {
  const version = ++stateVersion;
  const session = conversationId;
  const since = !full && session === state?.conversation_id ? state.message_count : 0;
  try {
    const next = await api(session ? `/api/state?${sessionQuery(session)}&since=${since}` : "/api/state");
    if (version !== stateVersion) return;
    if (since && next.message_count >= since) next.messages = [...state.messages, ...next.messages];
    if (!connected) showError("");
    connected = true;
    conversationId = next.conversation_id;
    render(next);
  } catch {
    if (version !== stateVersion) return;
    connected = false;
    get("mode").lastChild.textContent = "连接中断";
    showError("暂时无法读取会话。请检查任务台是否仍在运行。");
    composer();
  }
}

async function switchConversation(id) {
  if (choosing || submitting) return;
  choosing = true;
  const oldId = conversationId;
  const input = get("message");
  const oldTarget = get("target").value;
  stateVersion += 1;
  showError("");
  composer();
  try {
    if (id) {
      await api("/api/conversations/select", { id });
    } else {
      id = (await api("/api/conversations", {})).id;
    }
    drafts.set(oldId, { text: input.value, target: oldTarget });
    conversationId = id;
    previous.clear();
    get("preview").close();
    const draft = drafts.get(id);
    input.value = draft?.text || "";
    await refresh({ full: true });
    const target = get("target");
    if (state?.phase !== "needs_input" && state?.roles[draft?.target]) target.value = draft.target;
    get("chat").scrollTop = get("chat").scrollHeight;
    get("execution-scroll").scrollTop = 0;
  } catch (error) {
    get("conversation-select").value = oldId;
    showError(error.message);
  } finally {
    choosing = false;
    composer();
  }
}

get("conversation-select").addEventListener("change", (event) => switchConversation(event.target.value));
get("conversation-new").addEventListener("click", () => switchConversation(null));
get("conversation-rename").addEventListener("click", () => {
  const active = state.conversations.find((entry) => entry.id === conversationId);
  const input = get("rename-input");
  input.value = active.title;
  get("rename-dialog").showModal();
  input.select();
});
get("rename-cancel").addEventListener("click", () => get("rename-dialog").close());
get("rename-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const title = get("rename-input").value.trim();
  if (!title || choosing) return;
  choosing = true;
  get("rename-dialog").close();
  showError("");
  composer();
  try {
    await api("/api/conversations/rename", { id: conversationId, title });
    await refresh();
  } catch (error) {
    showError(error.message);
  } finally {
    choosing = false;
    composer();
  }
});

async function preview(id, meta) {
  const session = conversationId;
  try {
    const file = await api(fileUrl(id, "", session));
    if (session !== conversationId) return;
    currentPreviewText = file.content || "";
    get("preview-title").textContent = file.name;
    const roundText = Number.isInteger(meta?.round) ? `第 ${meta.round} 轮 · ` : "";
    get("preview-meta").textContent = `${roundText}${label(file.agent)}`;
    const saved = get("preview-saved");
    saved.textContent = file.saved_path ? `本地副本：${file.saved_path}` :
      file.save_failed ? "自动保存失败，可手动下载此文件。" : "";
    saved.hidden = !saved.textContent;
    saved.classList.toggle("file-save-failed", Boolean(file.save_failed));
    const dl = get("preview-download");
    dl.href = fileUrl(id, "/download", session);
    dl.setAttribute("download", file.name.split("/").pop() || file.name);
    dl.hidden = false;
    get("preview-copy").textContent = "复制";
    const content = get("preview-text");
    if (file.html) {
      content.innerHTML = file.html;
    } else {
      content.replaceChildren(element("pre", file.content));
    }
    get("preview-limit").hidden = !file.truncated;
    get("preview").showModal();
  } catch (error) {
    if (session === conversationId) showError(error.message);
  }
}

async function decide(id, allow, actions, session) {
  const buttons = [...actions.children];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    await api("/api/approval", { id, allow, conversation_id: session });
    if (session === conversationId && !choosing) await refresh();
  } catch (error) {
    if (session === conversationId) showError(error.message);
    buttons.forEach((button) => { button.disabled = false; });
  }
}

get("preview-copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(currentPreviewText);
    get("preview-copy").textContent = "已复制";
    setTimeout(() => { get("preview-copy").textContent = "复制"; }, 1600);
  } catch {
    showError("无法访问剪贴板，请手动复制或下载文件。");
  }
});

get("message").addEventListener("input", composer);
get("message").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!get("send").disabled) get("composer").requestSubmit();
});
get("example").addEventListener("click", () => {
  get("message").value = example;
  get("message").focus();
  composer();
});
get("import").addEventListener("change", async (event) => {
  const [file] = event.target.files;
  if (!file) return;
  const session = conversationId;
  try {
    if (file.size > 80_000) throw new Error("文本文件过长。");
    const content = await file.text();
    if (session !== conversationId) return;
    const message = get("message");
    const appended = [message.value.trim(), content].filter(Boolean).join("\n\n");
    if (appended.length > message.maxLength) throw new Error("文本超出任务输入字数限制。");
    message.value = appended;
    message.focus();
    showError("");
    composer();
  } catch (error) {
    showError(error.message);
  } finally {
    event.target.value = "";
  }
});
get("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (get("send").disabled) return;
  const input = get("message");
  const submittedText = input.value;
  submitting = true;
  showError("");
  composer();
  try {
    await api("/api/messages", {
      message: submittedText, target: get("target").value || null, conversation_id: conversationId,
    });
    if (input.value === submittedText) input.value = "";
    await refresh();
  } catch (error) {
    showError(error.message);
  } finally {
    submitting = false;
    composer();
  }
});

async function poll() {
  if (!choosing && !submitting) await refresh();
  setTimeout(poll, 500);
}
poll();
