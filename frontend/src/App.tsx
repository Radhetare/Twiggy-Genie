import { FormEvent, useEffect, useRef, useState } from "react";
import { api, streamChat, UnauthorizedError } from "./api";
import Markdown from "./Markdown";
import { useVoice } from "./useVoice";
import type {
  Cart,
  ChatMessage,
  ChatSessionSummary,
  ContextSuggestions,
  DietType,
  Order,
  OrderPreview,
  ToolTraceItem,
  UserProfile,
} from "./types";

const CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const DIETS: DietType[] = ["veg", "jain", "eggetarian", "nonveg"];
const SESSION_IDLE_MS = 2 * 60 * 1000; // 2 minutes inactivity auto-logout
const LAST_ACTIVE_KEY = "tg_last_active";
const SUGGESTIONS = [
  "Show open restaurants in my city",
  "Find high-rated food under ₹500",
  "Bina moongphali kuch teekha veg lao",
  "View my cart and preview order",
];

const PASSWORD_RULES: { label: string; test: (v: string) => boolean }[] = [
  { label: "8+ characters", test: (v) => v.length >= 8 },
  { label: "1 uppercase letter (A-Z)", test: (v) => /[A-Z]/.test(v) },
  { label: "1 lowercase letter (a-z)", test: (v) => /[a-z]/.test(v) },
  { label: "1 number (0-9)", test: (v) => /\d/.test(v) },
  { label: "1 special character (!@#$…)", test: (v) => /[^A-Za-z0-9]/.test(v) },
];

const EMPTY_CART: Cart = {
  restaurant_id: null,
  restaurant_name: null,
  restaurant_is_open: null,
  version: 1,
  items: [],
  item_count: 0,
  subtotal: 0,
  estimated_prep_minutes: 0,
};

export default function App() {
  const [token, setToken] = useState<string | null>(() => localStorage.getItem("tg_token"));
  const [user, setUser] = useState<UserProfile | null>(null);
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [authError, setAuthError] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState<DietType>("veg");
  const [allergensText, setAllergensText] = useState("");
  const [budget, setBudget] = useState("500");

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [trace, setTrace] = useState<ToolTraceItem[]>([]);

  const [cart, setCart] = useState<Cart>(EMPTY_CART);
  const [preview, setPreview] = useState<OrderPreview | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const [sideError, setSideError] = useState("");
  const [profileOpen, setProfileOpen] = useState(false);
  const [traceOpen, setTraceOpen] = useState(false);
  const [chatsOpen, setChatsOpen] = useState(false);
  const [ordersOpen, setOrdersOpen] = useState(false);
  const [chatSessions, setChatSessions] = useState<ChatSessionSummary[]>([]);
  const [contextSuggestions, setContextSuggestions] = useState<ContextSuggestions | null>(null);
  const [voiceReply, setVoiceReply] = useState(false);
  const voice = useVoice();
  const chatEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // G3: Subscribe to live order status transitions via SSE (cookie-authenticated).
  const hasActiveOrder = orders.some((o) =>
    ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"].includes(o.status)
  );
  useEffect(() => {
    if (!token || !hasActiveOrder) return;
    const base = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";
    const es = new EventSource(`${base}/api/orders/stream`, { withCredentials: true });
    es.addEventListener("order_status", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data) as {
          order_id: string;
          restaurant_name: string;
          status: string;
          eta_minutes: number;
        };
        setOrders((prev) =>
          prev.map((o) => (o.id === data.order_id ? { ...o, status: data.status } : o))
        );
        setMessages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            role: "assistant",
            text: `📦 Order update from **${data.restaurant_name}**: status is now **${data.status.replace(/_/g, " ")}** (ETA ~${data.eta_minutes} min).`,
            provider: "live-order-tracker",
          },
        ]);
      } catch {
        // ignore malformed event
      }
    });
    return () => {
      es.close();
    };
  }, [token, hasActiveOrder]);

  useEffect(() => {
    if (!token) {
      setUser(null);
      return;
    }
    Promise.all([api.me(token), api.getCart(token), api.listOrders(token)])
      .then(([profile, cartData, orderList]) => {
        setUser(profile);
        setCity(profile.city);
        setDiet(profile.diet);
        setAllergensText(profile.allergens.join(", "));
        setBudget(String(profile.default_budget));
        setCart(cartData);
        setOrders(orderList);
        api.getSuggestions(token).then(setContextSuggestions).catch(() => {});
      })
      .catch(() => {
        localStorage.removeItem("tg_token");
        setToken(null);
      });
  }, [token]);

  async function handleAuth(e: FormEvent) {
    e.preventDefault();
    setAuthError("");
    try {
      const res =
        authMode === "login"
          ? await api.login(email, password)
          : await api.signup({
              email,
              password,
              city,
              diet,
              allergens: allergensText
                .split(",")
                .map((s) => s.trim())
                .filter(Boolean),
              default_budget: Number(budget) || 500,
            });
      localStorage.setItem("tg_token", res.token);
      localStorage.setItem(LAST_ACTIVE_KEY, String(Date.now()));
      setToken(res.token);
      setUser(res.user);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed");
    }
  }

  function logout(reason?: string) {
    if (token) {
      api.logout(token).catch(() => {});
    }
    localStorage.removeItem("tg_token");
    localStorage.removeItem(LAST_ACTIVE_KEY);
    setToken(null);
    setUser(null);
    setMessages([]);
    setTrace([]);
    setSessionId(null);
    setCart(EMPTY_CART);
    setPreview(null);
    setOrders([]);
    setChatSessions([]);
    setChatsOpen(false);
    setOrdersOpen(false);
    if (reason) {
      setAuthError(reason);
    }
  }

  useEffect(() => {
    if (!token) return;

    const now = Date.now();
    const stored = Number(localStorage.getItem(LAST_ACTIVE_KEY) || "0");
    if (stored > 0 && now - stored >= SESSION_IDLE_MS) {
      logout("You were logged out after 2 minutes of inactivity.");
      return;
    }

    let lastWrite = now;
    localStorage.setItem(LAST_ACTIVE_KEY, String(now));

    const recordActivity = () => {
      const ts = Date.now();
      if (ts - lastWrite >= 1000) {
        lastWrite = ts;
        localStorage.setItem(LAST_ACTIVE_KEY, String(ts));
      }
    };

    const checkIdle = () => {
      const last = Number(localStorage.getItem(LAST_ACTIVE_KEY) || "0");
      if (last > 0 && Date.now() - last >= SESSION_IDLE_MS) {
        logout("You were logged out after 2 minutes of inactivity.");
      }
    };

    const events: (keyof WindowEventMap)[] = [
      "mousemove",
      "mousedown",
      "keydown",
      "scroll",
      "touchstart",
      "pointerdown",
    ];
    events.forEach((ev) => window.addEventListener(ev, recordActivity, { passive: true }));
    document.addEventListener("visibilitychange", checkIdle);
    const interval = window.setInterval(checkIdle, 5000);

    return () => {
      events.forEach((ev) => window.removeEventListener(ev, recordActivity));
      document.removeEventListener("visibilitychange", checkIdle);
      window.clearInterval(interval);
    };
  }, [token]);

  async function sendMessage(text: string) {
    if (!token || !text.trim() || sending) return;
    if (voice.listening) voice.stopListening();
    setInput("");
    setSending(true);
    setSideError("");

    const userMsg: ChatMessage = { id: crypto.randomUUID(), role: "user", text };
    const assistantId = crypto.randomUUID();
    setMessages((prev) => [
      ...prev,
      userMsg,
      { id: assistantId, role: "assistant", text: "" },
    ]);

    try {
      let fullAssistantText = "";
      await streamChat(token, text, sessionId, {
        onMeta: (sid) => setSessionId(sid),
        onToolCall: (data) =>
          setTrace((prev) => [
            {
              call_id: data.call_id,
              name: data.name,
              provider: data.provider,
              arguments: data.arguments,
              status: "running",
            },
            ...prev,
          ]),
        onToolResult: (data) =>
          setTrace((prev) =>
            prev.map((item) =>
              item.call_id === data.call_id
                ? {
                    ...item,
                    is_error: data.is_error,
                    result: data.result,
                    status: data.is_error ? "error" : "ok",
                  }
                : item
            )
          ),
        onDelta: (chunk) => {
          fullAssistantText += chunk;
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, text: m.text + chunk } : m
            )
          );
        },
        onCart: (cartData) => {
          setCart(cartData);
          setPreview(null);
        },
        onDone: (meta) => {
          setSessionId(meta.session_id);
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? { ...m, provider: `${meta.provider} · ${meta.model}` }
                : m
            )
          );
          if (voiceReply && fullAssistantText.trim()) {
            voice.speak(fullAssistantText);
          }
          api.listOrders(token).then(setOrders).catch(() => {});
        },
        onError: (msg) =>
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, role: "error", text: msg } : m
            )
          ),
      });
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        logout(err.message);
        return;
      }
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? {
                ...m,
                role: "error",
                text: err instanceof Error ? err.message : "Streaming error",
              }
            : m
        )
      );
    } finally {
      setSending(false);
    }
  }

  async function openChatsModal() {
    if (!token) return;
    setChatsOpen(true);
    try {
      setChatSessions(await api.listChatSessions(token));
    } catch {
      setChatSessions([]);
    }
  }

  async function loadSavedChat(sid: string) {
    if (!token) return;
    try {
      const stored = await api.getChatMessages(token, sid);
      setSessionId(sid);
      setMessages(
        stored.map((m) => ({
          id: m.id,
          role: m.role,
          text: m.content,
          provider: m.provider || undefined,
        }))
      );
      setTrace([]);
      setChatsOpen(false);
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Failed to load chat");
    }
  }

  async function deleteSavedChat(sid: string) {
    if (!token) return;
    await api.resetChat(token, sid).catch(() => {});
    setChatSessions((prev) => prev.filter((s) => s.id !== sid));
    if (sessionId === sid) {
      setSessionId(null);
      setMessages([]);
      setTrace([]);
    }
  }

  async function openOrdersModal() {
    if (!token) return;
    setOrdersOpen(true);
    try {
      setOrders(await api.listOrders(token));
    } catch {
      // keep existing orders snapshot
    }
  }

  async function resetChat() {
    setSessionId(null);
    setMessages([]);
    setTrace([]);
  }

  async function updateQty(dishId: string, qty: number) {
    if (!token) return;
    setSideError("");
    try {
      const updated = await api.updateCartItem(token, dishId, qty);
      setCart(updated);
      setPreview(null);
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Failed to update cart");
    }
  }

  async function handlePreview() {
    if (!token) return;
    setSideError("");
    try {
      setPreview(await api.previewOrder(token));
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Preview failed");
    }
  }

  async function handleConfirmHighValue() {
    if (!token || !preview) return;
    setSideError("");
    try {
      await api.confirmHighValue(token, preview.confirmation_id);
      setPreview({ ...preview, high_value_confirmed: true });
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Confirmation failed");
    }
  }

  async function handlePlaceOrder() {
    if (!token || !preview) return;
    setSideError("");
    try {
      await api.placeOrder(token, preview.confirmation_id);
      setPreview(null);
      const [newCart, newOrders] = await Promise.all([
        api.getCart(token),
        api.listOrders(token),
      ]);
      setCart(newCart);
      setOrders(newOrders);
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Order failed");
    }
  }

  async function handleSaveProfile(e: FormEvent) {
    e.preventDefault();
    if (!token) return;
    try {
      const updated = await api.updateProfile(token, {
        city,
        diet,
        allergens: allergensText
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        default_budget: Number(budget) || 500,
      });
      setUser(updated);
      setProfileOpen(false);
      api.getSuggestions(token).then(setContextSuggestions).catch(() => {});
    } catch (err) {
      setSideError(err instanceof Error ? err.message : "Profile update failed");
    }
  }

  if (!token || !user) {
    const passwordValid = PASSWORD_RULES.every((r) => r.test(password));
    return (
      <div className="auth-wrap">
        <form className="auth-card" onSubmit={handleAuth}>
          <div className="brand">
            <span className="brand-dot" />
            <span>Twiggy Genie</span>
          </div>
          <p className="muted">AI food ordering with code-level safety guardrails.</p>
          <div className="tabs">
            <button
              type="button"
              className={authMode === "login" ? "active" : ""}
              onClick={() => setAuthMode("login")}
            >
              Login
            </button>
            <button
              type="button"
              className={authMode === "signup" ? "active" : ""}
              onClick={() => setAuthMode("signup")}
            >
              Sign Up
            </button>
          </div>
          {authError && <div className="error-text">{authError}</div>}
          <div className="field">
            <label>Email</label>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div className="field">
            <label>Password{authMode === "signup" ? " (min 8 characters)" : ""}</label>
            <input
              type="password"
              required
              minLength={authMode === "signup" ? 8 : 1}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            {authMode === "signup" && (
              <ul className="pw-rules">
                {PASSWORD_RULES.map((rule) => {
                  const ok = rule.test(password);
                  return (
                    <li key={rule.label} className={ok ? "ok" : ""}>
                      {ok ? "✓" : "○"} {rule.label}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
          {authMode === "signup" && (
            <>
              <div className="field">
                <label>City</label>
                <select value={city} onChange={(e) => setCity(e.target.value)}>
                  {CITIES.map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Diet</label>
                <select
                  value={diet}
                  onChange={(e) => setDiet(e.target.value as DietType)}
                >
                  {DIETS.map((d) => (
                    <option key={d}>{d}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Allergens (comma-separated)</label>
                <input
                  value={allergensText}
                  onChange={(e) => setAllergensText(e.target.value)}
                  placeholder="peanut, dairy"
                />
              </div>
              <div className="field">
                <label>Default Budget (₹)</label>
                <input
                  type="number"
                  min={0}
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                />
              </div>
            </>
          )}
          <button
            className="btn btn-primary"
            style={{ width: "100%" }}
            type="submit"
            disabled={authMode === "signup" && !passwordValid}
          >
            {authMode === "login" ? "Sign In" : "Create Account"}
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          <span>Twiggy Genie</span>
        </div>
        <div className="topbar-right">
          <span className="badge">
            {user.city} · {user.diet} · ₹{user.default_budget}
          </span>
          <button className="btn btn-sm" onClick={openChatsModal}>
            Chats
          </button>
          <button className="btn btn-sm" onClick={openOrdersModal}>
            Orders ({orders.length})
          </button>
          <button
            className="btn btn-sm"
            onClick={() => {
              if (voiceReply) voice.stopSpeaking();
              setVoiceReply((v) => !v);
            }}
            title="Toggle spoken replies"
          >
            {voiceReply ? "🔊 Voice On" : "🔇 Voice Off"}
          </button>
          <button
            className="btn btn-sm"
            onClick={() => setTraceOpen((v) => !v)}
          >
            {traceOpen ? "Hide Trace" : `Trace (${trace.length})`}
          </button>
          <button className="btn btn-sm" onClick={() => setProfileOpen(true)}>
            Profile
          </button>
          <button className="btn btn-sm" onClick={resetChat}>
            New Chat
          </button>
          <button className="btn btn-sm" onClick={() => logout()}>
            Logout
          </button>
        </div>
      </header>

      <div className="workspace">
        <div className="main-col">
          <div className="chat-area">
            {messages.length === 0 && (
              <div className="panel">
                <h3>Ask Genie what you're craving</h3>
                <p className="muted">
                  Respects your diet ({user.diet}), allergens (
                  {user.allergens.join(", ") || "none"}), and budget (₹
                  {user.default_budget}).
                </p>
                {contextSuggestions && (
                  <div className="warning-box" style={{ marginBottom: 10 }}>
                    <strong>
                      {contextSuggestions.weather.condition === "rainy"
                        ? "🌧️"
                        : contextSuggestions.weather.condition === "hot"
                          ? "☀️"
                          : contextSuggestions.weather.condition === "cool"
                            ? "🌤️"
                            : "🕒"}{" "}
                      {contextSuggestions.weather.temp_c !== null
                        ? `${contextSuggestions.weather.temp_c}°C · `
                        : ""}
                      {contextSuggestions.time_bucket.replace(/_/g, " ")}
                    </strong>{" "}
                    — {contextSuggestions.reason}
                    {contextSuggestions.dishes.length > 0 && (
                      <div className="chips" style={{ marginTop: 6 }}>
                        {contextSuggestions.dishes.slice(0, 3).map((d) => (
                          <button
                            key={d.dish_id}
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              sendMessage(
                                `Tell me about ${d.name} (${d.dish_id}) from ${d.restaurant_name}`
                              )
                            }
                          >
                            {d.name} · ₹{d.price}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                <div className="chips">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      className="btn btn-sm"
                      onClick={() => sendMessage(s)}
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((m) => (
              <div key={m.id} className={`msg ${m.role}`}>
                {m.role === "assistant" && m.text ? (
                  <Markdown text={m.text} />
                ) : (
                  <div>{m.text || (sending ? "Thinking…" : "")}</div>
                )}
                {m.provider && <div className="msg-meta">{m.provider}</div>}
              </div>
            ))}
            <div ref={chatEndRef} />
          </div>

          <div>
            {traceOpen && trace.length > 0 && (
              <div className="trace-panel">
                <div className="trace-title">Tool-Call Trace (debug)</div>
                {trace.map((t) => (
                  <div
                    key={t.call_id}
                    className={`trace-item ${t.status === "ok" ? "ok" : t.status === "error" ? "error" : ""}`}
                  >
                    <div>
                      <strong>{t.name}</strong>{" "}
                      {t.provider && <span className="muted">[{t.provider}]</span>}{" "}
                      · {t.status}
                    </div>
                    <div className="muted">{JSON.stringify(t.arguments)}</div>
                  </div>
                ))}
              </div>
            )}
            <form
              className="composer"
              onSubmit={(e) => {
                e.preventDefault();
                sendMessage(input);
              }}
            >
              <input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder={
                  voice.listening
                    ? "Listening… speak your order"
                    : "Ask Genie to find dishes, edit your cart, or track an order…"
                }
                disabled={sending}
              />
              <button
                type="button"
                className={`btn btn-mic ${voice.listening ? "listening" : ""}`}
                disabled={!voice.supported || sending}
                title={
                  voice.supported
                    ? voice.listening
                      ? "Stop listening"
                      : "Speak your order (en-IN)"
                    : "Voice input not supported in this browser"
                }
                onClick={() =>
                  voice.startListening(input, (combined) => {
                    setInput(combined);
                  })
                }
              >
                {voice.listening ? "⏹" : "🎙️"}
              </button>
              <button className="btn btn-primary" disabled={sending || !input.trim()}>
                Send
              </button>
            </form>
          </div>
        </div>

        <aside className="sidebar">
          <div className="panel">
            <h3>
              Live Cart {cart.item_count > 0 ? `(${cart.item_count})` : ""}
            </h3>
            {sideError && <div className="error-text">{sideError}</div>}
            {cart.restaurant_name && (
              <div className="muted" style={{ marginBottom: 8 }}>
                From {cart.restaurant_name} · v{cart.version}
              </div>
            )}
            {cart.items.length === 0 ? (
              <p className="muted">Your cart is empty.</p>
            ) : (
              <>
                {cart.items.map((item) => (
                  <div className="cart-item" key={item.dish_id}>
                    <div>
                      <div>{item.name}</div>
                      <div className="muted">
                        ₹{item.unit_price} × {item.quantity} = ₹{item.line_total}
                      </div>
                    </div>
                    <div className="row">
                      <button
                        className="btn btn-sm"
                        onClick={() => updateQty(item.dish_id, item.quantity - 1)}
                      >
                        -
                      </button>
                      <button
                        className="btn btn-sm"
                        onClick={() => updateQty(item.dish_id, item.quantity + 1)}
                      >
                        +
                      </button>
                    </div>
                  </div>
                ))}
                <div style={{ marginTop: 10, fontWeight: 600 }}>
                  Subtotal: ₹{cart.subtotal}
                </div>
                <div className="row" style={{ marginTop: 10 }}>
                  <button className="btn btn-primary" onClick={handlePreview}>
                    Preview
                  </button>
                  <button
                    className="btn btn-danger btn-sm"
                    onClick={async () => {
                      if (!token) return;
                      setCart(await api.clearCart(token));
                      setPreview(null);
                    }}
                  >
                    Clear
                  </button>
                </div>
              </>
            )}

            {preview && (
              <div style={{ marginTop: 12 }}>
                <div className="muted">
                  ETA: {preview.eta_minutes} min · Total: ₹{preview.subtotal}
                </div>
                {preview.warnings.map((w) => (
                  <div className="warning-box" key={w.code}>
                    {w.message}
                  </div>
                ))}
                <div className="row" style={{ marginTop: 10 }}>
                  {preview.requires_high_value_confirm &&
                    !preview.high_value_confirmed && (
                      <button
                        className="btn btn-primary btn-sm"
                        onClick={handleConfirmHighValue}
                      >
                        Confirm &gt;₹2,000
                      </button>
                    )}
                  <button
                    className="btn btn-primary btn-sm"
                    disabled={
                      preview.requires_high_value_confirm &&
                      !preview.high_value_confirmed
                    }
                    onClick={handlePlaceOrder}
                  >
                    Place Order
                  </button>
                </div>
              </div>
            )}
          </div>

          <div className="panel">
            <h3>Active Orders</h3>
            {(() => {
              const activeOrders = orders.filter((o) =>
                ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"].includes(o.status)
              );
              if (activeOrders.length === 0) {
                return (
                  <p className="muted">
                    No active orders.{" "}
                    <button
                      type="button"
                      className="link-btn"
                      onClick={openOrdersModal}
                    >
                      View previous orders →
                    </button>
                  </p>
                );
              }
              return activeOrders.map((o) => (
                <div className="cart-item" key={o.id}>
                  <div>
                    <div>
                      {o.restaurant_name || o.restaurant_id} · ₹{o.subtotal}
                    </div>
                    <div className="muted">
                      {o.status} · ETA {o.eta_minutes}m
                    </div>
                  </div>
                  {["PLACED", "ACCEPTED", "PREPARING"].includes(o.status) && (
                    <button
                      className="btn btn-danger btn-sm"
                      onClick={async () => {
                        if (!token) return;
                        await api.cancelOrder(token, o.id);
                        setOrders(await api.listOrders(token));
                      }}
                    >
                      Cancel
                    </button>
                  )}
                </div>
              ));
            })()}
          </div>
        </aside>
      </div>

      {chatsOpen && (
        <div className="modal-backdrop" onClick={() => setChatsOpen(false)}>
          <div className="modal modal-wide" onClick={(e) => e.stopPropagation()}>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
              <h3 style={{ margin: 0 }}>Past Chats ({chatSessions.length}/20)</h3>
              <button type="button" className="btn btn-sm" onClick={() => setChatsOpen(false)}>
                Close
              </button>
            </div>
            {chatSessions.length === 0 ? (
              <p className="muted">No saved chats yet.</p>
            ) : (
              <div className="history-list">
                {chatSessions.map((s) => (
                  <div className="history-card" key={s.id}>
                    <div
                      className="history-card-body"
                      onClick={() => loadSavedChat(s.id)}
                    >
                      <div className="history-title">{s.title}</div>
                      <div className="muted">
                        {s.message_count} messages ·{" "}
                        {new Date(s.updated_at).toLocaleString()}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => deleteSavedChat(s.id)}
                    >
                      Delete
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {ordersOpen && (
        <div className="modal-backdrop" onClick={() => setOrdersOpen(false)}>
          <div className="modal modal-wide" onClick={(e) => e.stopPropagation()}>
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 12 }}>
              <h3 style={{ margin: 0 }}>Previous Orders ({orders.length})</h3>
              <button type="button" className="btn btn-sm" onClick={() => setOrdersOpen(false)}>
                Close
              </button>
            </div>
            {orders.length === 0 ? (
              <p className="muted">You haven't placed any orders yet.</p>
            ) : (
              <div className="history-list">
                {orders.map((o) => (
                  <div className="order-history-card" key={o.id}>
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>{o.restaurant_name || o.restaurant_id}</strong>
                      <span className={`status-pill status-${o.status.toLowerCase()}`}>
                        {o.status}
                      </span>
                    </div>
                    <div className="muted" style={{ marginTop: 4 }}>
                      {new Date(o.created_at).toLocaleString()} · ETA {o.eta_minutes}m ·{" "}
                      {o.delivery_address}
                    </div>
                    {o.items && o.items.length > 0 && (
                      <ul className="order-items-list">
                        {o.items.map((item, idx) => (
                          <li key={`${item.dish_id}-${idx}`}>
                            <span>
                              {item.dish_name} × {item.quantity}
                            </span>
                            <span>₹{item.unit_price * item.quantity}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    <div
                      className="row"
                      style={{ justifyContent: "space-between", marginTop: 8 }}
                    >
                      <strong>Total: ₹{o.subtotal}</strong>
                      {["PLACED", "ACCEPTED", "PREPARING"].includes(o.status) && (
                        <button
                          className="btn btn-danger btn-sm"
                          onClick={async () => {
                            if (!token) return;
                            await api.cancelOrder(token, o.id);
                            setOrders(await api.listOrders(token));
                          }}
                        >
                          Cancel
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {profileOpen && (
        <div className="modal-backdrop" onClick={() => setProfileOpen(false)}>
          <form
            className="modal"
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleSaveProfile}
          >
            <h3 style={{ marginTop: 0 }}>Edit Profile</h3>
            <div className="field">
              <label>City</label>
              <select value={city} onChange={(e) => setCity(e.target.value)}>
                {CITIES.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>Diet</label>
              <select
                value={diet}
                onChange={(e) => setDiet(e.target.value as DietType)}
              >
                {DIETS.map((d) => (
                  <option key={d}>{d}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>Allergens (comma-separated)</label>
              <input
                value={allergensText}
                onChange={(e) => setAllergensText(e.target.value)}
              />
            </div>
            <div className="field">
              <label>Default Budget (₹)</label>
              <input
                type="number"
                min={0}
                value={budget}
                onChange={(e) => setBudget(e.target.value)}
              />
            </div>
            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn"
                onClick={() => setProfileOpen(false)}
              >
                Cancel
              </button>
              <button type="submit" className="btn btn-primary">
                Save
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
