import { Component, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { Api } from '../api';
import { errorText, money, pct, pnlClass, poll, reason, rMultiple, signed } from '../format';
import { SourcePerformance } from '../models';

type SortKey = 'realized_pnl' | 'avg_r' | 'win_rate_pct' | 'closed_trades' | 'invalid_pct';

@Component({
  selector: 'app-performance',
  imports: [RouterLink],
  template: `
    <div class="page-head">
      <div>
        <h1>Performa Grup</h1>
        <div class="muted">
          Seberapa bagus sinyal tiap grup Telegram. Paling adil dibandingkan lewat
          <strong>rata-rata R</strong>: +1R = untung sebesar risiko, −1R = kena SL penuh.
        </div>
      </div>
      <div class="tabs">
        @for (s of sorts; track s.key) {
          <button type="button" [class.active]="sortKey() === s.key" (click)="sortKey.set(s.key)">
            {{ s.label }}
          </button>
        }
      </div>
    </div>

    @if (error()) {
      <div class="notice error">{{ error() }}</div>
    }

    @if (sorted().length) {
      <div class="grid cards">
        @for (g of sorted(); track g.source_id; let i = $index) {
          <div class="card group" [class.disabled]="!g.enabled">
            <div class="head">
              <div>
                <div class="rank">#{{ i + 1 }}</div>
                <h2>{{ g.name }}</h2>
                <code class="small">{{ g.external_chat_id }}</code>
                @if (!g.enabled) {
                  <span class="badge">nonaktif</span>
                }
              </div>
              <div class="verdict" [class]="verdict(g).cls">{{ verdict(g).label }}</div>
            </div>

            <div class="metrics">
              <div>
                <div class="label">Total PnL</div>
                <div class="value" [class]="pnlClass(g.realized_pnl)">{{ signed(g.realized_pnl) }}</div>
              </div>
              <div>
                <div class="label">Rata-rata R</div>
                <div class="value" [class]="pnlClass(g.avg_r)">{{ rMultiple(g.avg_r) }}</div>
              </div>
              <div>
                <div class="label">Win rate</div>
                <div class="value">{{ g.win_rate_pct === null ? '–' : money(g.win_rate_pct, 1) + '%' }}</div>
              </div>
              <div>
                <div class="label">Rata-rata ROE</div>
                <div class="value" [class]="pnlClass(g.avg_roe_pct)">{{ pct(g.avg_roe_pct) }}</div>
              </div>
            </div>

            <div class="details small">
              <div>
                <strong>{{ g.closed_trades }}</strong> trade selesai
                ({{ g.wins }} menang · {{ g.losses }} kalah)
                @if (g.open_positions) {
                  · <a routerLink="/posisi">{{ g.open_positions }} berjalan</a>
                  <span [class]="pnlClass(g.unrealized_pnl)">({{ signed(g.unrealized_pnl) }})</span>
                }
              </div>
              <div class="muted">
                Ditutup: {{ g.take_profit_closes }} TP · {{ g.stop_loss_closes }} SL · {{ g.breakeven_closes }} BE ·
                {{ g.trailing_stop_closes }} SL naik
                @if (g.liquidations) {
                  · <span class="loss">{{ g.liquidations }} likuidasi</span>
                }
                · total {{ rMultiple(g.total_r) }}
              </div>
              <div class="muted">
                Sinyal: {{ g.signals }} · {{ g.executed }} dieksekusi ·
                @if (g.waiting_entries) { {{ g.waiting_entries }} menunggu harga · }
                @if (g.unfilled_entries) { {{ g.unfilled_entries }} tidak terisi · }
                <span [class.loss]="g.invalid_signals > 0">{{ g.invalid_signals }} rusak/ambigu</span>
                @if (g.invalid_pct !== null && g.signals) {
                  ({{ money(g.invalid_pct, 0) }}%)
                }
              </div>
              @if (g.blocked_by_limits) {
                <div class="muted">
                  Diblokir batasan risiko Anda (bukan salah grup): {{ g.blocked_by_limits }}
                </div>
              }
              <div class="muted">
                Pesan lain (pengumuman hasil, teaser VIP, duplikat, obrolan): {{ g.non_signals }}
                dari {{ g.messages }} pesan
              </div>
              @if (topReasons(g).length) {
                <div class="muted">
                  Alasan sinyal tidak dieksekusi:
                  @for (r of topReasons(g); track r.code; let last = $last) {
                    {{ reason(r.code) }} ×{{ r.count }}{{ last ? '' : ', ' }}
                  }
                </div>
              }
            </div>
          </div>
        }
      </div>
      <p class="muted small note">
        Catatan: angka paper trading. Entry terisi di harga pasar saat masuk zona (trade sebelum
        30 Des 2026 masih memakai harga sinyal). Exit tepat di level TP/SL tanpa biaya, slippage, dan
        funding, jadi hasil nyata biasanya sedikit lebih buruk. Butuh
        cukup banyak trade (idealnya 30+) per grup sebelum kesimpulannya bisa dipercaya.
      </p>
    } @else if (loaded()) {
      <div class="card empty">Belum ada grup Telegram tepercaya.</div>
    } @else {
      <div class="empty">Memuat…</div>
    }
  `,
  styles: `
    .cards { grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); }
    .group.disabled { opacity: 0.6; }
    .head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
    .head h2 { margin: 0 0 2px; }
    .rank { color: var(--text-dim); font-size: 12px; font-weight: 700; }
    .verdict { font-size: 12px; font-weight: 700; padding: 4px 10px; border-radius: 999px; white-space: nowrap; background: var(--panel-2); color: var(--text-dim); }
    .verdict.good { background: rgba(34, 197, 94, 0.14); color: var(--profit); }
    .verdict.bad { background: rgba(239, 68, 68, 0.14); color: var(--loss); }
    .verdict.mixed { background: rgba(245, 158, 11, 0.14); color: var(--warn); }
    .metrics { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 16px 0 12px; }
    .metrics .label { font-size: 11px; color: var(--text-dim); margin-bottom: 2px; }
    .metrics .value { font-size: 17px; font-weight: 700; font-variant-numeric: tabular-nums; }
    .details { display: grid; gap: 4px; border-top: 1px solid var(--border); padding-top: 10px; }
    .details a { color: var(--accent); }
    .note { margin-top: 16px; }
  `,
})
export class Performance {
  private readonly api = inject(Api);
  protected readonly groups = signal<SourcePerformance[]>([]);
  protected readonly loaded = signal(false);
  protected readonly error = signal('');
  protected readonly sortKey = signal<SortKey>('realized_pnl');
  protected readonly sorts: { key: SortKey; label: string }[] = [
    { key: 'realized_pnl', label: 'Total PnL' },
    { key: 'avg_r', label: 'Rata-rata R' },
    { key: 'win_rate_pct', label: 'Win rate' },
    { key: 'closed_trades', label: 'Jumlah trade' },
    { key: 'invalid_pct', label: 'Paling valid' },
  ];

  protected readonly sorted = computed(() => {
    const key = this.sortKey();
    const value = (g: SourcePerformance): number => {
      const raw = g[key];
      if (raw === null || raw === undefined) {
        return key === 'invalid_pct' ? Infinity : -Infinity;
      }
      // Sorting only: comparing decimal strings by numeric value is fine for ordering.
      return Number(raw);
    };
    return [...this.groups()].sort((a, b) =>
      key === 'invalid_pct' ? value(a) - value(b) : value(b) - value(a),
    );
  });

  protected readonly money = money;
  protected readonly signed = signed;
  protected readonly pct = pct;
  protected readonly pnlClass = pnlClass;
  protected readonly rMultiple = rMultiple;
  protected readonly reason = reason;

  constructor() {
    poll(() => this.load(), 10000);
  }

  protected verdict(g: SourcePerformance): { label: string; cls: string } {
    if (g.closed_trades < 5) {
      return { label: `Data kurang (${g.closed_trades}/5 trade)`, cls: '' };
    }
    const avgR = Number(g.avg_r ?? 0);
    if (avgR >= 0.2) {
      return { label: 'Bagus', cls: 'good' };
    }
    if (avgR <= -0.2) {
      return { label: 'Jelek', cls: 'bad' };
    }
    return { label: 'Biasa / impas', cls: 'mixed' };
  }

  protected topReasons(g: SourcePerformance) {
    return Object.entries(g.rejection_reasons)
      .map(([code, count]) => ({ code, count }))
      .slice(0, 3);
  }

  private load(): void {
    this.api.performance().subscribe({
      next: (g) => {
        this.groups.set(g);
        this.loaded.set(true);
        this.error.set('');
      },
      error: (e) => this.error.set(errorText(e)),
    });
  }
}
