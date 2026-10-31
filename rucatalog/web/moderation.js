"use strict";

const node = (id) => document.getElementById(id);

async function request(path, data) {
  const options = { headers: { Authorization: `Bearer ${node("token").value}` } };
  if (data) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "Ошибка модерации");
  return payload;
}

async function loadQueue(message) {
  const queue = node("queue");
  queue.replaceChildren();
  const status = node("queue-status");
  try {
    const items = await request("/api/moderation");
    status.textContent = message || (items.length ? `Ожидают решения: ${items.length}` : "Очередь пуста.");
    for (const item of items) queue.append(renderItem(item));
  } catch (error) {
    status.textContent = error.message;
  }
}

function renderItem(item) {
  const article = document.createElement("article");
  article.className = "review";
  const title = document.createElement("h3");
  title.textContent = item.title;
  const summary = document.createElement("p");
  summary.textContent = [item.source_id, `${item.price} ₽`, item.reason].join(" · ");
  const form = document.createElement("form");
  const label = document.createElement("label");
  label.textContent = "Идентификатор другого товара";
  const input = document.createElement("input");
  input.autocomplete = "off";
  label.append(input);
  form.append(label);
  for (const [action, caption] of [
    ["approve", "Подтвердить"], ["reassign", "Переназначить"], ["reject", "Отклонить"],
  ]) {
    const button = document.createElement("button");
    button.type = "submit";
    button.value = action;
    button.textContent = caption;
    if (action === "approve" && !item.candidate) button.disabled = true;
    if (action === "reject") button.className = "secondary";
    form.append(button);
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await request(`/api/moderation/${item.id}`, {
        action: event.submitter?.value,
        actor: node("actor").value,
        ean: input.value.trim(),
      });
      await loadQueue("Решение сохранено.");
    } catch (error) {
      node("queue-status").textContent = error.message;
    }
  });
  article.append(title, summary, form);
  return article;
}

node("review-login").addEventListener("submit", (event) => {
  event.preventDefault();
  loadQueue();
});
