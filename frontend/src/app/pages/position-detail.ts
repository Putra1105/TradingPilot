import { Component, effect, inject, input, signal } from '@angular/core';

import { Api } from '../api';
import { dateTime, errorText, money, pnlClass, price, signed } from '../format';
import { PositionDetail, TradeEvent } from '../models';

/** Audit trail of one position: opened, each take-profit, stop loss / close. */
@Component({
  selector: 'app-position-detail',
  template: `
    @if (error()) {
      <p class="error">{{ error() }}</p>
    }
    @if (detail(); as d) {
      <div class="detail">
        <div>
          <h3>Target</h3>
          <ol class="targets">
            @for (tp of d.take_profits; track $index) {
              <li [class.hit]="$index < d.take_profits_hit">
                TP{{ $index + 1 }}: {{ price(tp) }} @if ($index < d.take_profits_hit) { ✓ }
              </li>
            }
          </ol>
          <p class="muted small">SL {{ price(d.stop_loss) }}{{ d.initial_stop_loss && d.initial_stop_loss !== d.stop_loss ? ' (awal ' + price(d.initial_stop_loss) + ', digeser ke entry)' : '' }}{{ d.stop_loss_is_default ? ' (SL default — sinyal tanpa SL)' : '' }} · ukuran awal {{ price(d.quantity) }}</p>
        </div>
        <div>
          <h3>Jejak audit</h3>
          <ul class="timeline">
            @for (e of d.events; track e.id) {
              <li>
                <strong>{{ eventLabel(e) }}</strong>
                <span class="muted small"> · {{ dateTime(e.created_at) }}</span>
                @if (e.payload?.['pnl']; as pnl) {
                  <div class="small">
                    {{ price(asText(e.payload?.['quantity'])) }} @ {{ price(asText(e.payload?.['price'])) }} ·
                    <span [class]="pnlClass(asText(pnl))">PnL {{ signed(asText(pnl)) }}</span>
                  </div>
                }
              </li>
            }
          </ul>
        </div>
      </div>
    } @else if (!error()) {
      <p class="muted">Memuat…</p>
    }
  `,
  styles: `
    .detail { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 24px; padding: 6px 4px; white-space: normal; }
    h3 { font-size: 13px; margin: 0 0 8px; color: var(--text-dim); }
    .targets { margin: 0 0 8px; padding-left: 18px; }
    .targets li.hit { color: var(--profit); }
  `,
})
export class PositionDetailView {
  private readonly api = inject(Api);
  readonly positionId = input.required<string>();
  protected readonly detail = signal<PositionDetail | null>(null);
  protected readonly error = signal('');

  protected readonly money = money;
  protected readonly price = price;
  protected readonly signed = signed;
  protected readonly pnlClass = pnlClass;
  protected readonly dateTime = dateTime;

  constructor() {
    effect(() => {
      const id = this.positionId();
      this.api.position(id).subscribe({
        next: (d) => this.detail.set(d),
        error: (e) => this.error.set(errorText(e)),
      });
    });
  }

  protected asText(value: unknown): string {
    return value === null || value === undefined ? '' : String(value);
  }

  protected eventLabel(e: TradeEvent): string {
    const reasonCode = e.payload?.['reason'];
    if (e.from_state === null) {
      return 'Posisi dibuka';
    }
    if (reasonCode === 'STOP_LOSS') {
      return 'Stop loss kena';
    }
    if (reasonCode === 'BREAKEVEN') {
      return 'Kena SL di entry (breakeven) · posisi ditutup';
    }
    if (reasonCode === 'TRAILING_STOP') {
      return 'Kena SL yang sudah naik (untung) · posisi ditutup';
    }
    if (reasonCode === 'STOP_MOVED') {
      return `SL digeser ${this.price(this.asText(e.payload?.['from_stop']))} → ${this.price(this.asText(e.payload?.['to_stop']))}`;
    }
    if (reasonCode === 'TAKE_PROFIT') {
      const target = e.payload?.['target'];
      return e.to_state === 'CLOSED' ? `TP${target} kena · posisi ditutup` : `TP${target} kena`;
    }
    return `${e.from_state} → ${e.to_state}`;
  }
}
