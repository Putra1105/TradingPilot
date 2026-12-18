import { Component, computed, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { FormBuilder, ReactiveFormsModule } from '@angular/forms';
import { map } from 'rxjs';

import { Api } from '../api';
import { dateTime, errorText, poll } from '../format';
import { CandidateChat, SettingsUpdate, Source, TradeEvent, TradingSettings } from '../models';
import { FieldName, Warning, fieldErrors, riskWarnings } from '../risk-warnings';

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
        <p class="muted small">
          Anda bebas menentukan gaya trading. Nilai berisiko tinggi diberi peringatan kuning,
          tidak ditolak.
        </p>

        <label class="toggle">
          <input type="checkbox" formControlName="enforce_risk_limits" />
          <span>
            <strong>Batasan risiko aktif</strong><br />
            <span class="small muted">
              Matikan untuk <strong>mode evaluasi sinyal</strong> (khusus paper): semua sinyal
              yang valid dieksekusi agar kualitas tiap grup terlihat.
            </span>
          </span>
        </label>
        @if (!values().enforce_risk_limits) {
          <div class="notice info small">
            <strong>Mode evaluasi sinyal aktif.</strong>
            <ul>
              <li>Max leverage, jarak SL maksimum, simbol yang diizinkan, dan sisa margin
                <strong>tidak dipakai</strong>, jadi sinyal tidak ditolak karena batasan.</li>
              <li>Ukuran posisi dihitung dari <strong>saldo awal</strong> (bukan saldo berjalan) agar
                perbandingan antar grup adil.</li>
              <li>Likuidasi <strong>disimulasikan</strong>: kalau SL sinyal lebih jauh dari harga
                likuidasi, posisi bisa ditutup sebagai likuidasi.</li>
              <li>Tetap ditolak: sinyal tidak valid (SL/TP salah sisi, isi ambigu), duplikat,
                sinyal basi, dan leverage di atas 125x (batas Binance).</li>
            </ul>
          </div>
        }
        <h3 class="sub">Ukuran posisi</h3>
        <div class="sizing">
          <label class="option" [class.selected]="values().position_sizing === 'FIXED_MARGIN'">
            <input type="radio" value="FIXED_MARGIN" formControlName="position_sizing" />
            <span>
              <strong>Margin tetap per trade</strong><br />
              <span class="small muted">Setiap sinyal masuk dengan margin yang sama (× leverage sinyal).</span>
            </span>
          </label>
          <label class="option" [class.selected]="values().position_sizing === 'RISK'">
            <input type="radio" value="RISK" formControlName="position_sizing" />
            <span>
              <strong>Risiko % per trade</strong><br />
              <span class="small muted">Ukuran disesuaikan agar rugi saat SL selalu sama.</span>
            </span>
          </label>
        </div>
        @if (values().position_sizing === 'FIXED_MARGIN') {
          <label class="field margin-field">
            Margin per trade (USDT)
            <input inputmode="decimal" formControlName="fixed_margin_usdt" [class.invalid]="fixedMarginError()" />
            @if (fixedMarginError(); as err) {
              <span class="field-error">{{ err }}</span>
            } @else {
              <span class="hint">
                Contoh: 10 → sinyal 20x membuka posisi senilai 200 USDT. Kalau rugi saat SL
                melebihi "Rugi maksimum per trade" di bawah, ukuran posisi dikecilkan sampai pas.
              </span>
            }
          </label>
        }

        <h3 class="sub">Sinyal tanpa stop-loss</h3>
        <label class="toggle">
          <input type="checkbox" formControlName="default_stop_loss_enabled" />
          <span>
            <strong>Pasang SL default</strong><br />
            <span class="small muted">
              Mati: sinyal tanpa SL ditolak. Hidup: SL dipasang otomatis sejauh % di bawah
              dari entry, dan trade-nya ditandai "SL default" supaya hasilnya bisa dibedakan.
            </span>
          </span>
        </label>
        @if (values().default_stop_loss_enabled) {
          <label class="field margin-field">
            Jarak SL default (% dari entry)
            <input inputmode="decimal" formControlName="default_stop_loss_pct" [class.invalid]="defaultStopError()" />
            @if (defaultStopError(); as err) {
              <span class="field-error">{{ err }}</span>
            } @else {
              <span class="hint">
                Contoh: 5 → LONG entry 2 dapat SL 1.9; SHORT entry 100 dapat SL 105. SL yang
                ditulis grup selalu dipakai apa adanya.
              </span>
            }
          </label>
        }

        <h3 class="sub">Setelah TP1 kena</h3>
        <label class="toggle">
          <input type="checkbox" formControlName="move_stop_to_entry_after_tp1" />
          <span>
            <strong>Geser SL ke entry (breakeven)</strong><br />
            <span class="small muted">
              Begitu TP1 kena, SL sisa posisi dipindah ke harga entry. Kalau harga lalu balik,
              sisa posisi ditutup tanpa rugi ("Breakeven") dan untung TP1 tetap aman. Berlaku untuk
              posisi yang dibuka setelah ini disimpan; posisi yang sudah jalan tidak berubah.
            </span>
          </span>
        </label>

        <div class="fields">
          @for (f of fields; track f.name) {
            <label class="field" [class.wide]="f.name === 'allowed_symbols'">
              {{ labelFor(f.name, f.label) }}
              <input
                [type]="f.type"
                [attr.inputmode]="f.type === 'text' ? 'decimal' : null"
                [attr.placeholder]="f.placeholder ?? null"
                [formControlName]="f.name"
                [class.invalid]="errorFor(f.name)"
                [class.warn]="warnedFields().has(f.name)"
              />
              @if (errorFor(f.name); as err) {
                <span class="field-error">{{ err }}</span>
              } @else {
                <span class="hint">{{ hintFor(f.name, f.hint) }}</span>
              }
              @for (w of warningsFor(f.name); track w.text) {
                <span class="field-warn">⚠ {{ w.text }}</span>
              }
            </label>
          }
        </div>

        @if (confirming()) {
          <div class="confirm">
            <strong>⚠ Pengaturan ini berisiko tinggi</strong>
            <ul>
              @for (w of warnings(); track w.text) {
                <li>{{ w.text }}</li>
              }
            </ul>
            <p class="small">Tetap simpan? Anda bisa mengubahnya lagi kapan saja.</p>
            <div class="actions">
              <button class="danger" type="button" [disabled]="saving()" (click)="submit()">
                {{ saving() ? 'Menyimpan…' : 'Ya, simpan dengan risiko ini' }}
              </button>
              <button type="button" (click)="confirming.set(false)">Kembali</button>
            </div>
          </div>
        } @else {
          <div class="actions">
            <button class="primary" type="submit" [disabled]="saving() || hasErrors() || form.pristine">
              {{ saving() ? 'Menyimpan…' : 'Simpan pengaturan' }}
            </button>
            <button type="button" [disabled]="form.pristine" (click)="reset()">Batalkan</button>
            @if (hasErrors()) {
              <span class="field-error">Perbaiki isian bertanda merah dulu.</span>
            } @else if (warnings().length) {
              <span class="field-warn">{{ warnings().length }} peringatan: diminta konfirmasi saat menyimpan.</span>
            }
          </div>
        }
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
    h3.sub { font-size: 13px; margin: 4px 0 8px; }
    .sizing { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px; }
    .option { display: flex; gap: 10px; align-items: flex-start; padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; cursor: pointer; }
    .option.selected { border-color: var(--accent); background: var(--accent-soft); }
    .option input { width: auto; margin-top: 3px; accent-color: var(--accent); }
    .margin-field { margin-bottom: 16px; }
    .toggle { display: flex; gap: 12px; align-items: flex-start; padding: 12px 14px; margin: 4px 0 14px; border: 1px solid var(--border); border-radius: 10px; cursor: pointer; }
    .toggle input { width: 18px; height: 18px; margin-top: 2px; accent-color: var(--accent); flex: none; }
    .notice ul { margin: 6px 0 0; padding-left: 18px; }
    .field-error { color: var(--loss); font-size: 12px; font-weight: 400; }
    .field-warn { color: var(--warn); font-size: 12px; font-weight: 400; }
    input.invalid { border-color: var(--loss); }
    input.warn { border-color: var(--warn); }
    .confirm { margin-top: 18px; padding: 14px 16px; border-radius: 10px; border: 1px solid rgba(245, 158, 11, 0.5); background: rgba(245, 158, 11, 0.08); }
    .confirm ul { margin: 8px 0; padding-left: 18px; }
    button.danger { background: var(--warn); border-color: var(--warn); color: #111; font-weight: 700; }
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
    max_leverage: [20],
    default_leverage: [5],
    risk_per_trade_pct: ['1'],
    max_stop_loss_distance_pct: ['15'],
    max_signal_age_seconds: [300],
    paper_starting_balance: ['10000'],
    allowed_symbols: [''],
    enforce_risk_limits: [true],
    position_sizing: ['RISK' as 'RISK' | 'FIXED_MARGIN'],
    fixed_margin_usdt: ['10'],
    default_stop_loss_enabled: [false],
    default_stop_loss_pct: ['5'],
    move_stop_to_entry_after_tp1: [false],
  });

  private readonly values = toSignal(
    this.form.valueChanges.pipe(map(() => this.form.getRawValue())),
    { initialValue: this.form.getRawValue() },
  );
  protected readonly errors = computed(() => fieldErrors(this.values()));
  protected readonly fixedMarginError = computed(() => {
    const v = this.values();
    if (v.position_sizing !== 'FIXED_MARGIN') {
      return '';
    }
    const text = String(v.fixed_margin_usdt ?? '').trim();
    return /^\d+(\.\d+)?$/.test(text) && Number(text) > 0
      ? ''
      : 'Isi angka di atas 0, desimal pakai titik (contoh 10 atau 12.5).';
  });
  protected readonly defaultStopError = computed(() => {
    const v = this.values();
    if (!v.default_stop_loss_enabled) {
      return '';
    }
    const text = String(v.default_stop_loss_pct ?? '').trim();
    return /^\d+(\.\d+)?$/.test(text) && Number(text) > 0 && Number(text) < 100
      ? ''
      : 'Isi angka di atas 0 dan di bawah 100, desimal pakai titik (contoh 5 atau 2.5).';
  });
  protected readonly hasErrors = computed(
    () =>
      Object.keys(this.errors()).length > 0 || !!this.fixedMarginError() || !!this.defaultStopError(),
  );
  protected readonly warnings = computed(() =>
    this.values().enforce_risk_limits ? riskWarnings(this.values()) : [],
  );
  protected readonly warnedFields = computed(
    () => new Set<string>(this.warnings().map((w) => w.field)),
  );
  protected readonly confirming = signal(false);

  protected readonly fields: {
    name: FieldName | 'allowed_symbols';
    label: string;
    type: 'number' | 'text';
    hint: string;
    placeholder?: string;
  }[] = [
    { name: 'max_leverage', label: 'Max leverage', type: 'number', hint: 'Sinyal di atas batas ini ditolak (1–125x).' },
    { name: 'default_leverage', label: 'Leverage default', type: 'number', hint: 'Dipakai kalau sinyal tidak menyebut leverage.' },
    { name: 'risk_per_trade_pct', label: 'Risiko per trade (%)', type: 'text', hint: 'Kerugian dari saldo jika SL kena.' },
    { name: 'max_stop_loss_distance_pct', label: 'Jarak SL maksimum (%)', type: 'text', hint: 'Sinyal dengan SL lebih jauh dari entry ditolak.' },
    { name: 'max_signal_age_seconds', label: 'Umur sinyal maksimum (detik)', type: 'number', hint: 'Sinyal yang lebih lama tidak dieksekusi.' },
    { name: 'paper_starting_balance', label: 'Saldo awal paper (USDT)', type: 'text', hint: 'Saldo = saldo awal + PnL terealisasi.' },
    {
      name: 'allowed_symbols',
      label: 'Simbol yang diizinkan',
      type: 'text',
      hint: 'Pisahkan dengan koma, contoh: BTCUSDT, ETHUSDT. Kosong = semua.',
      placeholder: 'Kosong = semua simbol USDT',
    },
  ];

  private readonly labels: Record<string, string> = {
    max_leverage: 'Max leverage',
    default_leverage: 'Leverage default',
    risk_per_trade_pct: 'Risiko %',
    max_stop_loss_distance_pct: 'Jarak SL maks %',
    max_signal_age_seconds: 'Umur sinyal maks',
    paper_starting_balance: 'Saldo awal',
    allowed_symbols: 'Simbol',
    enforce_risk_limits: 'Batasan risiko',
    position_sizing: 'Ukuran posisi',
    fixed_margin_usdt: 'Margin per trade',
    default_stop_loss_enabled: 'SL default',
    default_stop_loss_pct: 'Jarak SL default %',
    move_stop_to_entry_after_tp1: 'SL ke entry setelah TP1',
  };

  constructor() {
    this.loadSettings();
    this.loadHistory();
    poll(() => this.loadSources(), 15000);
  }

  protected labelFor(field: string, fallback: string): string {
    if (field === 'risk_per_trade_pct' && this.values().position_sizing === 'FIXED_MARGIN') {
      return 'Rugi maksimum per trade (% total aset)';
    }
    return fallback;
  }

  protected hintFor(field: string, fallback: string): string {
    if (field === 'risk_per_trade_pct' && this.values().position_sizing === 'FIXED_MARGIN') {
      return 'Batas rugi saat SL kena. Posisi dikecilkan bila margin tetap akan rugi lebih dari ini.';
    }
    return fallback;
  }

  protected errorFor(field: string): string | undefined {
    return this.errors()[field as FieldName];
  }

  protected warningsFor(field: string): Warning[] {
    return this.warnings().filter((w) => w.field === field);
  }

  /** Save directly when nothing is risky; otherwise ask for confirmation first. */
  protected save(): void {
    if (this.hasErrors()) {
      return;
    }
    if (this.warnings().length) {
      this.confirming.set(true);
      return;
    }
    this.submit();
  }

  protected submit(): void {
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
      enforce_risk_limits: v.enforce_risk_limits,
      position_sizing: v.position_sizing,
      ...(v.position_sizing === 'FIXED_MARGIN'
        ? { fixed_margin_usdt: String(v.fixed_margin_usdt).trim() }
        : {}),
      default_stop_loss_enabled: v.default_stop_loss_enabled,
      ...(v.default_stop_loss_enabled
        ? { default_stop_loss_pct: String(v.default_stop_loss_pct).trim() }
        : {}),
      move_stop_to_entry_after_tp1: v.move_stop_to_entry_after_tp1,
    };
    this.saving.set(true);
    this.api.updateSettings(changes).subscribe({
      next: (s) => {
        this.apply(s);
        this.saving.set(false);
        this.confirming.set(false);
        this.message.set({ ok: true, text: 'Pengaturan disimpan. Berlaku untuk sinyal berikutnya.' });
        this.loadHistory();
      },
      error: (e) => {
        this.saving.set(false);
        this.confirming.set(false);
        this.message.set({ ok: false, text: 'Gagal menyimpan: ' + errorText(e) });
      },
    });
  }

  protected reset(): void {
    this.confirming.set(false);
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
        from: this.describe(field, from),
        to: this.describe(field, to),
      };
    });
  }

  private describe(field: string, value: unknown): string {
    if (Array.isArray(value)) {
      return value.join(', ') || 'semua';
    }
    if (value === 'FIXED_MARGIN') {
      return 'margin tetap';
    }
    if (value === 'RISK') {
      return 'risiko %';
    }
    if (typeof value === 'boolean') {
      if (field === 'enforce_risk_limits') {
        return value ? 'aktif' : 'mati (mode evaluasi)';
      }
      return value ? 'hidup' : 'mati';
    }
    return String(value);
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
      enforce_risk_limits: s.enforce_risk_limits,
      position_sizing: s.position_sizing,
      fixed_margin_usdt: trimZeros(s.fixed_margin_usdt),
      default_stop_loss_enabled: s.default_stop_loss_enabled,
      default_stop_loss_pct: trimZeros(s.default_stop_loss_pct),
      move_stop_to_entry_after_tp1: s.move_stop_to_entry_after_tp1,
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
