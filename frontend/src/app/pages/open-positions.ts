import { Component, inject, signal } from '@angular/core';

import { Api } from '../api';
import { dateTime, duration, errorText, money, pct, pnlClass, poll, price, signed } from '../format';
import { Position } from '../models';
import { PositionDetailView } from './position-detail';

@Component({
  selector: 'app-open-positions',
  imports: [PositionDetailView],
  template: `
    <div class="page-head">
      <div>
        <h1>Posisi Berjalan</h1>
        <div class="muted">
          Harga mark Binance Futures · diperbarui tiap 3 detik. TP menutup bagian yang sama besar,
          SL menutup sisanya. PnL % = ROE (PnL ÷ margin), seperti di Binance.
        </div>
      </div>
    </div>

    @if (error()) {
      <div class="notice error">{{ error() }}</div>
    }

    <div class="card">
      @if (positions().length) {
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Simbol</th><th>Grup</th><th>Arah</th><th class="num">PnL berjalan</th>
                <th class="num">PnL terealisasi</th><th class="num">Entry</th>
                <th class="num">Harga mark</th><th class="num">SL</th><th class="num">Likuidasi</th><th>Target</th>
                <th class="num">Sisa ukuran</th><th class="num">Margin</th><th>Durasi</th>
              </tr>
            </thead>
            <tbody>
              @for (p of positions(); track p.id) {
                <tr class="clickable" [class.selected]="selected() === p.id" (click)="toggle(p.id)">
                  <td><strong>{{ p.symbol }}</strong> <span class="muted small">{{ p.leverage }}x</span>@if (p.is_live) { <span class="badge bad" title="Posisi uang asli (mode Real)">REAL</span> }</td>
                  <td class="small group">{{ p.source_name ?? '–' }}</td>
                  <td><span class="badge" [class.long]="p.side === 'LONG'" [class.short]="p.side === 'SHORT'">{{ p.side }}</span></td>
                  <td class="num" [class]="pnlClass(p.unrealized_pnl)">
                    <strong>{{ signed(p.unrealized_pnl) }}</strong>
                    <div class="small">{{ pct(p.unrealized_pnl_pct) }}</div>
                  </td>
                  <td class="num" [class]="pnlClass(p.realized_pnl)">
                    {{ signed(p.realized_pnl) }}
                    <div class="small">{{ pct(p.realized_pnl_pct) }}</div>
                  </td>
                  <td class="num">{{ price(p.entry_price) }}</td>
                  <td class="num">{{ price(p.last_mark_price) }}</td>
                  <td class="num">{{ price(p.stop_loss) }}@if (p.stop_loss_is_default) { <span class="badge" title="Sinyal tidak memberi SL; dipasang dari pengaturan SL default">SL default</span> }</td>
                  <td class="num muted">{{ price(p.liquidation_price) }}</td>
                  <td>
                    <span class="progress" [title]="p.take_profits_hit + ' dari ' + p.take_profits.length + ' target kena'">
                      @for (tp of p.take_profits; track $index) {
                        <span [class.hit]="$index < p.take_profits_hit"></span>
                      }
                    </span>
                    <span class="small muted"> {{ p.take_profits_hit }}/{{ p.take_profits.length }}</span>
                  </td>
                  <td class="num">{{ price(p.remaining_quantity) }}</td>
                  <td class="num">{{ money(p.margin) }}</td>
                  <td [title]="dateTime(p.opened_at)">{{ duration(p.opened_at, null) }}</td>
                </tr>
                @if (selected() === p.id) {
                  <tr>
                    <td colspan="13"><app-position-detail [positionId]="p.id" /></td>
                  </tr>
                }
              }
            </tbody>
          </table>
        </div>
      } @else if (loaded()) {
        <div class="empty">Tidak ada posisi terbuka. Posisi muncul di sini begitu sinyal dieksekusi.</div>
      } @else {
        <div class="empty">Memuat…</div>
      }
    </div>
  `,
})
export class OpenPositions {
  private readonly api = inject(Api);
  protected readonly positions = signal<Position[]>([]);
  protected readonly loaded = signal(false);
  protected readonly error = signal('');
  protected readonly selected = signal<string | null>(null);

  protected readonly money = money;
  protected readonly price = price;
  protected readonly signed = signed;
  protected readonly pct = pct;
  protected readonly pnlClass = pnlClass;
  protected readonly dateTime = dateTime;
  protected readonly duration = duration;

  constructor() {
    poll(() => this.load(), 3000);
  }

  protected toggle(id: string): void {
    this.selected.update((current) => (current === id ? null : id));
  }

  private load(): void {
    this.api.positions('OPEN').subscribe({
      next: (p) => {
        this.positions.set(p);
        this.loaded.set(true);
        this.error.set('');
      },
      error: (e) => this.error.set(errorText(e)),
    });
  }
}
