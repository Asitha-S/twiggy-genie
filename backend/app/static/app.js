"use strict";
// Text from restaurants and from the model is only ever set as textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const rupees = (n) => "₹" + Number(n).toLocaleString("en-IN");
let mode = "login"; // login, signup or profile
let countdown;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(method, path, body) {
  let response;
  try {
    response = await fetch("/api" + path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw { message: "No connection. Check your internet and try again." };
  }
  const data = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (response.ok) return data;
  throw problem(data, response.status);
}

function problem(data, status) {
  const message = data.message || "Please check what you entered and try again.";
  return { status, message: [message, data.hint].filter(Boolean).join(" ") };
}

// Send a message and pass on each event as it arrives. Returns the finished turn.
async function streamTurn(text, onEvent) {
  try {
    const response = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    if (!response.ok) throw problem(await response.json().catch(() => ({})), response.status);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (let part = await reader.read(); !part.done; part = await reader.read()) {
      const lines = (buffer + part.value).split("\n\n");
      buffer = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line.replace(/^data: /, ""));
        if (event.type === "done") return event.turn;
        if (event.type === "error") throw problem(event.error);
        onEvent(event);
      }
    }
  } catch (error) {
    if (!(error instanceof Error)) throw error; // one of ours, with a message for the user
  }
  throw { message: "The connection dropped. Reload the page to see where your order stands." };
}

// Login, signup and profile share one form.
async function showForm(next) {
  mode = next;
  updates?.close();
  const text = {
    login: ["Log in", "Log in", "Create an account"],
    signup: ["Create an account", "Sign up", "I already have an account"],
    profile: ["Your profile", "Save", "Back to chat"],
  }[mode];
  $("welcome-title").textContent = text[0];
  $("form-submit").textContent = text[1];
  $("form-switch").textContent = text[2];
  $("form-error").textContent = "";
  const form = $("login-form");
  for (const name of ["email", "password"]) {
    form[name].disabled = mode === "profile";
    form[name].parentElement.hidden = mode === "profile";
  }
  form.password.autocomplete = mode === "signup" ? "new-password" : "current-password";
  $("profile-fields").hidden = mode === "login";
  $("app").hidden = true;
  $("welcome").hidden = false;
  $("nav").hidden = mode !== "profile";
  if (mode !== "login" && !$("city").options.length) {
    for (const city of await api("GET", "/cities")) $("city").append(new Option(city, city));
  }
  if (mode === "profile") {
    const profile = await api("GET", "/profile");
    form.diet.value = profile.diet;
    form.allergens.value = profile.allergens.join(", ");
    form.city.value = profile.city;
    form.address_line.value = profile.address_line;
    form.budget.value = profile.budget_rupees ?? "";
  }
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const login = { email: form.email.value, password: form.password.value };
  const profile = {
    diet: form.diet.value,
    allergens: form.allergens.value.split(",").map((a) => a.trim()).filter(Boolean),
    city: form.city.value,
    address_line: form.address_line.value,
    budget: form.budget.value === "" ? null : Number(form.budget.value),
  };
  $("form-submit").disabled = true;
  try {
    if (mode === "login") await api("POST", "/auth/login", login);
    if (mode === "signup") await api("POST", "/auth/signup", { ...login, ...profile });
    if (mode === "profile") await api("PUT", "/profile", profile);
    form.password.value = "";
    await showChat();
  } catch (error) {
    $("form-error").textContent = error.message;
  } finally {
    $("form-submit").disabled = false;
  }
});

$("form-switch").addEventListener("click", () => {
  if (mode === "profile") showChat();
  else showForm(mode === "login" ? "signup" : "login");
});
$("open-profile").addEventListener("click", () => showForm("profile"));
$("logout").addEventListener("click", async () => {
  await api("POST", "/auth/logout").catch(() => {});
  showForm("login");
});
$("new-chat").addEventListener("click", async () => {
  await api("POST", "/chat/reset");
  showChat();
});

function add(node) {
  $("log").append(node);
  scrollToEnd();
  return node;
}

function scrollToEnd() {
  $("log").scrollTop = $("log").scrollHeight;
}

function billLines(cart) {
  const list = el("ul", undefined, "lines");
  const line = (name, amount, className) => {
    const item = el("li", undefined, className);
    item.append(el("span", name), el("span", amount));
    list.append(item);
  };
  for (const item of cart.items) line(`${item.quantity} × ${item.name}`, rupees(item.line_total_rupees));
  line("Delivery", rupees(cart.delivery_fee_rupees));
  line("Total", rupees(cart.total_rupees), "total");
  return list;
}

function showCart(cart) {
  const box = $("cart");
  box.replaceChildren(el("h2", "Cart"));
  if (!cart) return box.append(el("p", "The cart could not be loaded.", "error"));
  if (!cart.items.length) return box.append(el("p", "Empty. Ask Genie for something to eat.", "note"));
  box.append(el("p", cart.restaurant_name, "note"), billLines(cart));
  box.append(el("p", `About ${cart.eta_minutes} minutes`, "note"));
}

function showPreview(preview) {
  document.querySelector(".card")?.remove();
  clearInterval(countdown);
  if (!preview) return;
  const card = el("div", undefined, "card");
  card.append(el("h2", `Your order from ${preview.restaurant_name}`), billLines(preview));
  card.append(el("p", `To ${preview.delivery_address}, in about ${preview.eta_minutes} minutes`, "note"));
  for (const warning of preview.warnings) card.append(el("p", warning, "note warn"));
  const reasons = { HIGH_VALUE: "above ₹2,000", OVER_BUDGET: "above your budget" };
  const needed = preview.required_acknowledgements.map((a) => reasons[a]);
  if (needed.length) card.append(el("p", `This total is ${needed.join(" and ")}.`, "note warn"));
  const button = el("button", preview.asked_again ? `Yes, order it even though it is ${needed.join(" and ")}` : "Confirm");
  button.type = "button";
  button.addEventListener("click", () => send("yes"));
  const clock = el("p", "", "note");
  card.append(button, clock);
  const tick = () => {
    const left = Math.floor((new Date(preview.expires_at) - Date.now()) / 1000);
    clock.textContent = left > 0
      ? `Valid for ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`
      : "Expired. Confirm to get a new preview.";
    if (left <= 0) clearInterval(countdown);
  };
  tick();
  countdown = setInterval(tick, 1000);
  add(card);
}

function showOrder(order) {
  const box = $("order");
  box.hidden = !order;
  if (!order) return;
  const steps = el("ol", undefined, "steps");
  for (const step of order.timeline) {
    const name = step.status.replaceAll("_", " ").toLowerCase();
    steps.append(el("li", `${name}, ${step.at_ist}`, step.reached ? "reached" : ""));
  }
  box.replaceChildren(el("h2", `Order ${order.order_id}: ${order.status.replaceAll("_", " ").toLowerCase()}`), steps);
}

const UPDATES = {
  ACCEPTED: "The restaurant has accepted order",
  PREPARING: "The kitchen is preparing order",
  OUT_FOR_DELIVERY: "On its way to you: order",
  DELIVERED: "Delivered. Enjoy your food! Order",
  CANCELLED: "Cancelled: order",
};
let updates;

// Show an order, and let the server push each new status until it is delivered or cancelled.
function followOrder(order) {
  updates?.close();
  showOrder(order);
  let status = order?.status;
  if (!order || /DELIVERED|CANCELLED/.test(status)) return;
  updates = new EventSource("/api/chat/order/events");
  updates.onmessage = (event) => {
    const latest = JSON.parse(event.data);
    showOrder(latest);
    if (latest.status !== status) add(el("div", `${UPDATES[latest.status]} ${latest.order_id}.`, "bubble update"));
    status = latest.status;
    if (/DELIVERED|CANCELLED/.test(status)) updates.close();
  };
}

function traceBox(trace, open = false) {
  const box = el("details", undefined, "trace");
  box.open = open;
  box.append(el("summary", `${trace.length} tool call${trace.length > 1 ? "s" : ""}`));
  const list = el("ol");
  for (const call of trace) {
    const args = Object.entries(call.arguments).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ");
    list.append(el("li", `${call.tool}(${args}) → ${call.result}`, call.ok ? "" : "failed"));
  }
  box.append(list);
  return box;
}

async function send(text, spoken = false) {
  if ($("send").disabled) return;
  stopVoice();
  $("send").disabled = true;
  document.querySelectorAll(".card button").forEach((b) => (b.disabled = true));
  add(el("div", text, "bubble user"));
  const working = "Genie is working on it…";
  const waiting = add(el("div", working, "bubble"));
  const trace = [];
  let steps = el("div");
  let reply = "";
  waiting.before(steps);
  $("log").setAttribute("aria-busy", "true"); // screen readers wait for the finished reply
  try {
    const turn = await streamTurn(text, (event) => {
      if (event.type === "tool") {
        trace.push(event.call);
        const box = traceBox(trace, true);
        steps.replaceWith(box);
        steps = box;
      }
      reply = event.type === "tool" || event.text === null ? "" : reply + event.text;
      waiting.textContent = reply || working;
      scrollToEnd();
    });
    waiting.remove();
    steps.remove();
    if (turn.trace.length) add(traceBox(turn.trace));
    add(el("div", turn.reply, "bubble"));
    showCart(turn.cart);
    showPreview(turn.preview);
    if (turn.order) followOrder(turn.order);
    else if (turn.trace.some((c) => c.tool === "cancel_order" && c.ok)) followOrder(await api("GET", "/chat/order"));
    scrollToEnd(); // again, because the cart panel may have changed size
    if (spoken) speak(turn.reply);
  } catch (error) {
    waiting.remove();
    steps.remove();
    if (error.status === 401) return showForm("login");
    add(el("div", error.message, "bubble problem"));
    document.querySelectorAll(".card button").forEach((b) => (b.disabled = false));
  } finally {
    $("send").disabled = false;
    $("log").removeAttribute("aria-busy");
  }
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("message").value.trim();
  if (!text || $("send").disabled) return;
  $("message").value = "";
  send(text);
});

// Voice, with the browser's own speech features. What you say is sent like a typed message, so a
// spoken "yes" goes through the same check on the server.
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let listening = null;

function showListening(busy) {
  const label = busy ? "Stop listening" : "Speak your order";
  $("mic").classList.toggle("busy", busy);
  $("mic").setAttribute("aria-label", label);
  $("mic").title = label;
  $("message").placeholder = busy ? "Listening…" : "A mild dinner with rice";
}

function stopVoice() {
  listening?.abort();
  listening = null;
  window.speechSynthesis?.cancel();
  showListening(false);
}

function speak(text) {
  if (!window.speechSynthesis) return;
  const speech = new SpeechSynthesisUtterance(text.replace(/(?:Rs\.?|₹)\s*(\d+(?:,\d+)*(?:\.\d+)?)/g, "$1 rupees"));
  speech.lang = "en-IN";
  speechSynthesis.speak(speech);
}

function listen() {
  stopVoice(); // talking interrupts Genie
  // iPhones only allow speech later if some speech starts during the tap.
  window.speechSynthesis?.speak(new SpeechSynthesisUtterance(""));
  const heard = new Recognition();
  listening = heard;
  heard.lang = "en-IN";
  heard.interimResults = true;
  let text = "";
  let problem = "I did not hear anything. Tap the microphone and try again.";
  heard.onresult = (event) => {
    text = [...event.results].map((r) => r[0].transcript).join(" ").trim();
    $("message").value = text;
  };
  heard.onerror = (event) => {
    if (/not-allowed|service-not-allowed/.test(event.error)) problem = "The microphone is blocked. Allow it for this site in your browser settings.";
    if (/network|audio-capture/.test(event.error)) problem = "Voice is not available right now. Please type instead.";
  };
  heard.onend = () => {
    if (listening !== heard) return; // stopped by the user
    listening = null;
    showListening(false);
    $("message").value = "";
    if (text) send(text, true);
    else add(el("div", problem, "bubble problem"));
  };
  showListening(true);
  heard.start();
}

$("mic").hidden = !Recognition;
$("mic").addEventListener("click", () => (listening ? stopVoice() : listen()));

function greet(usual) {
  add(el("div", "Hi! What would you like to eat?", "bubble"));
  if (!usual) return;
  const button = el("button", `My usual: ${usual.name} from ${usual.restaurant_name}`, "suggestion");
  button.type = "button";
  button.addEventListener("click", () => {
    button.remove();
    send("My usual, please");
  });
  add(button);
}

async function showChat() {
  try {
    const state = await api("GET", "/chat");
    $("welcome").hidden = true;
    $("app").hidden = $("nav").hidden = false;
    $("log").replaceChildren();
    if (!state.messages.length) greet(state.order?.usual_dishes?.[0]);
    for (const m of state.messages) add(el("div", m.text, m.role === "user" ? "bubble user" : "bubble"));
    showCart(state.cart);
    showPreview(state.preview);
    followOrder(state.order);
    scrollToEnd();
    $("message").focus();
  } catch (error) {
    await showForm("login");
    if (error.status !== 401) $("form-error").textContent = error.message;
  }
}

showChat();
