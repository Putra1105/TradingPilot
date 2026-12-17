import { Component, inject, signal } from '@angular/core';

import { Api } from '../api';
import { STATUS_LABELS, dateTime, errorText, poll, price, reason } from '../format';
import { Signal, SignalDetail, TradeEvent } from '../models';

@Component({
  selector: 'app-signals',
  template: `
    <div class="page-head">
      <div>
        <h1>Sinyal</h1>
        <div class="muted">Semua pesan dari grup tepercaya, termasuk yang ditolak beserta alasannya.</div>
      </div>
      <div class="tabs">
        @for (f of filters; track f.value) {
          <button type="button" [class.active]="status() === f.value" (click)="setStatus(f.value)">
            {{ f.label }}
          </button>
        }
      </div>
    </div>

    @if (error()) {
      <div class="notice error">{{ error() }}</div>
    }

    <div class="layout">
      <div class="card">
        @if (signals().length) {
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Waktu</th><th>Grup</th><th>Simbol</th><th>Arah</th><th class="num">Entry</th>
                  <th class="num">SL</th><th class="num">Lev</th><th>Status</th><th>Alasan</th>
                </tr>
              </thead>
              <tbody>
                @for (s of signals(); track s.id) {
                  <tr class="clickable" [class.selected]="detail()?.id === s.id" (click)="open(s)">
                    <td>{{ dateTime(s.received_at) }}</td>
                    <td class="small group">{{ s.source_name ?? '–' }}</td>
                    <td><strong>{{ s.symbol ?? '–' }}</strong></td>
                    <td>
                      @if (s.side) {
                        <span class="badge" [class.long]="s.side === 'LONG'" [class.short]="s.side === 'SHORT'">{{ s.side }}</span>
                      }
                    </td>
                    <td class="num">{{ entry(s) }}</td>
                    <td class="num">{{ price(s.stop_loss) }}@if (s.stop_loss_is_default) { <span class="badge" title="Sinyal tidak memberi SL; dipasang dari pengaturan SL default">SL default</span> }</td>
                    <td class="num">{{ s.leverage ? s.leverage + 'x' : '–' }}</td>
                    <td><span class="badge" [class]="s.status">{{ statusLabel(s.status) }}</span></td>
                    <td class="small">{{ reason(s.reject_code) }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        } @else if (loaded()) {
          <div class="empty">Belum ada sinyal.</div>
        } @else {
          <div class="empty">Memuat…</div>
        }
      </div>

      @if (detail(); as d) {
        <aside class="card side">
          <div class="side-head">
            <div>
              <h2>{{ d.symbol ?? 'Sinyal' }} <span class="badge" [class]="d.status">{{ statusLabel(d.status) }}</span></h2>
              <div class="muted small">Dari: {{ d.source_name ?? '–' }}</div>
            </div>
            <button class="small" type="button" (click)="detail.set(null)">Tutup</button>
          </div>
          @if (d.reject_code) {
            <div class="notice error">
              <strong>{{ reason(d.reject_code) }}</strong><br />
              <span class="small">{{ d.reject_detail }}</span>
            </div>
          }
          <h3>Pesan asli</h3>
          <pre class="raw">{{ d.raw_text }}</pre>
          @if (d.take_profits?.length) {
            <h3>Hasil baca</h3>
            <p class="small">
              Entry {{ entry(d) }} · SL {{ price(d.stop_loss) }}{{ d.stop_loss_is_default ? ' (SL default)' : '' }} · {{ d.leverage ? d.leverage + 'x' : 'leverage default' }}<br />
              TP: {{ targets(d) }}
            </p>
          }
          <h3>Jejak audit</h3>
          <ul class="timeline">
            @for (e of d.events; track e.id) {
              <li>
                <strong>{{ e.entity_type === 'order' ? 'Order' : 'Sinyal' }}: {{ e.to_state }}</strong>
                <span class="muted small"> · {{ dateTime(e.created_at) }}</span>
                @if (riskLine(e); as line) {
                  <div class="small muted">{{ line }}</div>
                }
              </li>
            }
          </ul>
        </aside>
      }
    </div>
  `,
  styles: `
    .group { max-width: 160px; overflow: hidden; text-overflow: ellipsis; }
    .layout { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 14px; align-items: start; }
    .side { width: 380px; position: sticky; top: 20px; max-height: calc(100vh - 40px); overflow: auto; }
    .side-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
    h3 { font-size: 13px; color: var(--text-dim); margin: 16px 0 8px; }
    @media (max-width: 1100px) { .layout { grid-template-columns: 1fr; } .side { width: auto; position: static; } }
  `,
})
export class Signals {
  private readonly api = inject(Api);
  protected readonly signals = signal<Signal[]>([]);
  protected readonly loaded = signal(false);
  protected readonly error = signal('');
  protected readonly status = signal('');
  protected readonly detail = signal<SignalDetail | null>(null);
  protected readonly filters = [
    { value: '', label: 'Semua' },
    { value: 'EXECUTED', label: 'Dieksekusi' },
    { value: 'REJECTED', label: 'Ditolak' },
    { value: 'FAILED', label: 'Gagal' },
  ];

  protected readonly price = price;
  protected readonly dateTime = dateTime;
  protected readonly reason = reason;

  constructor() {
    poll(() => this.load(), 5000);
  }

  protected setStatus(value: string): void {
    this.status.set(value);
    this.load();
  }

  protected open(s: Signal): void {
    this.api.signal(s.id).subscribe({
      next: (d) => this.detail.set(d),
      error: (e) => this.error.set(errorText(e)),
    });
  }

  protected statusLabel(status: string): string {
    return STATUS_LABELS[status] ?? status;
  }

  protected entry(s: Signal): string {
    if (!s.entry_low) {
      return '–';
    }
    return s.entry_low === s.entry_high
      ? price(s.entry_low)
      : `${price(s.entry_low)} – ${price(s.entry_high)}`;
  }

  protected targets(s: Signal): string {
    return (s.take_profits ?? []).map((tp) => price(tp)).join(' · ');
  }

  protected riskLine(e: TradeEvent): string {
    const p = e.payload;
    if (e.entity_type === 'order' && e.to_state === 'PENDING' && p) {
      return `Ukuran ${price(String(p['quantity']))} · margin ${price(String(p['margin']))} · risiko ${price(String(p['risk_amount']))} USDT`;
    }
    if (p && typeof p['code'] === 'string') {
      return reason(p['code']);
    }
    return '';
  }

  private load(): void {
    this.api.signals(this.status() || undefined).subscribe({
      next: (s) => {
        this.signals.set(s);
        this.loaded.set(true);
        this.error.set('');
      },
      error: (e) => this.error.set(errorText(e)),
    });
  }
}
