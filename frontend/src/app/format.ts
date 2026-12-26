import { DestroyRef, inject } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';

/**
 * Format a decimal string for display without converting it to a float:
 * trims trailing zeros, limits decimals (truncating, never rounding up) and groups thousands
 * Indonesian-style (1.234,56).
 */
export function money(value: string | null | undefined, maxDecimals = 2): string {
  if (value === null || value === undefined || value === '') {
    return '–';
  }
  if (/e/i.test(value)) {
    // The API sends fixed-point strings; this only guards against "0E-10"-style input.
    value = Number(value).toFixed(maxDecimals);
  }
  const negative = value.startsWith('-');
  const [intPart, fracPart = ''] = value.replace('-', '').split('.');
  const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  const frac = fracPart.slice(0, maxDecimals).replace(/0+$/, '');
  return `${negative ? '-' : ''}${grouped}${frac ? ',' + frac : ''}`;
}

/** Price with enough decimals for small coins (e.g. 0,00001234). */
export function price(value: string | null | undefined): string {
  return money(value, 8);
}

export function signed(value: string | null | undefined, maxDecimals = 2): string {
  if (value === null || value === undefined) {
    return '–';
  }
  const text = money(value, maxDecimals);
  return value.startsWith('-') || isZero(value) ? text : `+${text}`;
}

/** Signed percentage, e.g. "+12,5%". The API computes it; this only formats. */
export function pct(value: string | null | undefined): string {
  return value === null || value === undefined ? '–' : `${signed(value, 2)}%`;
}

export function isZero(value: string): boolean {
  return /^-?0*(\.0*)?$/.test(value);
}

export function pnlClass(value: string | null | undefined): string {
  if (!value || isZero(value)) {
    return 'flat';
  }
  return value.startsWith('-') ? 'loss' : 'profit';
}

export function dateTime(value: string | null | undefined): string {
  if (!value) {
    return '–';
  }
  return new Date(value).toLocaleString('id-ID', {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function duration(from: string, to: string | null): string {
  const end = to ? new Date(to).getTime() : Date.now();
  const minutes = Math.max(0, Math.round((end - new Date(from).getTime()) / 60000));
  if (minutes < 60) {
    return `${minutes} mnt`;
  }
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} j ${minutes % 60} mnt` : `${Math.floor(hours / 24)} hari`;
}

export function errorText(error: unknown): string {
  if (error instanceof HttpErrorResponse) {
    if (error.status === 0) {
      return 'API tidak bisa dihubungi. Cek di server: sudo tradepilot status';
    }
    if (error.status === 404 && String(error.error?.detail).includes('tenant')) {
      return 'Tenant ID tidak ditemukan.';
    }
    const detail = error.error?.detail;
    if (Array.isArray(detail)) {
      return detail.map((d) => `${(d.loc ?? []).slice(-1)[0]}: ${d.msg}`).join('; ');
    }
    return typeof detail === 'string' ? detail : `Error ${error.status}`;
  }
  return 'Terjadi kesalahan.';
}

/** Run fn now and every intervalMs until the component is destroyed. */
export function poll(fn: () => void, intervalMs: number): void {
  const destroyRef = inject(DestroyRef);
  fn();
  const handle = setInterval(fn, intervalMs);
  destroyRef.onDestroy(() => clearInterval(handle));
}

export const REJECT_REASONS: Record<string, string> = {
  LIVE_NOT_READY: 'Mode Real belum siap',
  LIVE_MARGIN_CAP: 'Margin di atas batas Real',
  DAILY_LOSS_LIMIT: 'Batas rugi harian Real tercapai',
  MAX_OPEN_POSITIONS: 'Batas posisi Real terbuka',
  DUPLICATE_CONTENT: 'Sinyal duplikat',
  STALE_SIGNAL: 'Sinyal terlalu lama',
  LEVERAGE_EXCEEDED: 'Leverage di atas batas',
  STOP_BEYOND_LIQUIDATION: 'SL melewati harga likuidasi',
  STOP_LOSS_TOO_WIDE: 'SL terlalu jauh',
  STOP_LOSS_WRONG_SIDE: 'SL di sisi yang salah',
  TAKE_PROFIT_WRONG_SIDE: 'TP di sisi yang salah',
  TAKE_PROFIT_ORDER: 'Urutan TP salah',
  SYMBOL_NOT_ALLOWED: 'Simbol tidak diizinkan',
  INSUFFICIENT_MARGIN: 'Margin tidak cukup',
  INSUFFICIENT_BALANCE: 'Saldo tidak cukup',
  POSITION_TOO_SMALL: 'Posisi terlalu kecil',
  NO_SYMBOL: 'Tidak ada simbol',
  MULTIPLE_SYMBOLS: 'Lebih dari satu simbol',
  NO_SIDE: 'Tidak ada LONG/SHORT',
  AMBIGUOUS_SIDE: 'LONG dan SHORT sekaligus',
  NO_ENTRY: 'Tidak ada entry',
  MULTIPLE_ENTRIES: 'Entry lebih dari satu',
  AMBIGUOUS_ENTRY: 'Entry ambigu',
  NO_STOP_LOSS: 'Tidak ada SL',
  AMBIGUOUS_STOP_LOSS: 'SL ambigu',
  NO_TAKE_PROFIT: 'Tidak ada TP',
  AMBIGUOUS_NUMBER: 'Angka ambigu',
  INVALID_NUMBER: 'Angka tidak valid',
  INVALID_LEVERAGE: 'Leverage tidak terbaca',
  AMBIGUOUS_LEVERAGE: 'Leverage ambigu',
  TOO_LONG: 'Pesan terlalu panjang',
  EMPTY: 'Pesan kosong',
};

export function reason(code: string | null | undefined): string {
  if (!code) {
    return '';
  }
  return REJECT_REASONS[code] ?? code;
}

export const CLOSE_REASONS: Record<string, string> = {
  TAKE_PROFIT: 'Take profit',
  STOP_LOSS: 'Stop loss',
  LIQUIDATION: 'Likuidasi',
  BREAKEVEN: 'Breakeven',
  TRAILING_STOP: 'SL naik (untung)',
  MANUAL_CLOSE: 'Ditutup manual',
};

export function closeReason(code: string | null | undefined): string {
  return code ? (CLOSE_REASONS[code] ?? code) : '–';
}

/** R multiple, e.g. "+1,25R". */
export function rMultiple(value: string | null | undefined): string {
  return value === null || value === undefined ? '–' : `${signed(value, 2)}R`;
}

export const STATUS_LABELS: Record<string, string> = {
  RECEIVED: 'Diterima',
  ACCEPTED: 'Lolos validasi',
  REJECTED: 'Ditolak',
  EXECUTED: 'Dieksekusi',
  FAILED: 'Gagal',
};
