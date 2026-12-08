import { Component, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { Api } from '../api';
import { dateTime, errorText, money, pct, pnlClass, poll, price, reason, signed } from '../format';
import { Position, Summary } from '../models';

@Component({
  selector: 'app-overview',
  imports: [RouterLink],
  template: `
    <div class="page-head">
      <div>
        <h1>Ringkasan</h1>
        <div class="muted">Akun paper trading · diperbarui tiap 5 detik</div>
      </div>
    </div>

    @if (error()) {
      <div class="notice error">{{ error() }}</div>
    }

    @if (summary(); as s) {
      @if (s.live_trading_enabled || !s.paper_trading_enabled) {
        <div class="notice error">Mode trading tidak aman: periksa konfigurasi server.</div>
      }

      <div class="grid stats">
        <div class="card stat">
          <div class="label">Equity</div>
          <div class="value">{{ money(s.equity) }} <span class="small muted">USDT</span></div>
          <div class="sub">
            <span [class]="pnlClass(s.equity_change_pct)">{{ pct(s.equity_change_pct) }}</span>
            dari saldo awal
          </div>
        </div>
        <div class="card stat">
          <div class="label">Saldo paper</div>
          <div class="value">{{ money(s.balance) }}</div>
          <div class="sub">Awal {{ money(s.starting_balance) }}</div>
        </div>
        <div class="card stat">
          <div class="label">PnL terealisasi</div>
          <div class="value" [class]="pnlClass(s.realized_pnl)">
            {{ signed(s.realized_pnl) }}
            <span class="pct">{{ pct(s.realized_pnl_pct) }}</span>
          </div>
          <div class="sub">{{ s.closed_positions }} trade selesai · % dari saldo awal</div>
        </div>
        <div class="card stat">
          <div class="label">PnL berjalan</div>
          <div class="value" [class]="pnlClass(s.unrealized_pnl)">
            {{ signed(s.unrealized_pnl) }}
            <span class="pct">{{ pct(s.unrealized_pnl_pct) }}</span>
          </div>
          <div class="sub">{{ s.open_positions }} posisi terbuka · % dari saldo</div>
        </div>
        <div class="card stat">
          <div class="label">Win rate</div>
          <div class="value">{{ s.win_rate_pct === null ? '–' : money(s.win_rate_pct, 1) + '%' }}</div>
          <div class="sub">{{ s.wins }} menang · {{ s.losses }} kalah</div>
        </div>
        <div class="card stat">
          <div class="label">Margin terpakai</div>
          <div class="value">{{ money(s.margin_in_use) }}</div>
          <div class="sub">Sisa {{ money(s.available_margin) }}</div>
        </div>
      </div>

      <div class="grid two">
        <div class="card">
          <h2>Status sistem</h2>
          <ul class="status-list">
            <li><span class="dot on"></span>Mode: <strong>PAPER TRADING</strong> (live terkunci)</li>
            @for (c of components(s); track c.key) {
              <li>
                <span class="dot" [class.on]="c.online" [class.off]="!c.online"></span>
                {{ c.label }}: {{ c.online ? 'aktif' : 'tidak aktif' }}
                <span class="muted small">· terakhir {{ dateTime(c.lastSeen) }}</span>
              </li>
            }
          </ul>
        </div>
        <div class="card">
          <h2>Sinyal 24 jam terakhir</h2>
          @if (signalCounts(s).length) {
            <div class="chips">
              @for (c of signalCounts(s); track c.status) {
                <span class="badge" [class]="c.status">{{ c.label }}: {{ c.count }}</span>
              }
            </div>
            @if (rejections(s).length) {
              <h3>Alasan penolakan</h3>
              <ul class="plain">
                @for (r of rejections(s); track r.code) {
                  <li>{{ reason(r.code) }} <span class="muted">× {{ r.count }}</span></li>
                }
              </ul>
            }
          } @else {
            <p class="muted">Belum ada sinyal dalam 24 jam terakhir.</p>
          }
        </div>
      </div>

      <div class="card section">
        <div class="section-head">
          <h2>Posisi berjalan</h2>
          <a routerLink="/posisi">Lihat semua →</a>
        </div>
        @if (positions().length) {
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Simbol</th><th>Arah</th><th class="num">Entry</th><th class="num">Harga</th>
                  <th class="num">PnL berjalan</th><th>Dibuka</th>
                </tr>
              </thead>
              <tbody>
                @for (p of positions().slice(0, 5); track p.id) {
                  <tr>
                    <td><strong>{{ p.symbol }}</strong> <span class="muted small">{{ p.leverage }}x</span></td>
                    <td><span class="badge" [class.long]="p.side === 'LONG'" [class.short]="p.side === 'SHORT'">{{ p.side }}</span></td>
                    <td class="num">{{ price(p.entry_price) }}</td>
                    <td class="num">{{ price(p.last_mark_price) }}</td>
                    <td class="num" [class]="pnlClass(p.unrealized_pnl)">
                      {{ signed(p.unrealized_pnl) }} <span class="small">({{ pct(p.unrealized_pnl_pct) }})</span>
                    </td>
                    <td>{{ dateTime(p.opened_at) }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else {
          <div class="empty">Tidak ada posisi terbuka.</div>
        }
      </div>
    } @else if (!error()) {
      <div class="empty">Memuat…</div>
    }
  `,
  styles: `
    .pct { font-size: 14px; font-weight: 600; margin-left: 4px; }
    .two { grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); margin-bottom: 18px; }
    .status-list, .plain { list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }
    .chips { display: flex; gap: 6px; flex-wrap: wrap; }
    h3 { font-size: 13px; margin: 16px 0 8px; color: var(--text-dim); }
    .section-head { display: flex; justify-content: space-between; align-items: baseline; }
    .section-head a { color: var(--accent); text-decoration: none; font-size: 13px; }
  `,
})
export class Overview {
  private readonly api = inject(Api);
  protected readonly summary = signal<Summary | null>(null);
  protected readonly positions = signal<Position[]>([]);
  protected readonly error = signal('');

  protected readonly money = money;
  protected readonly signed = signed;
  protected readonly pct = pct;
  protected readonly price = price;
  protected readonly pnlClass = pnlClass;
  protected readonly dateTime = dateTime;
  protected readonly reason = reason;

  constructor() {
    poll(() => this.load(), 5000);
  }

  private load(): void {
    this.api.summary().subscribe({
      next: (s) => {
        this.summary.set(s);
        this.error.set('');
      },
      error: (e) => this.error.set(errorText(e)),
    });
    this.api.positions('OPEN').subscribe({ next: (p) => this.positions.set(p) });
  }

  protected components(s: Summary) {
    const labels: Record<string, string> = {
      telegram_listener: 'Listener Telegram',
      position_monitor: 'Pemantau posisi (harga Binance)',
    };
    return Object.entries(s.components).map(([key, c]) => ({
      key,
      label: labels[key] ?? key,
      online: c.online,
      lastSeen: c.last_seen,
    }));
  }

  protected signalCounts(s: Summary) {
    const labels: Record<string, string> = {
      EXECUTED: 'Dieksekusi',
      REJECTED: 'Ditolak',
      ACCEPTED: 'Lolos validasi',
      FAILED: 'Gagal',
      RECEIVED: 'Diterima',
    };
    return Object.entries(s.signals_24h).map(([status, count]) => ({
      status,
      count,
      label: labels[status] ?? status,
    }));
  }

  protected rejections(s: Summary) {
    return Object.entries(s.rejections_24h)
      .map(([code, count]) => ({ code, count }))
      .sort((a, b) => b.count - a.count);
  }
}
