export type DietType = "veg" | "jain" | "eggetarian" | "nonveg";

export interface UserProfile {
  id: string;
  email: string;
  city: string;
  address: string;
  lat: number;
  lng: number;
  diet: DietType;
  allergens: string[];
  default_budget: number;
  is_eval_user: boolean;
}

export interface CartItem {
  dish_id: string;
  name: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes: number;
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  restaurant_is_open: boolean | null;
  version: number;
  items: CartItem[];
  item_count: number;
  subtotal: number;
  estimated_prep_minutes: number;
}

export interface GuardrailWarning {
  code: string;
  message: string;
  details: Record<string, unknown>;
}

export interface OrderPreview {
  confirmation_id: string;
  cart_version: number;
  restaurant_id: string;
  restaurant_name: string;
  items: CartItem[];
  subtotal: number;
  eta_minutes: number;
  delivery_address: string;
  requires_high_value_confirm: boolean;
  high_value_confirmed: boolean;
  expires_at: string;
  warnings: GuardrailWarning[];
}

export interface OrderItem {
  dish_id: string;
  dish_name: string;
  unit_price: number;
  quantity: number;
}

export interface Order {
  id: string;
  restaurant_id: string;
  restaurant_name: string | null;
  status: string;
  subtotal: number;
  eta_minutes: number;
  delivery_address: string;
  created_at: string;
  items: OrderItem[];
}

export interface ChatSessionSummary {
  id: string;
  title: string;
  message_count: number;
  created_at: string;
  updated_at: string;
}

export interface StoredChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  provider?: string | null;
  created_at: string;
}

export interface ContextSuggestionDish {
  dish_id: string;
  name: string;
  restaurant_name: string;
  price: number;
  spice_level: number;
  eta_minutes: number | null;
}

export interface ContextSuggestions {
  city: string;
  time_bucket: string;
  weather: {
    temp_c: number | null;
    condition: string;
    source: string;
  };
  reason: string;
  dishes: ContextSuggestionDish[];
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "error";
  text: string;
  provider?: string;
}

export interface ToolTraceItem {
  call_id: string;
  name: string;
  provider?: string;
  arguments: Record<string, unknown>;
  is_error?: boolean;
  result?: unknown;
  status: "running" | "ok" | "error";
}
