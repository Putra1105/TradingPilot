import { Component, computed, inject, signal } from '@angular/core';
import { Observable } from 'rxjs';

import { Api } from '../api';
import { dateTime, errorText, money, pnlClass, poll, price, signed } from '../format';
import { BinanceAccount, BinanceStatus, TelegramStatus } from '../models';

type Msg = { ok: boolean; text: string } | null;

const LISTENER_LABELS: Record<string, string> = {
  waiting_login: 'Menunggu login Telegram',
  connecting: 'Menyambungkan…',
  listening: 'Mendengarkan sinyal',
  session_invalid: 'Sesi tidak berlaku: login ulang',
  error: 'Error',
};

@Component({
  selector: 'app-connections',
  template: `
    <div class="page-head">
      <div>
        <h1>Koneksi</h1>
        <div class="muted">Sambungkan akun Telegram (sumber sinyal) dan API Binance (saldo; order hanya di mode Real).</div>
      </div>
    </div>

    <div class="grid cols">
      <!-- Telegram ------------------------------------------------------------------- -->
      <section class="card">
        <h2>Telegram</h2>
        @if (tg(); as t) {
          <div class="status-line">
            <span class="dot" [class.on]="t.listener.online && t.listener.state === 'listening'"
              [class.off]="!t.listener.online || t.listener.state !== 'listening'"></span>
            <span>
              <strong>Listener: {{ listenerLabel(t) }}</strong>
              @if (t.listener.state === 'listening' && t.listener.user) {
                sebagai {{ t.listener.user }}
              }
              @if (t.listener.source === 'file') {
                <span class="muted small"> · login lewat terminal</span>
              }
            </span>
          </div>
          @if (t.listener.state === 'error' && t.listener.detail) {
            <div class="notice error small">{{ t.listener.detail }}</div>
          }

          @if (!t.available) {
            <div class="notice info">
              Listener Telegram di server ini terhubung ke tenant lain. Buka dashboard dengan
              Tenant ID dari <code>sudo tradepilot tenant-id</code> untuk login.
            </div>
          } @else {
            @if (tgMsg(); as m) {
              <div class="notice" [class.success]="m.ok" [class.error]="!m.ok">{{ m.text }}</div>
            }

            <!-- Step 1: API ID / hash -->
            <h3><span class="step" [class.done]="t.configured && !editingCreds()">1</span> API ID &amp; API Hash</h3>
            @if (t.configured && !editingCreds()) {
              <div class="row">
                <span>API ID <code>{{ t.api_id }}</code> · API Hash tersimpan (terenkripsi)</span>
                <button type="button" class="small" (click)="editingCreds.set(true)">Ubah</button>
              </div>
            } @else {
              <ol class="howto small">
                <li>Buka <a href="https://my.telegram.org" target="_blank" rel="noopener">my.telegram.org</a>
                  dan login dengan nomor HP Anda.</li>
                <li>Pilih <strong>API development tools</strong>. Kalau belum ada, isi <em>App title</em>
                  dan <em>Short name</em> bebas (mis. "TradePilot"), lalu <strong>Create application</strong>.</li>
                <li>Salin <strong>App api_id</strong> (angka) dan <strong>App api_hash</strong>
                  (32 karakter) ke sini. Jangan bagikan ke siapa pun.</li>
              </ol>
              <div class="fields">
                <label class="field">API ID
                  <input inputmode="numeric" autocomplete="off" placeholder="1234567"
                    [value]="apiId()" (input)="apiId.set(val($event))" />
                </label>
                <label class="field">API Hash
                  <input type="password" autocomplete="off" placeholder="32 karakter"
                    [value]="apiHash()" (input)="apiHash.set(val($event))" />
                </label>
              </div>
              @if (t.configured) {
                <p class="small field-warn">Mengganti API ID/Hash akan mengakhiri login Telegram yang sekarang.</p>
              }
              <div class="actions">
                <button class="primary" type="button" [disabled]="busy() || !credsValid()" (click)="saveCreds()">
                  {{ busy() ? 'Menyimpan…' : 'Simpan' }}
                </button>
                @if (t.configured) {
                  <button type="button" (click)="editingCreds.set(false)">Batal</button>
                }
              </div>
            }

            <!-- Step 2: login -->
            <h3><span class="step" [class.done]="t.logged_in">2</span> Login akun Telegram</h3>
            @if (!t.configured) {
              <p class="muted small">Isi API ID &amp; API Hash dulu.</p>
            } @else if (t.logged_in && !t.pending_step) {
              <div class="row">
                <span>
                  ✅ Login sebagai <strong>{{ t.display_name ?? t.user_id }}</strong>
                  @if (t.username) { <span class="muted">(@{{ t.username }})</span> }
                  <br /><span class="muted small">{{ t.phone_hint }} · sejak {{ dateTime(t.logged_in_at) }}</span>
                </span>
                <span class="btns">
                  <button type="button" class="small" (click)="relogin.set(true)">Login ulang</button>
                  <button type="button" class="small" (click)="logout()">Logout</button>
                </span>
              </div>
            }
            @if (t.configured && (!t.logged_in || relogin() || t.pending_step)) {
              @if (t.pending_step === 'code') {
                <p class="small">
                  Kode login dikirim ke {{ codeWhere(t) }} untuk <strong>{{ t.pending_phone_hint }}</strong>.
                  Masukkan kodenya di sini (berlaku beberapa menit).
                </p>
                <div class="inline">
                  <input inputmode="numeric" autocomplete="one-time-code" placeholder="12345" maxlength="16"
                    [value]="code()" (input)="code.set(val($event))" (keyup.enter)="sendCode()" />
                  <button class="primary" type="button" [disabled]="busy() || code().length < 4" (click)="sendCode()">
                    {{ busy() ? 'Memeriksa…' : 'Masuk' }}
                  </button>
                  <button type="button" [disabled]="busy()" (click)="cancel()">Batal</button>
                </div>
                <p class="muted small">
                  Kode tidak datang? Batal lalu kirim ulang. Jangan teruskan kode ini ke siapa pun,
                  termasuk lewat chat Telegram (Telegram akan memblokir login-nya).
                </p>
              } @else if (t.pending_step === 'password') {
                <p class="small">Akun ini memakai <strong>verifikasi dua langkah</strong>. Masukkan password 2FA Telegram Anda.</p>
                <div class="inline">
                  <input type="password" autocomplete="current-password" placeholder="Password 2FA"
                    [value]="password()" (input)="password.set(val($event))" (keyup.enter)="sendPassword()" />
                  <button class="primary" type="button" [disabled]="busy() || !password()" (click)="sendPassword()">
                    {{ busy() ? 'Memeriksa…' : 'Masuk' }}
                  </button>
                  <button type="button" [disabled]="busy()" (click)="cancel()">Batal</button>
                </div>
                <p class="muted small">Password hanya diteruskan ke Telegram, tidak disimpan.</p>
              } @else {
                <p class="small muted">Nomor HP akun Telegram, pakai kode negara (0812… → +62812…).</p>
                <div class="inline">
                  <input inputmode="tel" autocomplete="tel" placeholder="+6281234567890"
                    [value]="phone()" (input)="phone.set(val($event))" (keyup.enter)="startLogin()" />
                  <button class="primary" type="button" [disabled]="busy() || phone().length < 6" (click)="startLogin()">
                    {{ busy() ? 'Mengirim…' : 'Kirim kode' }}
                  </button>
                  @if (relogin()) {
                    <button type="button" (click)="relogin.set(false)">Batal</button>
                  }
                </div>
              }
            }

            <h3><span class="step" [class.done]="t.listener.state === 'listening'">3</span> Pilih grup sinyal</h3>
            <p class="small muted">
              Setelah login, grup yang mengirim pesan muncul di <strong>Pengaturan → Grup terdeteksi</strong>.
              Klik <em>Percayai</em> pada grup sinyal yang ingin diikuti. Listener hanya membaca, tidak pernah
              mengirim pesan.
            </p>
          }
        } @else {
          <p class="muted">Memuat…</p>
        }
      </section>

      <!-- Binance -------------------------------------------------------------------- -->
      <section class="card">
        <h2>Binance USD-M Futures</h2>
        <div class="notice info small">
          🔒 API key dipakai untuk melihat saldo dan posisi asli Anda. Di mode <strong>Paper</strong>
          dan <strong>Testnet</strong> tidak ada order yang dikirim dengan key ini. Hanya kalau Anda
          menyalakan mode <strong>Real</strong> di Pengaturan, key ini dipakai untuk membuka dan menutup
          posisi uang asli (butuh izin Futures, tanpa Withdraw).
        </div>
        @if (bnMsg(); as m) {
          <div class="notice" [class.success]="m.ok" [class.error]="!m.ok">{{ m.text }}</div>
        }
        @if (bn(); as b) {
          @if (b.connected && !editingKey()) {
            <div class="row">
              <span>
                ✅ Terhubung · key <code>{{ b.api_key_hint }}</code><br />
                <span class="muted small">Dicek {{ dateTime(b.verified_at) }}</span>
              </span>
              <span class="btns">
                <button type="button" class="small" (click)="editingKey.set(true)">Ganti key</button>
                <button type="button" class="small" (click)="removeKey()">Putuskan</button>
              </span>
            </div>
            @if (b.permissions; as p) {
              <div class="perms">
                <span class="badge" [class.ok]="p.reading" [class.bad]="!p.reading">Reading {{ p.reading ? '✓' : '✗' }}</span>
                <span class="badge" [class.ok]="p.futures">Futures {{ p.futures ? '✓' : '✗' }}</span>
                <span class="badge" [class.bad]="p.withdrawals" [class.ok]="!p.withdrawals">Withdraw {{ p.withdrawals ? 'AKTIF' : 'mati' }}</span>
                <span class="badge" [class.ok]="p.ip_restricted">IP {{ p.ip_restricted ? 'dibatasi' : 'bebas' }}</span>
              </div>
            }
            @for (w of b.warnings; track w) {
              <div class="field-warn small">⚠ {{ w }}</div>
            }

            <h3>Akun asli (read-only)
              <button type="button" class="small link" [disabled]="loadingAccount()" (click)="loadAccount()">
                {{ loadingAccount() ? 'memuat…' : 'muat ulang' }}
              </button>
            </h3>
            @if (account(); as a) {
              <div class="stats mini">
                <div class="stat"><div class="label">Wallet</div><div class="value">{{ money(a.wallet_balance) }}</div></div>
                <div class="stat"><div class="label">Tersedia</div><div class="value">{{ money(a.available_balance) }}</div></div>
                <div class="stat"><div class="label">Unrealized</div>
                  <div class="value" [class]="pnlClass(a.unrealized_pnl)">{{ signed(a.unrealized_pnl) }}</div></div>
              </div>
              @if (a.positions.length) {
                <div class="table-wrap">
                  <table>
                    <thead><tr><th>Simbol</th><th>Arah</th><th class="num">Qty</th><th class="num">Entry</th>
                      <th class="num">Mark</th><th class="num">PnL</th></tr></thead>
                    <tbody>
                      @for (p of a.positions; track p.symbol + p.side) {
                        <tr>
                          <td>{{ p.symbol }} <span class="muted small">{{ p.leverage }}x</span></td>
                          <td><span class="badge" [class.long]="p.side === 'LONG'" [class.short]="p.side === 'SHORT'">{{ p.side }}</span></td>
                          <td class="num">{{ price(p.quantity) }}</td>
                          <td class="num">{{ price(p.entry_price) }}</td>
                          <td class="num">{{ price(p.mark_price) }}</td>
                          <td class="num" [class]="pnlClass(p.unrealized_pnl)">{{ signed(p.unrealized_pnl) }}</td>
                        </tr>
                      }
                    </tbody>
                  </table>
                </div>
              } @else {
                <p class="muted small">Tidak ada posisi terbuka di akun asli.</p>
              }
              <p class="muted small">Diambil {{ dateTime(a.fetched_at) }}</p>
            } @else if (accountError(); as e) {
              <div class="notice error small">{{ e }}</div>
            }
          } @else {
            <ol class="howto small">
              <li>Di Binance buka <strong>Profil → API Management → Create API</strong> (pilih
                <em>System generated</em>).</li>
              <li>Izin: centang <strong>Enable Reading</strong>. <strong>Jangan</strong> aktifkan
                <em>Enable Withdrawals</em>. Centang <em>Enable Futures</em> hanya kalau Anda akan memakai mode Real.</li>
              <li>Sebaiknya batasi akses ke <strong>IP server</strong> (IP publik VPS Anda).</li>
              <li>Salin API Key dan Secret Key ke sini. Secret hanya ditampilkan sekali oleh Binance.</li>
            </ol>
            <div class="fields">
              <label class="field">API Key
                <input autocomplete="off" spellcheck="false" [value]="apiKey()" (input)="apiKey.set(val($event))" />
              </label>
              <label class="field">Secret Key
                <input type="password" autocomplete="off" [value]="apiSecret()" (input)="apiSecret.set(val($event))" />
              </label>
            </div>
            <div class="actions">
              <button class="primary" type="button" [disabled]="busy() || !keyValid()" (click)="saveKey()">
                {{ busy() ? 'Mengecek ke Binance…' : 'Cek & simpan' }}
              </button>
              @if (b.connected) {
                <button type="button" (click)="editingKey.set(false)">Batal</button>
              }
            </div>
            <p class="muted small">Key dicek dulu ke Binance; yang ditolak tidak disimpan. Key disimpan terenkripsi
              dan secret tidak pernah ditampilkan lagi.</p>
          }
        } @else {
          <p class="muted">Memuat…</p>
        }
      </section>
    </div>
  `,
  styles: `
    .cols { grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); align-items: start; }
    h3 { font-size: 13px; margin: 20px 0 8px; display: flex; align-items: center; gap: 8px; }
    .step { display: inline-grid; place-items: center; width: 20px; height: 20px; border-radius: 50%;
      background: var(--panel-2); border: 1px solid var(--border); font-size: 11px; }
    .step.done { background: var(--profit); border-color: var(--profit); color: #111; }
    .status-line { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; }
    .row { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap;
      padding: 10px 12px; border: 1px solid var(--border); border-radius: 10px; }
    .btns { display: flex; gap: 6px; }
    .fields { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .inline { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .inline input { flex: 1; min-width: 160px; }
    .actions { display: flex; gap: 10px; margin-top: 12px; }
    .howto { margin: 4px 0 12px; padding-left: 18px; color: var(--text-dim); }
    .howto li { margin-bottom: 4px; }
    .howto a { color: var(--accent); }
    .perms { display: flex; gap: 6px; flex-wrap: wrap; margin: 10px 0 6px; }
    .field-warn { color: var(--warn); margin-top: 4px; }
    .mini { grid-template-columns: repeat(3, 1fr); margin-bottom: 10px; }
    .mini .value { font-size: 16px; }
  `,
})
export class Connections {
  private readonly api = inject(Api);

  protected readonly dateTime = dateTime;
  protected readonly money = money;
  protected readonly price = price;
  protected readonly signed = signed;
  protected readonly pnlClass = pnlClass;

  protected readonly tg = signal<TelegramStatus | null>(null);
  protected readonly bn = signal<BinanceStatus | null>(null);
  protected readonly account = signal<BinanceAccount | null>(null);
  protected readonly accountError = signal('');
  protected readonly loadingAccount = signal(false);
  protected readonly busy = signal(false);
  protected readonly tgMsg = signal<Msg>(null);
  protected readonly bnMsg = signal<Msg>(null);

  protected readonly editingCreds = signal(false);
  protected readonly relogin = signal(false);
  protected readonly editingKey = signal(false);

  protected readonly apiId = signal('');
  protected readonly apiHash = signal('');
  protected readonly phone = signal('');
  protected readonly code = signal('');
  protected readonly password = signal('');
  protected readonly apiKey = signal('');
  protected readonly apiSecret = signal('');

  protected readonly credsValid = computed(
    () => /^\d{1,10}$/.test(this.apiId().trim()) && /^[0-9a-fA-F]{32}$/.test(this.apiHash().trim()),
  );
  protected readonly keyValid = computed(
    () => this.apiKey().trim().length >= 16 && this.apiSecret().trim().length >= 16,
  );

  constructor() {
    // The listener state changes on its own (connecting → listening), so keep it fresh.
    poll(() => this.refreshTelegram(), 5000);
    this.api.binance().subscribe({
      next: (b) => {
        this.bn.set(b);
        if (b.connected) {
          this.loadAccount();
        }
      },
      error: (e) => this.bnMsg.set({ ok: false, text: errorText(e) }),
    });
  }

  protected val(event: Event): string {
    return (event.target as HTMLInputElement).value;
  }

  protected listenerLabel(t: TelegramStatus): string {
    if (!t.listener.online) {
      return 'tidak berjalan (cek: sudo tradepilot status)';
    }
    return LISTENER_LABELS[t.listener.state ?? ''] ?? 'berjalan';
  }

  protected codeWhere(t: TelegramStatus): string {
    switch (t.pending_code_type) {
      case 'app':
        return 'aplikasi Telegram Anda (chat dari "Telegram")';
      case 'sms':
        return 'SMS';
      case 'call':
        return 'panggilan telepon';
      default:
        return 'Telegram';
    }
  }

  private refreshTelegram(): void {
    if (this.busy()) {
      return;
    }
    this.api.telegram().subscribe({
      next: (t) => this.tg.set(t),
      error: (e) => this.tgMsg.set({ ok: false, text: errorText(e) }),
    });
  }

  private tgStep(call: Observable<TelegramStatus>, success: (t: TelegramStatus) => string | null): void {
    this.busy.set(true);
    this.tgMsg.set(null);
    call.subscribe({
      next: (t) => {
        this.busy.set(false);
        this.tg.set(t);
        const text = success(t);
        if (text) {
          this.tgMsg.set({ ok: true, text });
        }
      },
      error: (e) => {
        this.busy.set(false);
        this.tgMsg.set({ ok: false, text: errorText(e) });
        this.refreshTelegram();
      },
    });
  }

  protected saveCreds(): void {
    this.tgStep(this.api.saveTelegramCredentials(Number(this.apiId().trim()), this.apiHash().trim()), () => {
      this.editingCreds.set(false);
      this.apiHash.set('');
      return 'API ID & API Hash tersimpan.';
    });
  }

  protected startLogin(): void {
    this.tgStep(this.api.telegramStart(this.phone().trim()), () => {
      this.code.set('');
      return null;
    });
  }

  protected sendCode(): void {
    this.tgStep(this.api.telegramCode(this.code().trim()), (t) => this.afterLogin(t));
  }

  protected sendPassword(): void {
    this.tgStep(this.api.telegramPassword(this.password()), (t) => this.afterLogin(t));
  }

  private afterLogin(t: TelegramStatus): string | null {
    this.code.set('');
    this.password.set('');
    if (t.logged_in && !t.pending_step) {
      this.relogin.set(false);
      return 'Login berhasil. Listener akan tersambung dalam beberapa detik.';
    }
    return null;
  }

  protected cancel(): void {
    this.tgStep(this.api.telegramCancel(), () => {
      this.code.set('');
      this.password.set('');
      return null;
    });
  }

  protected logout(): void {
    if (!confirm('Logout dari Telegram? Listener berhenti membaca sinyal sampai Anda login lagi.')) {
      return;
    }
    this.tgStep(this.api.telegramLogout(), () => 'Sudah logout. Sesi dihapus dari perangkat Telegram.');
  }

  protected saveKey(): void {
    this.busy.set(true);
    this.bnMsg.set(null);
    this.api.saveBinance(this.apiKey().trim(), this.apiSecret().trim()).subscribe({
      next: (b) => {
        this.busy.set(false);
        this.bn.set(b);
        this.editingKey.set(false);
        this.apiKey.set('');
        this.apiSecret.set('');
        this.bnMsg.set({ ok: true, text: 'API key diterima Binance dan tersimpan.' });
        this.loadAccount();
      },
      error: (e) => {
        this.busy.set(false);
        this.bnMsg.set({ ok: false, text: errorText(e) });
      },
    });
  }

  protected removeKey(): void {
    if (!confirm('Hapus API key Binance dari TradePilot? (Key di Binance tidak ikut terhapus.)')) {
      return;
    }
    this.api.removeBinance().subscribe({
      next: () => {
        this.account.set(null);
        this.bnMsg.set({ ok: true, text: 'API key dihapus. Hapus juga key-nya di Binance kalau tidak dipakai lagi.' });
        this.api.binance().subscribe((b) => this.bn.set(b));
      },
      error: (e) => this.bnMsg.set({ ok: false, text: errorText(e) }),
    });
  }

  protected loadAccount(): void {
    this.loadingAccount.set(true);
    this.accountError.set('');
    this.api.binanceAccount().subscribe({
      next: (a) => {
        this.loadingAccount.set(false);
        this.account.set(a);
      },
      error: (e) => {
        this.loadingAccount.set(false);
        this.account.set(null);
        this.accountError.set(errorText(e));
      },
    });
  }
}
