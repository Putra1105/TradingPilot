// Shapes of the TradePilot API. Money and prices arrive as decimal strings and stay strings:
// the dashboard only displays them, it never calculates with them.

export type Decimal = string;

export interface ComponentStatus {
  last_seen: string | null;
  online: boolean;
}

export interface Summary {
  paper_trading_enabled: boolean;
  live_trading_enabled: boolean;
  starting_balance: Decimal;
  realized_pnl: Decimal;
  realized_pnl_pct: Decimal | null;
  balance: Decimal;
  unrealized_pnl: Decimal;
  unrealized_pnl_pct: Decimal | null;
  equity: Decimal;
  equity_change_pct: Decimal | null;
  margin_in_use: Decimal;
  available_margin: Decimal;
  open_positions: number;
  closed_positions: number;
  wins: number;
  losses: number;
  win_rate_pct: Decimal | null;
  signals_24h: Record<string, number>;
  rejections_24h: Record<string, number>;
  components: Record<string, ComponentStatus>;
}

export interface TradeEvent {
  id: string;
  entity_type: string;
  entity_id: string;
  from_state: string | null;
  to_state: string;
  payload: Record<string, unknown> | null;
  created_at: string;
}

export interface Position {
  id: string;
  signal_id: string;
  symbol: string;
  side: 'LONG' | 'SHORT';
  entry_price: Decimal;
  quantity: Decimal;
  remaining_quantity: Decimal;
  leverage: number;
  stop_loss: Decimal;
  take_profits: Decimal[];
  take_profits_hit: number;
  status: 'OPEN' | 'CLOSED';
  close_reason: string | null;
  realized_pnl: Decimal;
  realized_pnl_pct: Decimal | null;
  unrealized_pnl: Decimal | null;
  unrealized_pnl_pct: Decimal | null;
  margin: Decimal;
  last_mark_price: Decimal | null;
  last_mark_at: string | null;
  opened_at: string;
  closed_at: string | null;
}

export interface PositionDetail extends Position {
  events: TradeEvent[];
}

export interface Signal {
  id: string;
  source_id: string;
  external_message_id: string;
  status: string;
  reject_code: string | null;
  reject_detail: string | null;
  symbol: string | null;
  side: string | null;
  entry_low: Decimal | null;
  entry_high: Decimal | null;
  stop_loss: Decimal | null;
  take_profits: Decimal[] | null;
  leverage: number | null;
  received_at: string;
  created_at: string;
}

export interface Order {
  id: string;
  status: string;
  quantity: Decimal;
  avg_fill_price: Decimal | null;
  leverage: number;
}

export interface SignalDetail extends Signal {
  raw_text: string;
  order: Order | null;
  events: TradeEvent[];
}

export interface TradingSettings {
  paper_starting_balance: Decimal;
  risk_per_trade_pct: Decimal;
  max_leverage: number;
  default_leverage: number;
  max_stop_loss_distance_pct: Decimal;
  max_signal_age_seconds: number;
  allowed_symbols: string[];
  paper_trading_enabled: boolean;
  live_trading_enabled: boolean;
  updated_at: string;
}

export type SettingsUpdate = Partial<
  Pick<
    TradingSettings,
    | 'paper_starting_balance'
    | 'risk_per_trade_pct'
    | 'max_leverage'
    | 'default_leverage'
    | 'max_stop_loss_distance_pct'
    | 'max_signal_age_seconds'
    | 'allowed_symbols'
  >
>;

export interface Source {
  id: string;
  kind: string;
  external_chat_id: string;
  name: string;
  enabled: boolean;
  created_at: string;
}

export interface CandidateChat {
  chat_id: string;
  title: string | null;
  last_seen: string;
}
