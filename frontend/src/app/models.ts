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
  execution_mode: ExecutionMode;
  live_open_positions: number;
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
  source_id: string | null;
  source_name: string | null;
  symbol: string;
  side: 'LONG' | 'SHORT';
  entry_price: Decimal;
  quantity: Decimal;
  remaining_quantity: Decimal;
  leverage: number;
  stop_loss: Decimal;
  initial_stop_loss: Decimal | null;
  step_stop_after_tp: boolean;
  is_live: boolean;
  stop_loss_is_default: boolean;
  take_profits: Decimal[];
  take_profits_hit: number;
  status: 'OPEN' | 'CLOSED';
  close_reason: string | null;
  realized_pnl: Decimal;
  realized_pnl_pct: Decimal | null;
  unrealized_pnl: Decimal | null;
  unrealized_pnl_pct: Decimal | null;
  margin: Decimal;
  liquidation_price: Decimal;
  initial_risk: Decimal;
  r_multiple: Decimal | null;
  last_mark_price: Decimal | null;
  last_mark_at: string | null;
  opened_at: string;
  closed_at: string | null;
}

export interface WaitingEntry {
  id: string;
  source_name: string | null;
  symbol: string;
  side: 'LONG' | 'SHORT';
  leverage: number;
  is_live: boolean;
  entry_low: Decimal | null;
  entry_high: Decimal | null;
  price: Decimal | null;
  stop_loss: Decimal;
  take_profits: Decimal[];
  created_at: string;
  expires_at: string;
}

export interface PositionDetail extends Position {
  events: TradeEvent[];
}

export interface Signal {
  id: string;
  source_id: string;
  source_name: string | null;
  external_message_id: string;
  status: string;
  reject_code: string | null;
  reject_detail: string | null;
  symbol: string | null;
  side: string | null;
  entry_low: Decimal | null;
  entry_high: Decimal | null;
  stop_loss: Decimal | null;
  stop_loss_is_default: boolean;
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
  enforce_risk_limits: boolean;
  position_sizing: 'RISK' | 'FIXED_MARGIN';
  fixed_margin_usdt: Decimal;
  default_stop_loss_enabled: boolean;
  default_stop_loss_pct: Decimal;
  step_stop_after_tp: boolean;
  live_max_margin_usdt: Decimal;
  live_daily_loss_limit_usdt: Decimal;
  live_max_open_positions: number;
  execution_mode: ExecutionMode;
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
    | 'enforce_risk_limits'
    | 'position_sizing'
    | 'fixed_margin_usdt'
    | 'default_stop_loss_enabled'
    | 'default_stop_loss_pct'
    | 'step_stop_after_tp'
    | 'live_max_margin_usdt'
    | 'live_daily_loss_limit_usdt'
    | 'live_max_open_positions'
  >
>;

export interface SourcePerformance {
  source_id: string;
  name: string;
  external_chat_id: string;
  enabled: boolean;
  messages: number;
  non_signals: number;
  signals: number;
  executed: number;
  waiting_entries: number;
  unfilled_entries: number;
  invalid_signals: number;
  blocked_by_limits: number;
  invalid_pct: Decimal | null;
  rejection_reasons: Record<string, number>;
  open_positions: number;
  closed_trades: number;
  wins: number;
  losses: number;
  win_rate_pct: Decimal | null;
  take_profit_closes: number;
  stop_loss_closes: number;
  breakeven_closes: number;
  trailing_stop_closes: number;
  liquidations: number;
  realized_pnl: Decimal;
  unrealized_pnl: Decimal;
  avg_roe_pct: Decimal | null;
  avg_r: Decimal | null;
  total_r: Decimal | null;
}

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

export interface BinanceStatus {
  connected: boolean;
  api_key_hint: string | null;
  permissions: {
    reading: boolean;
    futures: boolean;
    spot_trading: boolean;
    withdrawals: boolean;
    ip_restricted: boolean;
  } | null;
  verified_at: string | null;
  warnings: string[];
  live_trading_enabled: boolean;
}

export interface BinanceAccount {
  wallet_balance: Decimal;
  unrealized_pnl: Decimal;
  margin_balance: Decimal;
  available_balance: Decimal;
  assets: {
    asset: string;
    wallet_balance: Decimal;
    unrealized_pnl: Decimal;
    margin_balance: Decimal;
    available_balance: Decimal;
  }[];
  positions: {
    symbol: string;
    side: string;
    quantity: Decimal;
    entry_price: Decimal;
    mark_price: Decimal;
    unrealized_pnl: Decimal;
    leverage: number;
    liquidation_price: Decimal;
    margin_type: string;
  }[];
  fetched_at: string;
}

export type ListenerState = 'waiting_login' | 'connecting' | 'listening' | 'session_invalid' | 'error';

export interface TelegramStatus {
  available: boolean;
  configured: boolean;
  api_id: number | null;
  logged_in: boolean;
  display_name: string | null;
  username: string | null;
  user_id: string | null;
  phone_hint: string | null;
  logged_in_at: string | null;
  pending_step: 'code' | 'password' | null;
  pending_phone_hint: string | null;
  pending_code_type: string | null;
  listener: {
    online: boolean;
    last_seen: string | null;
    state: ListenerState | null;
    detail: string | null;
    source: 'web' | 'file' | null;
    user: string | null;
  };
}

export type ExecutionMode = 'PAPER' | 'TESTNET' | 'REAL';

export interface ModeInfo {
  mode: ExecutionMode;
  testnet_available: boolean;
  live_allowed_on_server: boolean;
  password_set: boolean;
  live_ready: boolean;
  live_problems: string[];
  live_warnings: string[];
  live_open_positions: number;
  emergency_pending: boolean;
  confirm_word: string;
}

export interface AuthStatus {
  password_set: boolean;
  logged_in: boolean;
}
