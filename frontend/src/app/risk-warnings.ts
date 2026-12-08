// Checks for the risk settings form. Errors are values the server will refuse (technical
// limits). Warnings are values that are allowed but risky: the trader decides, the dashboard
// only makes the consequence visible. Numbers here are for explanatory text only.

export interface RiskFormValues {
  max_leverage: number;
  default_leverage: number;
  risk_per_trade_pct: string;
  max_stop_loss_distance_pct: string;
  max_signal_age_seconds: number;
  paper_starting_balance: string;
}

export type FieldName = keyof RiskFormValues;

export interface Warning {
  field: FieldName;
  text: string;
}

const DECIMAL = /^\d+(\.\d+)?$/;
// Same allowance the server subtracts when estimating the liquidation distance.
const MAINTENANCE_MARGIN_PCT = 0.5;

/** Thresholds above which a warning is shown. Change freely: they never block saving. */
export const WARN_ABOVE = {
  riskPct: 5,
  leverage: 50,
  defaultLeverage: 20,
  stopDistancePct: 25,
  signalAgeSeconds: 900,
};

function decimal(value: string): number | null {
  const text = String(value ?? '').trim();
  return DECIMAL.test(text) ? Number(text) : null;
}

function whole(value: number): boolean {
  return Number.isInteger(Number(value));
}

function fmt(n: number, digits = 1): string {
  return n.toLocaleString('id-ID', { maximumFractionDigits: digits });
}

export function liquidationPct(leverage: number): number {
  return 100 / leverage - MAINTENANCE_MARGIN_PCT;
}

/** Inputs may deliver numbers as strings; compare them as numbers. */
function normalized(v: RiskFormValues): RiskFormValues {
  return {
    ...v,
    max_leverage: Number(v.max_leverage),
    default_leverage: Number(v.default_leverage),
    max_signal_age_seconds: Number(v.max_signal_age_seconds),
  };
}

export function fieldErrors(raw: RiskFormValues): Partial<Record<FieldName, string>> {
  const v = normalized(raw);
  const errors: Partial<Record<FieldName, string>> = {};
  const risk = decimal(v.risk_per_trade_pct);
  const stop = decimal(v.max_stop_loss_distance_pct);
  const balance = decimal(v.paper_starting_balance);

  for (const field of ['max_leverage', 'default_leverage'] as const) {
    const lev = Number(v[field]);
    if (!whole(lev) || lev < 1 || lev > 125) {
      errors[field] = 'Harus bilangan bulat 1–125 (batas Binance).';
    }
  }
  if (!errors.max_leverage && !errors.default_leverage && v.default_leverage > v.max_leverage) {
    errors.default_leverage = 'Tidak boleh lebih besar dari max leverage.';
  }
  if (risk === null) {
    errors.risk_per_trade_pct = 'Isi angka, desimal pakai titik (contoh 0.5).';
  } else if (risk <= 0 || risk > 100) {
    errors.risk_per_trade_pct = 'Harus di atas 0 dan paling besar 100.';
  }
  if (stop === null) {
    errors.max_stop_loss_distance_pct = 'Isi angka, desimal pakai titik (contoh 2.5).';
  } else if (stop <= 0 || stop >= 100) {
    errors.max_stop_loss_distance_pct = 'Harus di atas 0 dan di bawah 100.';
  }
  const age = Number(v.max_signal_age_seconds);
  if (!whole(age) || age < 10 || age > 86400) {
    errors.max_signal_age_seconds = 'Harus bilangan bulat 10–86.400 detik.';
  }
  if (balance === null || balance <= 0) {
    errors.paper_starting_balance = 'Isi angka di atas 0, desimal pakai titik.';
  }
  return errors;
}

export function riskWarnings(raw: RiskFormValues): Warning[] {
  const v = normalized(raw);
  const errors = fieldErrors(v);
  const warnings: Warning[] = [];
  const risk = decimal(v.risk_per_trade_pct);
  const stop = decimal(v.max_stop_loss_distance_pct);

  if (!errors.risk_per_trade_pct && risk !== null && risk > WARN_ABOVE.riskPct) {
    const afterFive = 100 * (1 - Math.pow(1 - risk / 100, 5));
    warnings.push({
      field: 'risk_per_trade_pct',
      text:
        `Risiko ${fmt(risk)}% per trade: satu SL memakan ${fmt(risk)}% saldo, dan 5 SL ` +
        `beruntun menghabiskan ±${fmt(afterFive)}% saldo.`,
    });
  }
  if (!errors.max_leverage && v.max_leverage > WARN_ABOVE.leverage) {
    warnings.push({
      field: 'max_leverage',
      text:
        `Leverage hingga ${v.max_leverage}x: posisi terlikuidasi bila harga bergerak ` +
        `±${fmt(liquidationPct(v.max_leverage), 2)}% melawan Anda. Sinyal dengan SL lebih jauh ` +
        `dari itu tetap ditolak otomatis.`,
    });
  }
  if (!errors.default_leverage && v.default_leverage > WARN_ABOVE.defaultLeverage) {
    warnings.push({
      field: 'default_leverage',
      text:
        `Leverage default ${v.default_leverage}x dipakai untuk sinyal yang tidak menyebut ` +
        `leverage; likuidasi ±${fmt(liquidationPct(v.default_leverage), 2)}% dari entry.`,
    });
  }
  if (!errors.max_stop_loss_distance_pct && stop !== null && stop > WARN_ABOVE.stopDistancePct) {
    warnings.push({
      field: 'max_stop_loss_distance_pct',
      text:
        `SL boleh sampai ${fmt(stop)}% dari entry. Ukuran posisi mengecil agar risiko tetap ` +
        `sesuai, tapi pergerakan sejauh itu jarang terjadi dalam satu trade.`,
    });
  }
  if (!errors.max_signal_age_seconds && v.max_signal_age_seconds > WARN_ABOVE.signalAgeSeconds) {
    warnings.push({
      field: 'max_signal_age_seconds',
      text:
        `Sinyal berumur hingga ${fmt(v.max_signal_age_seconds / 60, 0)} menit masih ` +
        `dieksekusi; harga pasar bisa sudah jauh dari entry.`,
    });
  }
  return warnings;
}
