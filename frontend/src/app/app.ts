import { Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';

import { Api } from './api';
import { errorText } from './format';
import { TenantStore } from './tenant';
import { TradingStore } from './trading';

const MODE_LABELS: Record<string, string> = {
  PAPER: 'PAPER TRADING',
  TESTNET: 'TESTNET (DANA PALSU)',
  REAL: 'REAL · UANG ASLI',
};

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, FormsModule],
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  private readonly api = inject(Api);
  protected readonly tenant = inject(TenantStore);
  protected readonly trading = inject(TradingStore);
  protected readonly tenantInput = signal('');
  protected readonly tenantError = signal('');
  protected readonly password = signal('');
  protected readonly loginError = signal('');
  protected readonly loggingIn = signal(false);
  protected readonly stopping = signal(false);

  protected readonly mode = computed(() => this.trading.info()?.mode ?? 'PAPER');
  protected readonly modeLabel = computed(() => MODE_LABELS[this.mode()] ?? this.mode());
  protected readonly showEmergency = computed(() => {
    const info = this.trading.info();
    return !!info && (info.mode === 'REAL' || info.live_open_positions > 0);
  });

  protected readonly nav = [
    { path: '/ringkasan', label: 'Ringkasan', icon: '◎' },
    { path: '/posisi', label: 'Posisi Berjalan', icon: '▶' },
    { path: '/riwayat', label: 'Riwayat Trade', icon: '☰' },
    { path: '/performa', label: 'Performa Grup', icon: '★' },
    { path: '/sinyal', label: 'Sinyal', icon: '✉' },
    { path: '/pengaturan', label: 'Pengaturan', icon: '⚙' },
    { path: '/koneksi', label: 'Koneksi', icon: '⇄' },
  ];

  constructor() {
    effect(() => {
      if (this.tenant.tenantId() && !this.tenant.loginRequired()) {
        this.trading.refresh();
      }
    });
    const handle = setInterval(() => {
      if (this.tenant.tenantId() && !this.tenant.loginRequired()) {
        this.trading.refresh();
      }
    }, 15000);
    window.addEventListener('beforeunload', () => clearInterval(handle));
  }

  protected saveTenant(): void {
    if (this.tenant.set(this.tenantInput())) {
      this.tenantError.set('');
    } else {
      this.tenantError.set('Format Tenant ID tidak valid (contoh: 3cac4d66-ae35-...).');
    }
  }

  protected login(): void {
    const tenantId = this.tenant.tenantId();
    if (!tenantId || !this.password()) {
      return;
    }
    this.loggingIn.set(true);
    this.api.login(tenantId, this.password()).subscribe({
      next: () => {
        this.password.set('');
        this.loginError.set('');
        this.loggingIn.set(false);
        // Reload so every page fetches its data with the new session.
        window.location.reload();
      },
      error: (err: unknown) => {
        this.loginError.set(errorText(err));
        this.loggingIn.set(false);
      },
    });
  }

  protected logout(): void {
    this.api.logout().subscribe({
      complete: () => this.tenant.loginRequired.set(true),
      error: () => this.tenant.loginRequired.set(true),
    });
  }

  protected emergencyStop(): void {
    const ok = confirm(
      'STOP DARURAT\n\nMode kembali ke PAPER, order entry yang belum terisi dibatalkan, dan SEMUA ' +
        'posisi di Binance (Real & Testnet) ditutup dengan harga market dalam beberapa detik.\n\nLanjutkan?',
    );
    if (!ok) {
      return;
    }
    this.stopping.set(true);
    this.api.emergencyStop().subscribe({
      next: (info) => {
        this.trading.set(info);
        this.stopping.set(false);
        alert('Stop darurat dikirim. Posisi di Binance ditutup oleh monitor dalam beberapa detik.');
      },
      error: (err: unknown) => {
        this.stopping.set(false);
        alert('Stop darurat GAGAL: ' + errorText(err) + '\nTutup posisi langsung di Binance.');
      },
    });
  }
}
