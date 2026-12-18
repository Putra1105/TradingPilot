import { Component, computed, inject, signal } from '@angular/core';

import { Api } from '../api';
import {
  closeReason,
  dateTime,
  duration,
  errorText,
  pct,
  pnlClass,
  poll,
  price,
  rMultiple,
  signed,
} from '../format';
import { Position, Source } from '../models';
import { PositionDetailView } from './position-detail';

@Component({
  selector: 'app-history',
  imports: [PositionDetailView],
  styles: `
    .group-select { width: auto; min-width: 180px; }
    .group { max-width: 180px; overflow: hidden; text-overflow: ellipsis; }
  `,
  template: `
    <div class="page-head">
      <div>
        <h1>Riwayat Trade</h1>
        <div class="muted">
          Posisi paper yang sudah ditutup. ROE = PnL ÷ margin awal · R = PnL ÷ risiko awal
          (+1R = untung sebesar risiko, −1R = kena SL penuh).
        </div>
      </div>
      <div class="tabs">
        <select class="group-select" [value]="group()" (change)="setGroup($any($event.target).value)">
          <option value="">Semua grup</option>
          @for (s of sources(); track s.id) {
            <option [value]="s.id">{{ s.name }}</option>
          }
        </select>
        @for (f of filters; track f.value) {
          <button type="button" [class.active]="filter() === f.value" (click)="filter.set(f.value)">
            {{ f.label }}
          </button>
        }
      </div>
    </div>

    @if (error()) {
      <div class="notice error">{{ error() }}</div>
    }

    <div class="card">
      @if (shown().length) {
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ditutup</th><th>Simbol</th><th>Grup</th><th>Arah</th><th class="num">PnL</th>
                <th class="num">ROE</th><th class="num">R</th><th>Alasan tutup</th><th class="num">Entry</th>
                <th class="num">Ukuran</th><th>Target kena</th><th>Durasi</th>
              </tr>
            </thead>
            <tbody>
              @for (p of shown(); track p.id) {
                <tr class="clickable" [class.selected]="selected() === p.id" (click)="toggle(p.id)">
                  <td>{{ dateTime(p.closed_at) }}</td>
                  <td><strong>{{ p.symbol }}</strong> <span class="muted small">{{ p.leverage }}x</span>@if (p.is_live) { <span class="badge bad" title="Posisi uang asli (mode Real)">REAL</span> }</td>
                  <td class="small group">{{ p.source_name ?? '–' }}</td>
                  <td><span class="badge" [class.long]="p.side === 'LONG'" [class.short]="p.side === 'SHORT'">{{ p.side }}</span></td>
                  <td class="num" [class]="pnlClass(p.realized_pnl)"><strong>{{ signed(p.realized_pnl) }}</strong></td>
                  <td class="num" [class]="pnlClass(p.realized_pnl_pct)">{{ pct(p.realized_pnl_pct) }}</td>
                  <td class="num" [class]="pnlClass(p.r_multiple)">{{ rMultiple(p.r_multiple) }}</td>
                  <td><span class="badge" [class]="p.close_reason ?? ''">{{ closeReason(p.close_reason) }}</span></td>
                  <td class="num">{{ price(p.entry_price) }}</td>
                  <td class="num">{{ price(p.quantity) }}</td>
                  <td>{{ p.take_profits_hit }}/{{ p.take_profits.length }}</td>
                  <td>{{ duration(p.opened_at, p.closed_at) }}</td>
                </tr>
                @if (selected() === p.id) {
                  <tr>
                    <td colspan="12"><app-position-detail [positionId]="p.id" /></td>
                  </tr>
                }
              }
            </tbody>
          </table>
        </div>
      } @else if (loaded()) {
        <div class="empty">Belum ada trade yang selesai.</div>
      } @else {
        <div class="empty">Memuat…</div>
      }
    </div>
  `,
})
export class History {
  private readonly api = inject(Api);
  protected readonly positions = signal<Position[]>([]);
  protected readonly loaded = signal(false);
  protected readonly error = signal('');
  protected readonly selected = signal<string | null>(null);
  protected readonly filter = signal<'ALL' | 'WIN' | 'LOSS'>('ALL');
  protected readonly filters = [
    { value: 'ALL' as const, label: 'Semua' },
    { value: 'WIN' as const, label: 'Profit' },
    { value: 'LOSS' as const, label: 'Rugi' },
  ];

  protected readonly shown = computed(() => {
    const f = this.filter();
    return this.positions().filter((p) => {
      if (f === 'ALL') {
        return true;
      }
      return pnlClass(p.realized_pnl) === (f === 'WIN' ? 'profit' : 'loss');
    });
  });

  protected readonly price = price;
  protected readonly signed = signed;
  protected readonly rMultiple = rMultiple;
  protected readonly closeReason = closeReason;
  protected readonly sources = signal<Source[]>([]);
  protected readonly group = signal('');
  protected readonly pct = pct;
  protected readonly pnlClass = pnlClass;
  protected readonly dateTime = dateTime;
  protected readonly duration = duration;

  constructor() {
    poll(() => this.load(), 10000);
  }

  protected toggle(id: string): void {
    this.selected.update((current) => (current === id ? null : id));
  }

  protected setGroup(id: string): void {
    this.group.set(id);
    this.load();
  }

  private load(): void {
    this.api.sources().subscribe({ next: (s) => this.sources.set(s) });
    this.api.positions('CLOSED', 500, this.group() || undefined).subscribe({
      next: (p) => {
        this.positions.set(p);
        this.loaded.set(true);
        this.error.set('');
      },
      error: (e) => this.error.set(errorText(e)),
    });
  }
}
