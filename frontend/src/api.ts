import type {
  Cart,
  ChatSessionSummary,
  ContextSuggestions,
  DietType,
  Order,
  OrderPreview,
  StoredChatMessage,
  UserProfile,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

function formatApiError(data: unknown, status: number): string {
  if (data && typeof data === "object") {
    const obj = data as { message?: unknown; detail?: unknown };
    if (typeof obj.message === "string" && obj.message.trim()) {
      return obj.message;
    }
    if (typeof obj.detail === "string" && obj.detail.trim()) {
      return obj.detail;
    }
    if (Array.isArray(obj.detail) && obj.detail.length > 0) {
      return obj.detail
        .map((item) => {
          if (item && typeof item === "object") {
            const err = item as { loc?: unknown[]; msg?: string };
            const field = Array.isArray(err.loc)
              ? err.loc.filter((p) => p !== "body").join(".")
              : "";
            const msg = typeof err.msg === "string" ? err.msg.replace(/^Value error,\s*/i, "") : "Invalid value";
            return field ? `${field}: ${msg}` : msg;
          }
          return String(item);
        })
        .join(" · ");
    }
  }
  return `Request failed (${status})`;
}

async function request<T>(
  path: string,
  token: string | null,
  options: RequestInit = {}
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(formatApiError(data, resp.status));
  }
  return data as T;
}

export const api = {
  signup: (payload: {
    email: string;
    password: string;
    city: string;
    diet: DietType;
    allergens: string[];
    default_budget: number;
  }) =>
    request<{ token: string; user: UserProfile }>("/api/auth/signup", null, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  login: (email: string, password: string) =>
    request<{ token: string; user: UserProfile }>("/api/auth/login", null, {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),

  me: (token: string) => request<UserProfile>("/api/auth/me", token),

  logout: (token: string) =>
    request<{ logged_out: boolean }>("/api/auth/logout", token, { method: "POST" }),

  updateProfile: (
    token: string,
    payload: Partial<Pick<UserProfile, "city" | "diet" | "allergens" | "default_budget">>
  ) =>
    request<UserProfile>("/api/profile", token, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  getCart: (token: string) => request<Cart>("/api/cart", token),

  updateCartItem: (token: string, dishId: string, quantity: number) =>
    request<Cart>(`/api/cart/items/${dishId}`, token, {
      method: "PATCH",
      body: JSON.stringify({ quantity }),
    }),

  clearCart: (token: string) =>
    request<Cart>("/api/cart", token, { method: "DELETE" }),

  previewOrder: (token: string) =>
    request<OrderPreview>("/api/orders/preview", token, { method: "POST" }),

  confirmHighValue: (token: string, confirmationId: string) =>
    request<{ confirmation_id: string; high_value_confirmed: boolean }>(
      "/api/orders/confirm-high-value",
      token,
      {
        method: "POST",
        body: JSON.stringify({ confirmation_id: confirmationId }),
      }
    ),

  placeOrder: (token: string, confirmationId: string) =>
    request<Order>("/api/orders", token, {
      method: "POST",
      body: JSON.stringify({ confirmation_id: confirmationId }),
    }),

  listOrders: (token: string) => request<Order[]>("/api/orders", token),

  cancelOrder: (token: string, orderId: string) =>
    request<Order>(`/api/orders/${orderId}/cancel`, token, { method: "POST" }),

  resetChat: (token: string, sessionId: string) =>
    request<{ cleared: boolean }>(`/api/chat/${sessionId}`, token, {
      method: "DELETE",
    }),

  listChatSessions: (token: string) =>
    request<ChatSessionSummary[]>("/api/chat/sessions", token),

  getChatMessages: (token: string, sessionId: string) =>
    request<StoredChatMessage[]>(`/api/chat/${sessionId}/messages`, token),

  getSuggestions: (token: string) =>
    request<ContextSuggestions>("/api/suggestions", token),
};

export interface StreamHandlers {
  onMeta: (sessionId: string) => void;
  onToolCall: (data: {
    provider: string;
    call_id: string;
    name: string;
    arguments: Record<string, unknown>;
  }) => void;
  onToolResult: (data: {
    call_id: string;
    name: string;
    is_error: boolean;
    result: unknown;
  }) => void;
  onDelta: (text: string) => void;
  onCart: (cart: Cart) => void;
  onDone: (data: { session_id: string; provider: string; model: string }) => void;
  onError: (message: string) => void;
}

export class UnauthorizedError extends Error {
  constructor(message = "Your session expired. Please sign in again.") {
    super(message);
    this.name = "UnauthorizedError";
  }
}

export async function streamChat(
  token: string,
  message: string,
  sessionId: string | null,
  handlers: StreamHandlers
): Promise<void> {
  const resp = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ message, session_id: sessionId }),
  });

  if (resp.status === 401) {
    throw new UnauthorizedError();
  }
  if (!resp.ok || !resp.body) {
    throw new Error(`Chat request failed (${resp.status})`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sepIdx: number;
    while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, sepIdx);
      buffer = buffer.slice(sepIdx + 2);

      let event = "message";
      let dataStr = "{}";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7).trim();
        else if (line.startsWith("data: ")) dataStr = line.slice(6).trim();
      }
      const data = JSON.parse(dataStr);
      if (event === "meta") handlers.onMeta(data.session_id);
      else if (event === "tool_call") handlers.onToolCall(data);
      else if (event === "tool_result") handlers.onToolResult(data);
      else if (event === "delta") handlers.onDelta(data.text);
      else if (event === "cart") handlers.onCart(data);
      else if (event === "done") handlers.onDone(data);
      else if (event === "error") handlers.onError(data.message);
    }
  }
}
