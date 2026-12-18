import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { Api } from '../api';
import { errorText } from '../format';
import { ExecutionMode } from '../models';
import { TradingStore } from '../trading';

const DECIMAL_RE = /^\d+(\.\d+)?$/;

/** Execution mode (PAPER / TESTNET / REAL) and the REAL-mode limits, on the settings page. */
@Component({
  selector: 'app-mode-panel',
  imports: [FormsModule],
  template: `
    <div class="card mode-card" [class.real]="current() === 'REAL'">
      <h2>Mode eksekusi</h2>
      @if (message(); as m) {
        <div class="notice" [class.success]="m.ok" [class.error]="!m.ok">{{ m.text }}</div>
      }
      @if (trading.info(); as info) {
        <div class="modes">
          <label class="option" [class.selected]="choice() === 'PAPER'">
            <input type="radio" name="mode" value="PAPER" [ngModel]="choice()" (ngModelChange)="choose($event)" />
            <span>
              <strong>Paper</strong> @if (info.mode === 'PAPER') { <span class="badge ok">aktif</span> }<br />
              <span class="small muted">Simulasi di server. Tidak ada order ke Binance.</span>
            </span>
          </label>
          <label class="option" [class.selected]="choice() === 'TESTNET'" [class.disabled]="!info.testnet_available">
            <input type="radio" name="mode" value="TESTNET" [disabled]="!info.testnet_available"
              [ngModel]="choice()" (ngModelChange)="choose($event)" />
            <span>
              <strong>Testnet</strong> @if (info.mode === 'TESTNET') { <span class="badge ok">aktif</span> }<br />
              <span class="small muted">
                Order sungguhan ke testnet Binance dengan dana palsu.
                @if (!info.testnet_available) { Butuh key testnet di server (<code>sudo tradepilot config</code>). }
              </span>
            </span>
          </label>
          <label class="option danger" [class.selected]="choice() === 'REAL'">
            <input type="radio" name="mode" value="REAL" [ngModel]="choice()" (ngModelChange)="choose($event)" />
            <span>
              <strong>Real · uang asli</strong> @if (info.mode === 'REAL') { <span class="badge bad">aktif</span> }<br />
              <span class="small muted">Order sungguhan ke Binance Futures memakai saldo asli Anda.</span>
            </span>
          </label>
        </div>

        @if (choice() === 'REAL' && info.mode !== 'REAL') {
          @if (!info.live_ready) {
            <div class="notice error">
              <strong>Mode Real belum bisa dinyalakan:</strong>
              <ul>
                @for (p of info.live_problems; track p) {
                  <li>{{ p }}</li>
                }
              </ul>
            </div>
          } @else {
            <div class="notice error">
              <strong>⚠ Uang asli.</strong> Setiap sinyal yang lolos akan membuka posisi sungguhan di
              Binance. Rugi bisa besar dan tidak bisa dibatalkan. Pastikan batas di bawah sudah sesuai.
            </div>
            @for (w of info.live_warnings; track w) {
              <div class="notice warn small">{{ w }}</div>
            }
            <label class="field">
              Ketik <strong>{{ info.confirm_word }}</strong> untuk konfirmasi
              <input autocomplete="off" [ngModel]="confirmText()" (ngModelChange)="confirmText.set($event)" />
            </label>
            <label class="field">
              Password dashboard
              <input type="password" autocomplete="current-password" [ngModel]="password()"
                (ngModelChange)="password.set($event)" />
            </label>
            <button class="danger-btn" type="button" [disabled]="busy() || !canEnableReal()" (click)="apply()">
              Aktifkan mode Real
            </button>
          }
        } @else if (choice() !== info.mode) {
          <button class="primary" type="button" [disabled]="busy()" (click)="apply()">
            Pindah ke {{ choice() === 'PAPER' ? 'Paper' : 'Testnet' }}
          </button>
        }

        @if (info.mode === 'REAL') {
          <div class="notice error small">
            Mode Real aktif. Untuk berhenti seketika dan menutup semua posisi di Binance, pakai tombol
            <strong>STOP DARURAT</strong> di menu kiri. Pindah ke Paper hanya menghentikan sinyal baru;
            posisi Real yang masih terbuka tetap dijaga SL/TP-nya di Binance.
          </div>
        }
        @if (info.emergency_pending) {
          <div class="notice warn small">Stop darurat sedang diproses oleh monitor…</div>
        }

        <h3 class="sub">Batas mode Real</h3>
        <p class="small muted">Dicek sebelum setiap order uang asli. Order yang melanggar ditolak, tidak dikecilkan.</p>
        <div class="fields">
          <label class="field">
            Margin maks per trade (USDT)
            <input inputmode="decimal" [ngModel]="maxMargin()" (ngModelChange)="maxMargin.set($event)" />
          </label>
          <label class="field">
            Batas rugi harian (USDT)
            <input inputmode="decimal" [ngModel]="dailyLoss()" (ngModelChange)="dailyLoss.set($event)" />
            <span class="hint">Setelah rugi terealisasi hari ini (UTC) mencapai ini, tidak ada entry Real baru.</span>
          </label>
          <label class="field">
            Posisi Real terbuka maks
            <input inputmode="numeric" [ngModel]="maxOpen()" (ngModelChange)="maxOpen.set($event)" />
          </label>
        </div>
        @if (limitsError(); as err) {
          <span class="field-error">{{ err }}</span>
        }
        <button class="primary" type="button" [disabled]="busy() || !!limitsError()" (click)="saveLimits()">
          Simpan batas Real
        </button>
      } @else {
        <p class="muted">Memuat mode…</p>
      }
    </div>
  `,
  styles: `
    .modes { display: grid; gap: 8px; margin-bottom: 12px; }
    .option { display: flex; gap: 10px; align-items: flex-start; padding: 10px; border: 1px solid var(--border, #334155); border-radius: 8px; cursor: pointer; }
    .option input { width: auto; flex: none; margin-top: 3px; }
    .option.selected { border-color: var(--accent, #3b82f6); }
    .option.danger.selected { border-color: var(--loss); }
    .option.disabled { opacity: 0.55; cursor: not-allowed; }
    .mode-card.real { border: 1px solid var(--loss); }
    .danger-btn { background: var(--loss); color: #fff; border: 0; border-radius: 8px; padding: 10px 16px; font-weight: 700; cursor: pointer; }
    .danger-btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 10px; }
    .field { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
  `,
})
export class ModePanel implements OnInit {
  private readonly api = inject(Api);
  protected readonly trading = inject(TradingStore);
  protected readonly choice = signal<ExecutionMode>('PAPER');
  protected readonly confirmText = signal('');
  protected readonly password = signal('');
  protected readonly busy = signal(false);
  protected readonly message = signal<{ ok: boolean; text: string } | null>(null);
  protected readonly maxMargin = signal('');
  protected readonly dailyLoss = signal('');
  protected readonly maxOpen = signal('');

  protected readonly current = computed(() => this.trading.info()?.mode ?? 'PAPER');
  protected readonly canEnableReal = computed(
    () => this.confirmText().trim() === (this.trading.info()?.confirm_word ?? 'REAL') && !!this.password(),
  );
  protected readonly limitsError = computed(() => {
    const ok = (v: string) => DECIMAL_RE.test(String(v).trim()) && Number(v) > 0;
    if (!ok(this.maxMargin()) || !ok(this.dailyLoss())) {
      return 'Margin dan batas rugi harus angka di atas 0 (desimal pakai titik).';
    }
    const open = Number(this.maxOpen());
    if (!Number.isInteger(open) || open < 1 || open > 50) {
      return 'Posisi terbuka maks: bilangan bulat 1–50.';
    }
    return '';
  });

  ngOnInit(): void {
    this.api.mode().subscribe({
      next: (info) => {
        this.trading.set(info);
        this.choice.set(info.mode);
      },
      error: (err: unknown) => this.message.set({ ok: false, text: errorText(err) }),
    });
    this.api.settings().subscribe((s) => {
      this.maxMargin.set(String(Number(s.live_max_margin_usdt)));
      this.dailyLoss.set(String(Number(s.live_daily_loss_limit_usdt)));
      this.maxOpen.set(String(s.live_max_open_positions));
    });
  }

  protected choose(mode: ExecutionMode): void {
    this.choice.set(mode);
    this.message.set(null);
  }

  protected apply(): void {
    const mode = this.choice();
    this.busy.set(true);
    const call =
      mode === 'REAL'
        ? this.api.setMode(mode, this.confirmText().trim(), this.password())
        : this.api.setMode(mode);
    call.subscribe({
      next: (info) => {
        this.trading.set(info);
        this.choice.set(info.mode);
        this.password.set('');
        this.confirmText.set('');
        this.busy.set(false);
        this.message.set({
          ok: true,
          text:
            info.mode === 'REAL'
              ? 'Mode Real aktif. Sinyal berikutnya dieksekusi dengan uang asli.'
              : `Mode sekarang ${info.mode}.`,
        });
      },
      error: (err: unknown) => {
        this.password.set('');
        this.busy.set(false);
        this.message.set({ ok: false, text: errorText(err) });
      },
    });
  }

  protected saveLimits(): void {
    this.busy.set(true);
    this.api
      .updateSettings({
        live_max_margin_usdt: this.maxMargin().trim(),
        live_daily_loss_limit_usdt: this.dailyLoss().trim(),
        live_max_open_positions: Number(this.maxOpen()),
      })
      .subscribe({
        next: () => {
          this.busy.set(false);
          this.message.set({ ok: true, text: 'Batas mode Real disimpan.' });
        },
        error: (err: unknown) => {
          this.busy.set(false);
          this.message.set({ ok: false, text: errorText(err) });
        },
      });
  }
}
