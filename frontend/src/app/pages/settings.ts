import { Component, inject, signal } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';

import { Api } from '../api';
import { dateTime, errorText, poll } from '../format';
import { CandidateChat, SettingsUpdate, Source, TradeEvent, TradingSettings } from '../models';

const DECIMAL = /^\d+(\.\d+)?$/;

@Component({
  selector: 'app-settings',
  imports: [ReactiveFormsModule],
  template: `
    <div class="page-head">
      <div>
        <h1>Pengaturan</h1>
        <div class="muted">Berlaku untuk sinyal berikutnya. Posisi yang sudah terbuka tidak berubah.</div>
      </div>
    </div>

    <div class="notice info">
      🔒 <strong>Mode: PAPER TRADING.</strong> Live trading terkunci di server dan tidak bisa
      diaktifkan dari dashboard.
    </div>

    @if (message(); as m) {
      <div class="notice" [class.success]="m.ok" [class.error]="!m.ok">{{ m.text }}</div>
    }

    <div class="grid cols">
      <form class="card" [formGroup]="form" (ngSubmit)="save()">
        <h2>Manajemen risiko</h2>
        <div class="fields">
          <label class="field">
            Max leverage
            <input type="number" min="1" max="125" formControlName="max_leverage" />
            <span class="hint">Sinyal di atas batas ini ditolak (1–125).</span>
          </label>
          <label class="field">
            Leverage default
            <input type="number" min="1" max="125" formControlName="default_leverage" />
            <span class="hint">Dipakai kalau sinyal tidak menyebut leverage.</span>
          </label>
          <label class="field">
            Risiko per trade (%)
            <input inputmode="decimal" formControlName="risk_per_trade_pct" />
            <span class="hint">Kerugian jika SL kena, dari saldo (maks 5%).</span>
          </label>
          <label class="field">
            Jarak SL maksimum (%)
            <input inputmode="decimal" formControlName="max_stop_loss_distance_pct" />
            <span class="hint">Sinyal dengan SL lebih jauh dari entry ditolak.</span>
          </label>
          <label class="field">
            Umur sinyal maksimum (detik)
            <input type="number" min="10" max="3600" formControlName="max_signal_age_seconds" />
            <span class="hint">Sinyal yang lebih lama tidak dieksekusi.</span>
          </label>
          <label class="field">
            Saldo awal paper (USDT)
            <input inputmode="decimal" formControlName="paper_starting_balance" />
            <span class="hint">Saldo = saldo awal + PnL terealisasi.</span>
          </label>
          <label class="field wide">
            Simbol yang diizinkan
            <input formControlName="allowed_symbols" placeholder="Kosong = semua simbol USDT" />
            <span class="hint">Pisahkan dengan koma, contoh: BTCUSDT, ETHUSDT, SOLUSDT</span>
          </label>
        </div>
        <div class="actions">
          <button class="primary" type="submit" [disabled]="saving() || form.invalid || form.pristine">
            {{ saving() ? 'Menyimpan…' : 'Simpan pengaturan' }}
          </button>
          <button type="button" [disabled]="form.pristine" (click)="reset()">Batalkan</button>
          @if (form.invalid) {
            <span class="error small">Periksa isian: angka desimal pakai titik (contoh 0.5).</span>
          }
        </div>
        @if (current(); as c) {
          <p class="muted small">Terakhir diubah {{ dateTime(c.updated_at) }}</p>
        }
      </form>

      <div class="card">
        <h2>Grup Telegram tepercaya</h2>
        <p class="muted small">Hanya pesan dari grup aktif yang dibaca sebagai sinyal.</p>
        @for (s of sources(); track s.id) {
          <div class="source">
            <div>
              <div><strong>{{ s.name }}</strong></div>
              <code class="small">{{ s.external_chat_id }}</code>
            </div>
            <button type="button" class="small" [class.on]="s.enabled" (click)="toggle(s)">
              {{ s.enabled ? 'Aktif' : 'Nonaktif' }}
            </button>
          </div>
        } @empty {
          <p class="muted">Belum ada grup.</p>
        }

        <h3>Grup terdeteksi</h3>
        <p class="muted small">
          Grup/channel yang mengirim pesan tapi belum dipercaya (tercatat oleh listener 7 hari terakhir).
        </p>
        @for (c of candidates(); track c.chat_id) {
          <div class="source">
            <div>
              <div><strong>{{ c.title ?? 'Tanpa nama' }}</strong></div>
              <code class="small">{{ c.chat_id }}</code>
              <span class="muted small"> · {{ dateTime(c.last_seen) }}</span>
            </div>
            <button type="button" class="small primary" (click)="trust(c)">Percayai</button>
          </div>
        } @empty {
          <p class="muted small">Tidak ada. Grup baru muncul di sini setelah ada pesan masuk.</p>
        }
      </div>
    </div>

    <div class="card history">
      <h2>Riwayat perubahan pengaturan</h2>
      @for (e of history(); track e.id) {
        <div class="change">
          <span class="muted small">{{ dateTime(e.created_at) }}</span>
          @for (item of changes(e); track item.field) {
            <span class="small"><strong>{{ item.label }}</strong>: {{ item.from }} → {{ item.to }}</span>
          }
        </div>
      } @empty {
        <p class="muted small">Belum ada perubahan.</p>
      }
    </div>
  `,
  styles: `
    .cols { grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); align-items: start; margin-bottom: 14px; }
    .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px; }
    .wide { grid-column: 1 / -1; }
    .actions { display: flex; gap: 10px; align-items: center; margin-top: 18px; flex-wrap: wrap; }
    .source { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--border); }
    .source button.on { color: var(--profit); border-color: rgba(34, 197, 94, 0.5); }
    h3 { font-size: 13px; color: var(--text-dim); margin: 20px 0 4px; }
    .change { display: flex; gap: 14px; flex-wrap: wrap; padding: 8px 0; border-bottom: 1px solid var(--border); }
  `,
})
export class Settings {
  private readonly api = inject(Api);
  private readonly fb = inject(FormBuilder);

  protected readonly current = signal<TradingSettings | null>(null);
  protected readonly sources = signal<Source[]>([]);
  protected readonly candidates = signal<CandidateChat[]>([]);
  protected readonly history = signal<TradeEvent[]>([]);
  protected readonly saving = signal(false);
  protected readonly message = signal<{ ok: boolean; text: string } | null>(null);
  protected readonly dateTime = dateTime;

  protected readonly form = this.fb.nonNullable.group({
    max_leverage: [20, [Validators.required, Validators.min(1), Validators.max(125)]],
    default_leverage: [5, [Validators.required, Validators.min(1), Validators.max(125)]],
    risk_per_trade_pct: ['1', [Validators.required, Validators.pattern(DECIMAL)]],
    max_stop_loss_distance_pct: ['15', [Validators.required, Validators.pattern(DECIMAL)]],
    max_signal_age_seconds: [300, [Validators.required, Validators.min(10), Validators.max(3600)]],
    paper_starting_balance: ['10000', [Validators.required, Validators.pattern(DECIMAL)]],
    allowed_symbols: [''],
  });

  private readonly labels: Record<string, string> = {
    max_leverage: 'Max leverage',
    default_leverage: 'Leverage default',
    risk_per_trade_pct: 'Risiko %',
    max_stop_loss_distance_pct: 'Jarak SL maks %',
    max_signal_age_seconds: 'Umur sinyal maks',
    paper_starting_balance: 'Saldo awal',
    allowed_symbols: 'Simbol',
  };

  constructor() {
    this.loadSettings();
    this.loadHistory();
    poll(() => this.loadSources(), 15000);
  }

  protected save(): void {
    const v = this.form.getRawValue();
    const changes: SettingsUpdate = {
      max_leverage: Number(v.max_leverage),
      default_leverage: Number(v.default_leverage),
      risk_per_trade_pct: v.risk_per_trade_pct.trim(),
      max_stop_loss_distance_pct: v.max_stop_loss_distance_pct.trim(),
      max_signal_age_seconds: Number(v.max_signal_age_seconds),
      paper_starting_balance: v.paper_starting_balance.trim(),
      allowed_symbols: v.allowed_symbols
        .split(',')
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean),
    };
    this.saving.set(true);
    this.api.updateSettings(changes).subscribe({
      next: (s) => {
        this.apply(s);
        this.saving.set(false);
        this.message.set({ ok: true, text: 'Pengaturan disimpan. Berlaku untuk sinyal berikutnya.' });
        this.loadHistory();
      },
      error: (e) => {
        this.saving.set(false);
        this.message.set({ ok: false, text: 'Gagal menyimpan: ' + errorText(e) });
      },
    });
  }

  protected reset(): void {
    const c = this.current();
    if (c) {
      this.apply(c);
    }
  }

  protected toggle(source: Source): void {
    this.api.updateSource(source.id, { enabled: !source.enabled }).subscribe({
      next: () => this.loadSources(),
      error: (e) => this.message.set({ ok: false, text: errorText(e) }),
    });
  }

  protected trust(chat: CandidateChat): void {
    const name = chat.title ?? `Grup ${chat.chat_id}`;
    this.api.addSource(chat.chat_id, name).subscribe({
      next: () => {
        this.message.set({
          ok: true,
          text: `"${name}" sekarang dipercaya. Listener memuatnya dalam ±1 menit.`,
        });
        this.loadSources();
      },
      error: (e) => this.message.set({ ok: false, text: errorText(e) }),
    });
  }

  protected changes(e: TradeEvent) {
    return Object.entries(e.payload ?? {}).map(([field, value]) => {
      const [from, to] = value as [unknown, unknown];
      return {
        field,
        label: this.labels[field] ?? field,
        from: Array.isArray(from) ? from.join(', ') || 'semua' : String(from),
        to: Array.isArray(to) ? to.join(', ') || 'semua' : String(to),
      };
    });
  }

  private apply(s: TradingSettings): void {
    this.current.set(s);
    this.form.reset({
      max_leverage: s.max_leverage,
      default_leverage: s.default_leverage,
      risk_per_trade_pct: trimZeros(s.risk_per_trade_pct),
      max_stop_loss_distance_pct: trimZeros(s.max_stop_loss_distance_pct),
      max_signal_age_seconds: s.max_signal_age_seconds,
      paper_starting_balance: trimZeros(s.paper_starting_balance),
      allowed_symbols: s.allowed_symbols.join(', '),
    });
  }

  private loadSettings(): void {
    this.api.settings().subscribe({
      next: (s) => this.apply(s),
      error: (e) => this.message.set({ ok: false, text: errorText(e) }),
    });
  }

  private loadSources(): void {
    this.api.sources().subscribe({ next: (s) => this.sources.set(s) });
    this.api.candidates().subscribe({ next: (c) => this.candidates.set(c) });
  }

  private loadHistory(): void {
    this.api.settingsHistory().subscribe({ next: (h) => this.history.set(h) });
  }
}

function trimZeros(value: string): string {
  return value.includes('.') ? value.replace(/\.?0+$/, '') : value;
}
